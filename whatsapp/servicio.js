// Puente entre el punto de venta y WhatsApp.
//
// Usa una cuenta de WhatsApp normal, vinculada como si fuera WhatsApp Web
// (Baileys). No es la API oficial de Meta: es gratis y no tiene tramite,
// pero va contra las condiciones de WhatsApp y el numero puede quedar
// bloqueado. Por eso se usa con un chip aparte, nunca con el del negocio.
//
// Lo lanza app.py (ver wsp.py) y le habla por HTTP en 127.0.0.1:8100:
//   GET  /estado          conectado, numero, si hay QR pendiente
//   GET  /qr              el QR de vinculacion, como texto (lo dibuja el POS)
//   POST /enviar          {telefono, texto} -> manda un mensaje
//   POST /cerrar-sesion   desvincula: vuelve a pedir QR
//   POST /apagar          termina el proceso
// Y cuando llega un mensaje, se lo pasa al punto de venta:
//   POST {POS}/api/wsp/entrante {telefono, nombre, texto}  -> {responder}

import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import pino from 'pino'
import makeWASocket, {
  useMultiFileAuthState, makeCacheableSignalKeyStore, fetchLatestBaileysVersion,
  DisconnectReason, Browsers, jidNormalizedUser,
} from '@whiskeysockets/baileys'

const PUERTO = Number(process.env.WSP_PUERTO || 8100)
const POS = process.env.POS_URL || `http://127.0.0.1:${process.env.POS_PUERTO || 8000}`
const DATOS = process.env.WSP_DATOS
  || path.join(process.env.LOCALAPPDATA || process.cwd(), 'PuntoDeVenta', 'whatsapp')
const SESION = path.join(DATOS, 'sesion')          // credenciales: fuera de OneDrive
const ENTRE_ENVIOS_MS = 1500                        // no mandar a rafagas

const log = (...partes) => console.log(new Date().toISOString().slice(0, 19).replace('T', ' '), ...partes)
const logger = pino({ level: 'silent' })

const estado = {
  conectado: false, numero: null, nombre: null, qr: null,
  conectadoDesde: null, ultimoError: null, enviados: 0, recibidos: 0, intentos: 0,
}
let sock = null
let apagando = false
// Cada conectar() es una generacion; los eventos de un socket viejo se
// ignoran, para que nunca queden dos sockets reconectando a la vez.
let generacion = 0
let reconexion = null     // el unico timer de reconexion pendiente

function reconectar(ms) {
  clearTimeout(reconexion)
  reconexion = setTimeout(conectar, ms)
}

// ------------------------------------------------------------- conexion

async function conectar() {
  const mia = ++generacion
  clearTimeout(reconexion)
  fs.mkdirSync(SESION, { recursive: true })
  const { state, saveCreds } = await useMultiFileAuthState(SESION)
  // Si mientras esperabamos empezo otra conexion, esta se retira. Aun no creo
  // su socket, asi que no hay nada que cerrar (sock es el de la otra).
  if (mia !== generacion) return

  let version
  try { ({ version } = await fetchLatestBaileysVersion()) } catch { version = undefined }
  if (mia !== generacion) return

  sock = makeWASocket({
    version, logger,
    auth: { creds: state.creds, keys: makeCacheableSignalKeyStore(state.keys, logger) },
    browser: Browsers.windows('Punto de venta'),
    markOnlineOnConnect: false,     // asi el celular sigue sonando con los mensajes
    syncFullHistory: false,
    generateHighQualityLinkPreview: false,
  })

  sock.ev.on('creds.update', saveCreds)

  sock.ev.on('connection.update', (u) => {
    if (mia !== generacion) return
    if (u.qr) {
      estado.qr = u.qr
      estado.conectado = false
      log('esperando que escaneen el QR')
    }
    if (u.connection === 'open') {
      estado.conectado = true
      estado.qr = null
      estado.ultimoError = null
      estado.intentos = 0
      estado.conectadoDesde = new Date().toISOString()
      const id = jidNormalizedUser(sock.user?.id || '')
      estado.numero = id.split('@')[0] || null
      estado.nombre = sock.user?.name || null
      log(`conectado como +${estado.numero} (${estado.nombre || 'sin nombre'})`)
    }
    if (u.connection === 'close') {
      estado.conectado = false
      const codigo = u.lastDisconnect?.error?.output?.statusCode
      const motivo = DisconnectReason[codigo] || u.lastDisconnect?.error?.message || codigo
      if (apagando) return
      if (codigo === DisconnectReason.loggedOut) {
        log('sesion cerrada desde el celular: hay que vincular de nuevo')
        estado.ultimoError = 'Sesion cerrada desde el celular'
        fs.rmSync(SESION, { recursive: true, force: true })
        reconectar(1000)
        return
      }
      estado.intentos += 1
      const espera = codigo === DisconnectReason.restartRequired
        ? 500 : Math.min(2000 * 2 ** Math.min(estado.intentos, 5), 60000)
      estado.ultimoError = `Desconectado (${motivo}); reintento en ${Math.round(espera / 1000)} s`
      log(`conexion cerrada (${motivo}); reintento en ${Math.round(espera / 1000)} s`)
      reconectar(espera)
    }
  })

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    if (type !== 'notify') return
    for (const m of messages) {
      try { await entrante(m) } catch (e) { log('fallo con un mensaje entrante:', e.message) }
    }
  })
}

// -------------------------------------------------------------- mensajes

function textoDe(m) {
  const msg = m.message?.ephemeralMessage?.message || m.message || {}
  return msg.conversation || msg.extendedTextMessage?.text || ''
}

async function telefonoDe(key) {
  // Los chats nuevos vienen con un identificador (@lid) en vez del numero;
  // el numero real viene al lado o hay que pedirselo al mapa de Baileys.
  for (const j of [key.remoteJid, key.remoteJidAlt]) {
    if (j && j.endsWith('@s.whatsapp.net')) return j.split('@')[0].split(':')[0]
  }
  if (key.remoteJid?.endsWith('@lid')) {
    try {
      const pn = await sock.signalRepository.lidMapping.getPNForLID(key.remoteJid)
      if (pn) return pn.split('@')[0].split(':')[0]
    } catch {}
  }
  return null
}

async function entrante(m) {
  const key = m.key
  if (!key || key.fromMe) return
  const jid = key.remoteJid || ''
  // Solo chats de a uno: nada de grupos, estados ni canales
  if (!jid.endsWith('@s.whatsapp.net') && !jid.endsWith('@lid')) return
  const telefono = await telefonoDe(key)
  if (!telefono) { log('mensaje sin numero identificable; se ignora'); return }
  const texto = textoDe(m).trim()
  estado.recibidos += 1
  // El registro no guarda el numero entero ni lo que escribio el cliente
  log(`mensaje de ...${telefono.slice(-4)}`)

  try { await sock.readMessages([key]) } catch {}

  let respuesta = null
  try {
    const r = await fetch(`${POS}/api/wsp/entrante`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ telefono, nombre: m.pushName || null, texto }),
      signal: AbortSignal.timeout(8000),
    })
    const d = await r.json()
    respuesta = d.responder || null
  } catch (e) {
    log('el punto de venta no contesto:', e.message)
  }
  if (respuesta) await enviarA(jid, respuesta)
}

// Los envios salen de a uno y con un respiro entre medio: una cuenta que
// dispara mensajes en rafaga es justo lo que WhatsApp bloquea.
let cola = Promise.resolve()
function enviarA(jid, texto) {
  const tarea = cola.then(async () => {
    const r = await sock.sendMessage(jid, { text: texto })
    estado.enviados += 1
    await new Promise(res => setTimeout(res, ENTRE_ENVIOS_MS))
    return r
  })
  cola = tarea.catch(() => {})
  return tarea
}

async function enviar(telefono, texto) {
  if (!sock || !estado.conectado) throw Object.assign(new Error('WhatsApp no esta conectado'), { codigo: 503 })
  const digitos = String(telefono).replace(/\D/g, '')
  if (!digitos) throw Object.assign(new Error('Telefono vacio'), { codigo: 400 })
  const [info] = await sock.onWhatsApp(digitos)
  if (!info?.exists) throw Object.assign(new Error('Ese numero no tiene WhatsApp'), { codigo: 404 })
  const r = await enviarA(info.jid, texto)
  log(`mensaje a ...${digitos.slice(-4)}`)
  return r?.key?.id || null
}

// ------------------------------------------------------------------ http

function json(res, codigo, datos) {
  res.writeHead(codigo, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(datos))
}

function cuerpo(req) {
  return new Promise((resolve, reject) => {
    let datos = ''
    req.on('data', c => { datos += c; if (datos.length > 100000) req.destroy() })
    req.on('end', () => { try { resolve(datos ? JSON.parse(datos) : {}) } catch (e) { reject(e) } })
    req.on('error', reject)
  })
}

const servidor = http.createServer(async (req, res) => {
  try {
    if (req.method === 'GET' && req.url === '/estado') {
      return json(res, 200, {
        servicio: true, conectado: estado.conectado, numero: estado.numero, nombre: estado.nombre,
        qr_pendiente: !!estado.qr, conectado_desde: estado.conectadoDesde,
        ultimo_error: estado.ultimoError, enviados: estado.enviados, recibidos: estado.recibidos,
      })
    }
    if (req.method === 'GET' && req.url === '/qr') {
      return json(res, 200, { qr: estado.qr })
    }
    if (req.method === 'POST' && req.url === '/enviar') {
      const { telefono, texto } = await cuerpo(req)
      if (!texto) return json(res, 400, { error: 'Falta el texto' })
      try {
        const id = await enviar(telefono, texto)
        return json(res, 200, { ok: true, id })
      } catch (e) {
        log('no se pudo enviar:', e.message)
        return json(res, e.codigo || 500, { error: e.message })
      }
    }
    if (req.method === 'POST' && req.url === '/cerrar-sesion') {
      log('cerrando sesion a pedido del punto de venta')
      generacion++     // el 'close' del logout ya no reconecta: lo hace esta ruta, una sola vez
      clearTimeout(reconexion)
      try { await sock?.logout() } catch { try { sock?.end(undefined) } catch {} }
      fs.rmSync(SESION, { recursive: true, force: true })
      estado.conectado = false; estado.numero = null; estado.nombre = null
      reconectar(500)
      return json(res, 200, { ok: true })
    }
    if (req.method === 'POST' && req.url === '/apagar') {
      json(res, 200, { ok: true })
      apagar()
      return
    }
    json(res, 404, { error: 'No existe' })
  } catch (e) {
    json(res, 500, { error: e.message })
  }
})

function apagar() {
  if (apagando) return
  apagando = true
  log('apagando')
  try { sock?.end(undefined) } catch {}
  servidor.close()
  setTimeout(() => process.exit(0), 300)
}

process.on('SIGINT', apagar)
process.on('SIGTERM', apagar)
process.on('uncaughtException', e => { log('error no controlado:', e.stack || e.message) })
process.on('unhandledRejection', e => { log('promesa rechazada:', e?.stack || e?.message || e) })

servidor.listen(PUERTO, '127.0.0.1', () => {
  log(`puente WhatsApp en http://127.0.0.1:${PUERTO}, punto de venta en ${POS}`)
  log(`sesion en ${SESION}`)
  conectar().catch(e => { log('no se pudo conectar:', e.message); estado.ultimoError = e.message })
})
