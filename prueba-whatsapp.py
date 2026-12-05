"""Avisos por WhatsApp: registro del numero, envio al marcar listo, reintentos,
mensajes entrantes y cuidado del dato personal.

No toca WhatsApp de verdad: levanta un servicio de mentira que se hace pasar
por whatsapp/servicio.js y anota lo que le piden mandar. Base temporal.
"""

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    _PUERTO_FALSO = _s.getsockname()[1]

os.environ["POS_WSP_URL"] = f"http://127.0.0.1:{_PUERTO_FALSO}"
os.environ["POS_WSP_EXTERNO"] = "1"
os.environ["POS_WSP_REINTENTO"] = "1"

from ayuda_prueba import Marcador, ServidorTemporal  # noqa: E402

m = Marcador()


# ------------------------------------------------- un WhatsApp de mentira

class Falso:
    conectado = True
    numero = "56911112222"
    qr = None
    fallar = None          # None | (codigo, error) para /enviar
    sin_whatsapp = set()   # numeros a los que se contesta 404
    enviados = []


class Manejador(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, codigo, datos):
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        if self.path == "/estado":
            return self._json(200, {"servicio": True, "conectado": Falso.conectado,
                                    "numero": Falso.numero if Falso.conectado else None,
                                    "nombre": "Prueba", "qr_pendiente": Falso.qr is not None,
                                    "ultimo_error": None, "enviados": len(Falso.enviados),
                                    "recibidos": 0})
        if self.path == "/qr":
            return self._json(200, {"qr": Falso.qr})
        self._json(404, {"error": "no existe"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        datos = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/enviar":
            if Falso.fallar:
                return self._json(Falso.fallar[0], {"error": Falso.fallar[1]})
            if datos.get("telefono") in Falso.sin_whatsapp:
                return self._json(404, {"error": "Ese numero no tiene WhatsApp"})
            Falso.enviados.append(datos)
            return self._json(200, {"ok": True, "id": f"id{len(Falso.enviados)}"})
        if self.path == "/cerrar-sesion":
            Falso.conectado = False
            Falso.qr = "QR-NUEVO"
            return self._json(200, {"ok": True})
        self._json(404, {"error": "no existe"})


falso = ThreadingHTTPServer(("127.0.0.1", _PUERTO_FALSO), Manejador)
threading.Thread(target=falso.serve_forever, daemon=True).start()


def esperar(condicion, segundos=8):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.2)
    return False


def enviados_a(telefono):
    return [e for e in Falso.enviados if e["telefono"] == telefono]


with ServidorTemporal() as s:
    print(f"Servidor de pruebas en {s.base}; WhatsApp de mentira en {os.environ['POS_WSP_URL']}\n")
    # Para que wsp/db, importados mas abajo en ESTE proceso, miren la base temporal
    os.environ["POS_DB"] = os.path.join(s.carpeta, "pos.db")

    import urllib.request
    import urllib.error

    def cabecera(ruta):
        try:
            with urllib.request.urlopen(s.base + ruta) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            return e.code, "", b""

    cafe = s.pedir("/api/articulos", {"nombre": "Cafe", "precio": 2000,
                                      "controla_stock": False, "requiere_preparacion": True})
    agua = s.pedir("/api/articulos", {"nombre": "Agua", "precio": 1000, "stock": 50,
                                      "controla_stock": True, "requiere_preparacion": False})
    C, A = cafe["id"], agua["id"]

    def vender(articulo):
        return s.pedir("/api/ventas", {"items": [{"articulo_id": articulo, "cantidad": 1}],
                                       "medio_pago": "efectivo"})

    def aviso_de(venta_id):
        return [a for a in s.pedir("/api/wsp/avisos")["avisos"] if a["venta_id"] == venta_id]

    print("=== 1. estado y codigos QR ===")
    e = s.pedir("/api/wsp/estado")
    m.check("servicio arriba", e["servicio"], True)
    m.check("conectado", e["conectado"], True)
    m.check("enlace del mostrador", e["enlace_mostrador"], "https://wa.me/56911112222?text=Pedido%20")
    m.check("ajustes con texto por defecto", "{numero}" in e["ajustes"]["texto_listo"], True)
    codigo, tipo, cuerpo = cabecera("/api/wsp/mostrador.png")
    m.check("QR del mostrador es PNG", (codigo, tipo, cuerpo[:4]), (200, "image/png", b"\x89PNG"))
    m.check("sin QR de vinculacion cuando esta conectado", cabecera("/api/wsp/qr.png")[0], 404)
    Falso.qr = "2@algo-de-prueba"
    m.check("QR de vinculacion cuando lo hay", cabecera("/api/wsp/qr.png")[0], 200)
    Falso.qr = None

    print("\n=== 2. la cajera anota el celular ===")
    v1 = vender(C)
    m.check("la venta genero pedido", v1["numero_pedido"], 1)
    r = s.pedir(f"/api/ventas/{v1['id']}/aviso", {"telefono": "9 1234 5678"})
    m.check("numero normalizado y bonito", r["telefono"], "+56 9 1234 5678")
    m.check("queda esperando", r["estado"], "esperando")
    m.check("rechaza un numero raro",
            s.pedir(f"/api/ventas/{v1['id']}/aviso", {"telefono": "12345"}).get("_codigo"), 400)
    sin_pedido = vender(A)
    m.check("rechaza una venta sin pedido",
            s.pedir(f"/api/ventas/{sin_pedido['id']}/aviso", {"telefono": "912345678"}).get("_codigo"), 400)
    m.check("rechaza una venta inexistente",
            s.pedir("/api/ventas/9999/aviso", {"telefono": "912345678"}).get("_codigo"), 404)
    m.check("todavia no se mando nada", len(Falso.enviados), 0)

    print("\n=== 3. al marcar listo, sale el aviso ===")
    r = s.pedir(f"/api/pedidos/{v1['id']}/listo", metodo="POST")
    m.check("el listo cuenta un aviso por mandar", r["avisos"], 1)
    m.afirmar("llego al WhatsApp de mentira", esperar(lambda: len(enviados_a("56912345678")) == 1))
    env = enviados_a("56912345678")[0]
    m.check("con el numero de pedido", "1" in env["texto"] and "listo" in env["texto"], True)
    m.afirmar("queda como enviado", esperar(lambda: aviso_de(v1["id"])[0]["estado"] == "enviado"))
    m.afirmar("con hora de envio", aviso_de(v1["id"])[0]["enviado_en"] is not None)

    print("\n=== 4. deshacer y volver a marcar no repite el aviso ===")
    s.pedir(f"/api/pedidos/{v1['id']}/volver", metodo="POST")
    s.pedir(f"/api/pedidos/{v1['id']}/listo", metodo="POST")
    time.sleep(2.5)
    m.check("sigue habiendo un solo envio", len(enviados_a("56912345678")), 1)

    print("\n=== 5. al entregar, el numero se enmascara ===")
    s.pedir(f"/api/pedidos/{v1['id']}/entregado", metodo="POST")
    m.check("telefono enmascarado", aviso_de(v1["id"])[0]["telefono"], "+56 9 **** 5678")
    m.check("no se puede anotar en un pedido entregado",
            s.pedir(f"/api/ventas/{v1['id']}/aviso", {"telefono": "912345678"}).get("_codigo"), 400)

    print("\n=== 6. el cliente escribe primero (QR del mostrador) ===")
    v2 = vender(C)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56987654321", "nombre": "Ana", "texto": "Pedido 2"})
    m.check("le confirma que se le avisara", "2" in r["responder"] and "aviso" in r["responder"], True)
    a2 = aviso_de(v2["id"])
    m.check("aviso registrado desde whatsapp", (len(a2), a2[0]["origen"], a2[0]["estado"]),
            (1, "whatsapp", "esperando"))
    r = s.pedir("/api/wsp/entrante", {"telefono": "56987654321", "texto": "pedido 2 de nuevo"})
    m.check("escribir dos veces no duplica", len(aviso_de(v2["id"])), 1)
    s.pedir(f"/api/pedidos/{v2['id']}/listo", metodo="POST")
    m.afirmar("y recibe el aviso al estar listo", esperar(lambda: len(enviados_a("56987654321")) == 1))

    print("\n=== 7. otras cosas que puede escribir el cliente ===")
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000001", "texto": "Hola"})
    m.check("sin numero: le explica que mande el numero", "número de tu pedido" in r["responder"], True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000001", "texto": "99"})
    m.check("pedido inexistente", "No encuentro el pedido 99" in r["responder"], True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000001", "texto": "1"})
    m.check("pedido ya entregado", "ya fue entregado" in r["responder"], True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000002", "texto": "#2"})
    m.check("pedido ya listo: se le dice ahi mismo", "ya está listo" in r["responder"], True)
    a = [x for x in aviso_de(v2["id"]) if x["telefono"] == "+56 9 0000 0002"]
    m.check("y queda como respondido, sin envio aparte", a[0]["estado"] if a else None, "respondido")
    m.check("no salio nada por la cola para ese numero", len(enviados_a("56900000002")), 0)
    m.check("entrante solo desde este equipo (es local): responde", "_codigo" in r, False)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000003", "texto": "Hola, somos 3, pedido 99"})
    m.check("toma el numero que sigue a 'pedido'", "No encuentro el pedido 99" in r["responder"], True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000003", "texto": "somos 3 y es el 98"})
    m.check("sin 'pedido', toma el ultimo numero", "No encuentro el pedido 98" in r["responder"], True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000003",
                                      "texto": "mi numero es 56912345678901234567890"})
    m.check("un numero enorme no revienta: se toma como sin pedido",
            "número de tu pedido" in (r.get("responder") or ""), True)
    r = s.pedir("/api/wsp/entrante", {"telefono": "56900000003", "texto": "fono 56912345678, pedido 97"})
    m.check("ignora el telefono y toma el pedido", "No encuentro el pedido 97" in r["responder"], True)

    print("\n=== 8. WhatsApp caido: reintenta y no traba nada ===")
    v4 = vender(C)
    s.pedir(f"/api/ventas/{v4['id']}/aviso", {"telefono": "+56 9 4444 4444"})
    Falso.fallar = (503, "WhatsApp no esta conectado")
    s.pedir(f"/api/pedidos/{v4['id']}/listo", metodo="POST")
    m.afirmar("queda pendiente con intentos y error",
              esperar(lambda: (lambda a: a["estado"] == "pendiente" and a["intentos"] >= 1
                               and "conectado" in (a["error"] or ""))(aviso_de(v4["id"])[0])))
    m.check("mientras tanto la caja sigue vendiendo", vender(A).get("_codigo"), None)
    Falso.fallar = None
    m.afirmar("al volver WhatsApp, sale solo", esperar(lambda: len(enviados_a("56944444444")) == 1, 10))
    m.afirmar("y queda enviado", esperar(lambda: aviso_de(v4["id"])[0]["estado"] == "enviado"))

    print("\n=== 9. un numero sin WhatsApp falla de inmediato, sin insistir ===")
    v5 = vender(C)
    Falso.sin_whatsapp.add("56955555555")
    s.pedir(f"/api/ventas/{v5['id']}/aviso", {"telefono": "955555555"})
    s.pedir(f"/api/pedidos/{v5['id']}/listo", metodo="POST")
    m.afirmar("marcado como fallo", esperar(lambda: aviso_de(v5["id"])[0]["estado"] == "fallo"))
    a5 = aviso_de(v5["id"])[0]
    m.check("con un solo intento y el motivo", (a5["intentos"], "no tiene WhatsApp" in (a5["error"] or "")),
            (1, True))

    print("\n=== 10. textos configurables ===")
    aj = s.pedir("/api/wsp/ajustes", {"texto_listo": "Pedido {numero} listo, ven a buscarlo",
                                       "qr_en_pantalla": False}, metodo="PUT")
    m.check("guarda el texto", aj["texto_listo"], "Pedido {numero} listo, ven a buscarlo")
    m.check("guarda el QR en pantalla", aj["qr_en_pantalla"], False)
    v6 = vender(C)
    s.pedir(f"/api/ventas/{v6['id']}/aviso", {"telefono": "966666666"})
    s.pedir(f"/api/pedidos/{v6['id']}/listo", metodo="POST")
    m.afirmar("el aviso usa el texto nuevo",
              esperar(lambda: any(e["texto"] == f"Pedido {v6['numero_pedido']} listo, ven a buscarlo"
                                  for e in enviados_a("56966666666"))))
    aj = s.pedir("/api/wsp/ajustes", {"texto_listo": "   "}, metodo="PUT")
    m.check("vacio vuelve al texto por defecto", "{numero}" in aj["texto_listo"] and "listo" in aj["texto_listo"], True)

    print("\n=== 11. prueba de envio y cierre de sesion ===")
    r = s.pedir("/api/wsp/prueba", {"telefono": "9 7777 7777"})
    m.check("manda la prueba", r.get("ok"), True)
    m.check("al numero normalizado", len(enviados_a("56977777777")), 1)
    m.check("prueba con numero malo", s.pedir("/api/wsp/prueba", {"telefono": "abc"}).get("_codigo"), 400)
    s.pedir("/api/wsp/cerrar-sesion", {}, metodo="POST")
    e = s.pedir("/api/wsp/estado")
    m.check("desconectado con QR pendiente", (e["conectado"], e["qr_pendiente"]), (False, True))
    m.check("sin numero no hay QR de mostrador", cabecera("/api/wsp/mostrador.png")[0], 404)
    Falso.conectado = True
    Falso.qr = None

    print("\n=== 12. el informe del turno cuenta los avisos ===")
    t = s.pedir("/api/turnos/actual")
    m.check("enviados (v1, v2, v4, v6) + respondido", t["pedidos"]["avisos"]["enviados"], 5)
    m.check("fallidos (v5)", t["pedidos"]["avisos"]["fallidos"], 1)

    print("\n=== 13. avisos viejos: se cancelan y pierden el numero ===")
    import sqlite3
    con = sqlite3.connect(os.environ["POS_DB"])
    con.execute("UPDATE avisos SET creado_en = '2020-01-01T10:00:00' WHERE venta_id = ?", (v2["id"],))
    con.commit()
    con.close()
    import wsp
    wsp.limpiar_viejos()
    a2 = aviso_de(v2["id"])
    m.check("numeros viejos enmascarados", all("*" in a["telefono"] for a in a2), True)
    m.check("el que ya se envio sigue como enviado",
            sorted(a["estado"] for a in a2), ["enviado", "respondido"])

    print("\n=== 14. normalizacion de celulares chilenos ===")
    for entrada, esperado in [("912345678", "56912345678"), ("+56 9 1234 5678", "56912345678"),
                              ("56912345678", "56912345678"), ("0056912345678", "56912345678"),
                              ("9-1234-5678", "56912345678")]:
        m.check(f"{entrada!r}", wsp.normalizar(entrada), esperado)
    for malo in ("812345678", "1234", "+1 555 123 4567", ""):
        try:
            wsp.normalizar(malo)
            m.afirmar(f"rechaza {malo!r}", False)
        except ValueError:
            m.afirmar(f"rechaza {malo!r}", True)
    m.check("enmascarar", wsp.enmascarar("56912345678"), "569****5678")
    m.check("bonito enmascarado", wsp.bonito("569****5678"), "+56 9 **** 5678")

    print("\n=== 15. anular un pedido: no se avisa y el numero se enmascara ===")
    v7 = vender(C)
    s.pedir(f"/api/ventas/{v7['id']}/aviso", {"telefono": "977777000"})
    s.pedir(f"/api/ventas/{v7['id']}/anular", metodo="POST")
    a7 = aviso_de(v7["id"])[0]
    m.check("aviso cancelado y enmascarado", (a7["estado"], "*" in a7["telefono"]), ("cancelado", True))
    m.check("no se puede marcar listo un pedido anulado",
            s.pedir(f"/api/pedidos/{v7['id']}/listo", metodo="POST").get("_codigo"), 400)
    time.sleep(1.5)
    m.check("no salio ningun mensaje", len(enviados_a("56977777000")), 0)

    print("\n=== 16. con WhatsApp apagado, al arrancar igual se enmascaran los viejos ===")
    v8 = vender(C)
    s.pedir(f"/api/ventas/{v8['id']}/aviso", {"telefono": "988880000"})
    con = sqlite3.connect(os.environ["POS_DB"])
    con.execute("UPDATE avisos SET creado_en = '2020-01-01T10:00:00' WHERE venta_id = ?", (v8["id"],))
    con.commit()
    con.close()
    s.reiniciar(POS_WSP="0")
    m.check("WhatsApp apagado en este arranque", s.pedir("/api/wsp/estado")["activo"], False)
    a8 = aviso_de(v8["id"])[0]
    m.check("numero viejo enmascarado al arrancar", (a8["estado"], "*" in a8["telefono"]),
            ("cancelado", True))

falso.shutdown()
sys.exit(m.resumen())
