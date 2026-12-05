"""WhatsApp: avisos de "tu pedido esta listo" y el puente con el servicio de Node.

Dos mitades:

- La cola de avisos, en la base (tabla avisos): quien dejo su numero, si ya se
  le aviso, si fallo. Un hilo la despacha; si WhatsApp esta caido, reintenta
  un rato y despues lo da por perdido, sin trabar nunca la caja.

- El puente: lanza whatsapp/servicio.js (Node + Baileys) escondido, lo
  reinicia si se cae y le habla por HTTP. Las dependencias de Node y la sesion
  de WhatsApp viven en la carpeta de datos, no en OneDrive.

El telefono del cliente es dato personal: se guarda solo mientras sirve y se
enmascara al entregar el pedido o cuando el aviso queda viejo.
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import db

RAIZ = os.path.dirname(os.path.abspath(__file__))
FUENTE = os.path.join(RAIZ, "whatsapp")                 # package.json y servicio.js
RUNTIME = os.path.join(db.CARPETA_DATOS, "whatsapp")     # node_modules, sesion, registro
REGISTRO = os.path.join(RUNTIME, "whatsapp.log")

PUERTO = int(os.environ.get("WSP_PUERTO", 8100))
URL = os.environ.get("POS_WSP_URL") or f"http://127.0.0.1:{PUERTO}"
EXTERNO = bool(os.environ.get("POS_WSP_EXTERNO"))       # pruebas: el servicio lo pone otro
APAGADO = os.environ.get("POS_WSP") == "0"
# En pruebas no se lanza Node ni se manda nada, salvo que la prueba ponga su
# propio servicio de mentira en POS_WSP_URL.
ACTIVO = not APAGADO and (not db.en_pruebas() or bool(os.environ.get("POS_WSP_URL")))

SEGUNDOS_REINTENTO = float(os.environ.get("POS_WSP_REINTENTO", 20))
MAX_INTENTOS = 30            # ~10 minutos reintentando antes de darlo por perdido
HORAS_VIGENCIA = 12          # un aviso mas viejo que esto ya no le sirve a nadie
CREATE_NO_WINDOW = 0x08000000

# Textos que se pueden cambiar desde la pantalla /whatsapp. {numero} se reemplaza.
TEXTOS = {
    "texto_listo": "¡Tu pedido {numero} está listo! Pásalo a buscar al mostrador 😊",
    "texto_bienvenida": "¡Hola! Mándame el número de tu pedido (el del papelito) "
                        "y te aviso por acá cuando esté listo.",
    "texto_registrado": "Listo ✅ Te aviso por acá cuando el pedido {numero} esté.",
    "texto_ya_listo": "¡El pedido {numero} ya está listo! Pásalo a buscar al mostrador.",
    "texto_entregado": "El pedido {numero} ya fue entregado. ¡Gracias!",
    "texto_no_encontrado": "No encuentro el pedido {numero} de hoy 🤔 Revisa el número del papelito.",
    "qr_en_pantalla": "1",
}


def _log(texto):
    print(f"[whatsapp] {texto}")


# ================================================================== telefonos

def normalizar(telefono):
    """Un celular chileno como lo escriba la cajera -> 569XXXXXXXX."""
    d = re.sub(r"\D", "", str(telefono or ""))
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 9 and d[0] == "9":
        d = "56" + d
    if len(d) == 11 and d.startswith("569"):
        return d
    raise ValueError("Debe ser un celular chileno: 9 digitos que empiezan con 9")


def bonito(d):
    d = str(d or "")
    if len(d) == 11 and d.startswith("56"):
        return f"+56 {d[2]} {d[3:7]} {d[7:]}"
    return "+" + d


def enmascarar(d):
    d = str(d or "")
    if "*" in d or len(d) < 6:
        return d
    return d[:3] + "*" * (len(d) - 7) + d[-4:]


# ===================================================================== avisos

_parar = threading.Event()
_despertar = threading.Event()
_hilo = None
_puente = None


def ajustes(con=None):
    propio = con is None
    con = con or db.conectar()
    try:
        return {k: db.ajuste(con, k, v) for k, v in TEXTOS.items()}
    finally:
        if propio:
            con.close()


def _texto(con, clave, numero=None):
    t = db.ajuste(con, clave, TEXTOS[clave]) or TEXTOS[clave]
    return t.replace("{numero}", str(numero)) if numero is not None else t


def registrar(venta_id, telefono, origen="caja", si_listo="pendiente"):
    """Deja anotado a quien avisar cuando el pedido de esa venta este listo.

    Si ya esta listo, el aviso nace 'pendiente' y sale de inmediato; salvo que
    quien llama vaya a contestarle ahi mismo (si_listo='respondido').
    """
    if origen == "caja":
        telefono = normalizar(telefono)
    con = db.conectar()
    try:
        v = con.execute(
            "SELECT numero_pedido, estado_pedido, estado FROM ventas WHERE id = ?", (venta_id,)
        ).fetchone()
        if not v:
            raise LookupError("No existe esa venta")
        if v["numero_pedido"] is None:
            raise ValueError("Esa venta no genero pedido")
        if v["estado"] == "anulada":
            raise ValueError("Esa venta esta anulada")
        if v["estado_pedido"] == "entregado":
            raise ValueError("Ese pedido ya fue entregado")

        inicial = si_listo if v["estado_pedido"] == "listo" else "esperando"
        previo = con.execute(
            "SELECT id, estado FROM avisos WHERE venta_id = ? AND telefono = ?",
            (venta_id, telefono),
        ).fetchone()
        marca = db.ahora()
        enviado_en = marca if inicial == "respondido" else None
        if previo is None:
            cur = con.execute(
                "INSERT INTO avisos (venta_id, telefono, origen, estado, creado_en, enviado_en) "
                "VALUES (?,?,?,?,?,?)", (venta_id, telefono, origen, inicial, marca, enviado_en),
            )
            aviso_id, estado = cur.lastrowid, inicial
        elif previo["estado"] in ("esperando", "pendiente", "cancelado", "fallo"):
            con.execute(
                "UPDATE avisos SET estado = ?, intentos = 0, error = NULL, enviado_en = ? "
                "WHERE id = ?", (inicial, enviado_en, previo["id"]),
            )
            aviso_id, estado = previo["id"], inicial
        else:                                   # ya se le aviso: no repetir
            aviso_id, estado = previo["id"], previo["estado"]
        con.commit()
    finally:
        con.close()
    if estado == "pendiente":
        _despertar.set()
    return {"id": aviso_id, "venta_id": venta_id, "numero": v["numero_pedido"],
            "telefono": bonito(telefono), "estado": estado}


def marcar_listo(venta_id):
    con = db.conectar()
    try:
        n = con.execute(
            "UPDATE avisos SET estado = 'pendiente' WHERE venta_id = ? AND estado = 'esperando'",
            (venta_id,),
        ).rowcount
        con.commit()
    finally:
        con.close()
    if n:
        _despertar.set()
    return n


def volver_a_preparacion(venta_id):
    """Se deshizo el 'listo' antes de que saliera el aviso: que no salga."""
    con = db.conectar()
    try:
        con.execute(
            "UPDATE avisos SET estado = 'esperando' WHERE venta_id = ? AND estado = 'pendiente'",
            (venta_id,),
        )
        con.commit()
    finally:
        con.close()


def al_entregar(venta_id):
    """Entregado: lo que no se alcanzo a avisar ya no hace falta, y el numero tampoco."""
    con = db.conectar()
    try:
        con.execute(
            "UPDATE avisos SET estado = 'cancelado' "
            "WHERE venta_id = ? AND estado IN ('esperando','pendiente')", (venta_id,),
        )
        _enmascarar_donde(con, "venta_id = ?", (venta_id,))
        con.commit()
    finally:
        con.close()


def _enmascarar_donde(con, condicion, params):
    filas = con.execute(
        f"SELECT id, telefono FROM avisos WHERE telefono NOT LIKE '%*%' AND ({condicion})", params
    ).fetchall()
    for f in filas:
        con.execute("UPDATE avisos SET telefono = ? WHERE id = ?", (enmascarar(f["telefono"]), f["id"]))
    return len(filas)


def limpiar_viejos():
    """Avisos de hace mas de HORAS_VIGENCIA: se cancelan y se borra el numero."""
    limite = (datetime.now() - timedelta(hours=HORAS_VIGENCIA)).isoformat(timespec="seconds")
    con = db.conectar()
    try:
        con.execute(
            "UPDATE avisos SET estado = 'cancelado', error = 'quedo viejo sin enviarse' "
            "WHERE estado IN ('esperando','pendiente') AND creado_en < ?", (limite,),
        )
        n = _enmascarar_donde(con, "creado_en < ?", (limite,))
        con.commit()
        return n
    finally:
        con.close()


def avisos_de_hoy():
    con = db.conectar()
    try:
        filas = con.execute(
            "SELECT a.*, v.numero_pedido AS numero, v.estado_pedido FROM avisos a "
            "JOIN ventas v ON v.id = a.venta_id WHERE v.fecha = ? ORDER BY a.id DESC",
            (db.hoy(),),
        ).fetchall()
        return [{
            "id": f["id"], "venta_id": f["venta_id"], "numero": f["numero"],
            "telefono": bonito(f["telefono"]), "origen": f["origen"], "estado": f["estado"],
            "estado_pedido": f["estado_pedido"], "intentos": f["intentos"], "error": f["error"],
            "creado_en": f["creado_en"], "enviado_en": f["enviado_en"],
        } for f in filas]
    finally:
        con.close()


def resumen_hoy(con=None):
    propio = con is None
    con = con or db.conectar()
    try:
        r = {"esperando": 0, "pendiente": 0, "enviado": 0, "fallo": 0, "respondido": 0, "cancelado": 0}
        for f in con.execute(
            "SELECT a.estado, COUNT(*) AS c FROM avisos a JOIN ventas v ON v.id = a.venta_id "
            "WHERE v.fecha = ? GROUP BY a.estado", (db.hoy(),),
        ):
            r[f["estado"]] = f["c"]
        return r
    finally:
        if propio:
            con.close()


def resumen_turno(con, turno_id):
    r = {"enviados": 0, "fallidos": 0}
    for f in con.execute(
        "SELECT a.estado, COUNT(*) AS c FROM avisos a JOIN ventas v ON v.id = a.venta_id "
        "WHERE v.turno_id = ? GROUP BY a.estado", (turno_id,),
    ):
        if f["estado"] in ("enviado", "respondido"):
            r["enviados"] += f["c"]
        elif f["estado"] == "fallo":
            r["fallidos"] += f["c"]
    return r


# --------------------------------------------------------- mensajes entrantes

def procesar_entrante(telefono, nombre, texto):
    """El cliente escribio. Devuelve que contestarle (o None)."""
    telefono = re.sub(r"\D", "", str(telefono or ""))
    if not telefono:
        return None
    con = db.conectar()
    try:
        # "Hola, somos 2, pedido 15" es el 15: el numero que sigue a "pedido",
        # o si no dice "pedido", el ultimo que escribio.
        # Mas de 9 digitos no es un pedido (es un RUT, un telefono...) y uno
        # muy largo ni cabe en SQLite: se ignoran.
        numeros = [n for n in re.findall(r"\d+", texto or "") if len(n) <= 9]
        if not numeros:
            return _texto(con, "texto_bienvenida")
        m = re.search(r"pedido\D*(\d+)", texto, re.IGNORECASE)
        numero = int(m.group(1) if m and len(m.group(1)) <= 9 else numeros[-1])
        v = con.execute(
            "SELECT id, estado_pedido FROM ventas WHERE fecha = ? AND numero_pedido = ? "
            "AND estado != 'anulada' ORDER BY id DESC LIMIT 1", (db.hoy(), numero),
        ).fetchone()
        if not v:
            return _texto(con, "texto_no_encontrado", numero)
        if v["estado_pedido"] == "entregado":
            return _texto(con, "texto_entregado", numero)
        venta_id, listo = v["id"], v["estado_pedido"] == "listo"
    finally:
        con.close()

    # Si ya esta listo se le contesta aqui mismo: el aviso nace respondido,
    # no pendiente, para que el hilo de envios no le mande otro encima.
    registrar(venta_id, telefono, origen="whatsapp", si_listo="respondido")
    con = db.conectar()
    try:
        return _texto(con, "texto_ya_listo" if listo else "texto_registrado", numero)
    finally:
        con.close()


# ------------------------------------------------------------------ despacho

def _despachar():
    ultima_limpieza = 0
    while not _parar.is_set():
        try:
            _enviar_pendientes()
            if time.monotonic() - ultima_limpieza > 3600:
                limpiar_viejos()
                ultima_limpieza = time.monotonic()
        except Exception as e:
            _log(f"fallo despachando avisos: {e}")
        _despertar.wait(SEGUNDOS_REINTENTO)
        _despertar.clear()


def _enviar_pendientes():
    con = db.conectar()
    try:
        filas = [dict(f) for f in con.execute(
            "SELECT a.id, a.telefono, a.intentos, v.numero_pedido FROM avisos a "
            "JOIN ventas v ON v.id = a.venta_id WHERE a.estado = 'pendiente' ORDER BY a.id"
        )]
        plantilla = _texto(con, "texto_listo")
    finally:
        con.close()                 # no tener la base tomada mientras se habla con Node

    for f in filas:
        if _parar.is_set():
            return
        texto = plantilla.replace("{numero}", str(f["numero_pedido"]))
        ok, error, definitivo = enviar(f["telefono"], texto)
        con = db.conectar()
        try:
            if ok:
                con.execute("UPDATE avisos SET estado = 'enviado', enviado_en = ?, error = NULL "
                            "WHERE id = ?", (db.ahora(), f["id"]))
            else:
                intentos = f["intentos"] + 1
                estado = "fallo" if (definitivo or intentos >= MAX_INTENTOS) else "pendiente"
                con.execute("UPDATE avisos SET intentos = ?, error = ?, estado = ? WHERE id = ?",
                            (intentos, error, estado, f["id"]))
                if estado == "fallo":
                    _log(f"aviso del pedido {f['numero_pedido']} perdido: {error}")
            con.commit()
        finally:
            con.close()


# ====================================================================== puente

def _pedir(ruta, datos=None, metodo=None, timeout=5):
    """Habla con el servicio de Node. Devuelve (codigo, dict)."""
    cuerpo = json.dumps(datos).encode() if datos is not None else None
    req = urllib.request.Request(URL + ruta, data=cuerpo,
                                 method=metodo or ("POST" if datos is not None else "GET"))
    if cuerpo is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"error": f"HTTP {e.code}"}
    except Exception as e:
        return 0, {"error": f"El servicio de WhatsApp no responde ({type(e).__name__})"}


def estado():
    base = {"activo": ACTIVO, "servicio": False, "conectado": False, "numero": None,
            "nombre": None, "qr_pendiente": False, "ultimo_error": None}
    if not ACTIVO:
        base["ultimo_error"] = "WhatsApp desactivado en esta ejecucion"
        return base
    codigo, d = _pedir("/estado", timeout=3)
    if codigo == 200:
        base.update(d)
    else:
        base["ultimo_error"] = (_puente.error if _puente and _puente.error else d.get("error"))
    if base["numero"]:
        base["enlace_mostrador"] = enlace_mostrador(base["numero"])
    return base


def qr():
    codigo, d = _pedir("/qr", timeout=3)
    return d.get("qr") if codigo == 200 else None


def enviar(telefono, texto):
    """-> (ok, error, definitivo). Definitivo = no vale la pena reintentar."""
    if not ACTIVO:
        return False, "WhatsApp desactivado", True
    codigo, d = _pedir("/enviar", {"telefono": telefono, "texto": texto}, timeout=30)
    if codigo == 200 and d.get("ok"):
        return True, None, False
    return False, d.get("error", f"HTTP {codigo}"), codigo in (400, 404)


def cerrar_sesion():
    return _pedir("/cerrar-sesion", {}, timeout=15)


def enlace_mostrador(numero):
    return f"https://wa.me/{numero}?text=Pedido%20"


def qr_png(texto):
    import qrcode
    im = qrcode.make(texto, box_size=8, border=2)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _node():
    for candidato in (os.environ.get("WSP_NODE"),
                      os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs", "node.exe"),
                      shutil.which("node")):
        if candidato and os.path.exists(candidato):
            return candidato
    return None


class Puente(threading.Thread):
    """Mantiene corriendo whatsapp/servicio.js, sin ventana, y lo reinicia si se cae."""

    def __init__(self):
        super().__init__(name="puente-whatsapp", daemon=True)
        self.proceso = None
        self.error = None
        self._parar = threading.Event()

    def run(self):
        try:
            if not self._preparar():
                _log(f"no se pudo preparar el servicio: {self.error}")
                return
        except Exception as e:
            self.error = f"No se pudo preparar el servicio de WhatsApp: {e}"
            _log(self.error)
            return
        espera = 2
        while not self._parar.is_set():
            arrancado = time.monotonic()
            self._lanzar()
            while not self._parar.is_set() and self.proceso.poll() is None:
                self._parar.wait(2)
            if self._parar.is_set():
                break
            _log(f"el servicio de WhatsApp se cerro solo (codigo {self.proceso.returncode})")
            if time.monotonic() - arrancado > 120:
                espera = 2
            self._parar.wait(espera)
            espera = min(espera * 2, 60)

    def _preparar(self):
        node = _node()
        if not node:
            self.error = "No se encontro Node.js (se esperaba en %LOCALAPPDATA%\\Programs\\nodejs)"
            return False
        self.node = node
        os.makedirs(RUNTIME, exist_ok=True)
        for nombre in ("package.json", "servicio.js"):
            origen, destino = os.path.join(FUENTE, nombre), os.path.join(RUNTIME, nombre)
            if not os.path.exists(destino) or _hash(origen) != _hash(destino):
                shutil.copy2(origen, destino)
        marca = os.path.join(RUNTIME, ".instalado")
        huella = _hash(os.path.join(RUNTIME, "package.json"))
        instalado = os.path.isdir(os.path.join(RUNTIME, "node_modules")) and \
            os.path.exists(marca) and open(marca).read().strip() == huella
        if not instalado:
            _log("instalando las dependencias de Node (solo la primera vez)...")
            npm = os.path.join(os.path.dirname(node), "npm.cmd")
            r = subprocess.run(
                [npm, "install", "--no-fund", "--no-audit", "--loglevel=error"],
                cwd=RUNTIME, capture_output=True, text=True, timeout=900,
                creationflags=CREATE_NO_WINDOW,
            )
            if r.returncode != 0:
                self.error = "No se pudieron instalar las dependencias de Node: " + \
                    (r.stderr or r.stdout).strip()[-400:]
                return False
            with open(marca, "w") as f:
                f.write(huella)
            _log("dependencias de Node instaladas")
        return True

    def _lanzar(self):
        try:
            if os.path.getsize(REGISTRO) > 2_000_000:
                os.replace(REGISTRO, REGISTRO + ".1")
        except OSError:
            pass
        entorno = dict(os.environ, WSP_PUERTO=str(PUERTO), WSP_DATOS=RUNTIME,
                       POS_URL=f"http://127.0.0.1:{os.environ.get('POS_PUERTO', 8000)}")
        salida = open(REGISTRO, "ab")
        try:
            self.proceso = subprocess.Popen(
                [self.node, os.path.join(RUNTIME, "servicio.js")], cwd=RUNTIME, env=entorno,
                stdin=subprocess.DEVNULL, stdout=salida, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        finally:
            salida.close()
        _log(f"servicio de WhatsApp lanzado (pid {self.proceso.pid})")

    def detener(self):
        self._parar.set()
        p = self.proceso
        if p is None or p.poll() is not None:
            return
        _pedir("/apagar", {}, timeout=2)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()


def _hash(ruta):
    with open(ruta, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ================================================================ arranque

def iniciar():
    global _hilo, _puente
    if not ACTIVO:
        _log("desactivado (pruebas o POS_WSP=0)")
        return
    _hilo = threading.Thread(target=_despachar, name="avisos-whatsapp", daemon=True)
    _hilo.start()
    if not EXTERNO:
        _puente = Puente()
        _puente.start()
    _log(f"avisos activos; servicio en {URL}")


def detener():
    _parar.set()
    _despertar.set()
    if _puente is not None:
        _puente.detener()
