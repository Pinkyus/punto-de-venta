"""Prueba del respaldo: copia consistente, verificacion, rotacion y restauracion.

No necesita el servidor corriendo. Trabaja sobre una base temporal (POS_DB)
que se borra al terminar: no toca la base real ni los respaldos de verdad.
"""

import os
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

# Base temporal ANTES de importar db, para no tocar nunca la real ni los
# respaldos de verdad. respaldo.destinos() tambien se limita a lo temporal.
_TMP = tempfile.mkdtemp(prefix="pos-prueba-respaldo-")
os.environ["POS_DB"] = os.path.join(_TMP, "pos.db")
# restaurar() se niega si hay un servidor en POS_PUERTO: un puerto libre, para
# que la caja de verdad (si esta abierta en este PC) no influya en la prueba.
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    os.environ["POS_PUERTO"] = str(_s.getsockname()[1])

import db
import respaldo

fallos = []


def check(etiqueta, obtenido, esperado):
    ok = obtenido == esperado
    print(f"  [{'OK ' if ok else 'MAL'}] {etiqueta}: {obtenido}"
          + ("" if ok else f"  (esperaba {esperado})"))
    if not ok:
        fallos.append(etiqueta)


def afirmar(etiqueta, condicion, detalle=""):
    print(f"  [{'OK ' if condicion else 'MAL'}] {etiqueta}{' ' + detalle if detalle else ''}")
    if not condicion:
        fallos.append(etiqueta)


print("=== preparacion: base con datos ===")
db.iniciar()

# Que respaldos habia ANTES de la prueba. Al final solo se borra lo que
# esta prueba haya creado: si alguien corre esto con respaldos de verdad
# guardados, no se le puede tocar ni uno.
_previos = {}
for _e, _c in respaldo.destinos():
    _previos[_c] = set(os.listdir(_c)) if os.path.isdir(_c) else set()
con = db.conectar()
con.execute("DELETE FROM venta_items")
con.execute("DELETE FROM ventas")
con.execute("DELETE FROM movimientos_stock")
con.execute("DELETE FROM articulos")
con.execute("INSERT INTO articulos (nombre, precio, stock, controla_stock, "
            "requiere_preparacion, activo, creado_en) VALUES "
            "('Prueba respaldo', 1000, 5, 1, 0, 1, ?)", (db.ahora(),))
art = con.execute("SELECT id FROM articulos").fetchone()["id"]
for i in range(3):
    cur = con.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, "
                      "medio_pago, estado) VALUES (?,?,840,160,1000,'efectivo','completada')",
                      (db.hoy(), db.ahora()))
    con.execute("INSERT INTO venta_items (venta_id, articulo_id, nombre, precio_unitario, "
                "cantidad, subtotal) VALUES (?,?,?,?,?,?)",
                (cur.lastrowid, art, "Prueba respaldo", 1000, 1, 1000))
con.commit()
con.close()
print(f"  base: {db.RUTA_DB}")

print("\n=== 1. la base NO esta dentro de OneDrive ===")
afirmar("ruta fuera de OneDrive", "OneDrive" not in db.RUTA_DB, f"-> {db.RUTA_DB}")

print("\n=== 2. respaldo y verificacion ===")
inf = respaldo.hacer_respaldo(verboso=False)
check("ok", inf["ok"], True)
check("integridad", inf["verificacion"]["integridad"], "ok")
check("ventas copiadas", inf["verificacion"]["ventas"], 3)
check("articulos copiados", inf["verificacion"]["articulos"], 1)
afirmar("llego a algun destino", any(d["ok"] for d in inf["destinos"]))
for d in inf["destinos"]:
    print(f"       {d['destino']}: {'ok' if d['ok'] else d.get('error')}  {d['ruta']}")

print("\n=== 3. copia consistente CON la base en uso ===")
# Se deja una transaccion abierta escribiendo, como si hubiera una venta a medias
otra = db.conectar()
otra.execute("BEGIN IMMEDIATE")
otra.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
             "VALUES (?,?,840,160,1000,'debito','completada')", (db.hoy(), db.ahora()))
inf2 = respaldo.hacer_respaldo(verboso=False)
otra.rollback()
otra.close()
check("respaldo con la base ocupada", inf2["ok"], True)
check("integridad", inf2["verificacion"]["integridad"], "ok")
check("no copio la venta sin confirmar", inf2["verificacion"]["ventas"], 3)

print("\n=== 3b. una venta que entra durante el respaldo no lo hace fallar ===")
_snapshot_real = respaldo._snapshot


def _snapshot_con_venta(destino_tmp):
    _snapshot_real(destino_tmp)
    c = db.conectar()                # entra una venta justo despues de copiar
    c.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
              "VALUES (?,?,840,160,1000,'efectivo','completada')", (db.hoy(), db.ahora()))
    c.commit()
    c.close()


respaldo._snapshot = _snapshot_con_venta
inf3 = respaldo.hacer_respaldo(verboso=False)
respaldo._snapshot = _snapshot_real
check("respaldo ok aunque entro una venta", inf3["ok"], True)
c = db.conectar()
c.execute("DELETE FROM ventas WHERE id = (SELECT MAX(id) FROM ventas)")   # se deja como estaba
c.commit()
c.close()

print("\n=== 3c. un respaldo fallido tambien se imprime ===")
impresos = []
_imprimir_real = respaldo._imprimir
respaldo._imprimir = impresos.append


def _snapshot_que_pierde(destino_tmp):
    _snapshot_real(destino_tmp)
    c = sqlite3.connect(destino_tmp)
    c.execute("DELETE FROM venta_items")
    c.execute("DELETE FROM ventas")
    c.commit()
    c.close()


respaldo._snapshot = _snapshot_que_pierde
inf4 = respaldo.hacer_respaldo(verboso=True)
respaldo._snapshot = _snapshot_real
respaldo._imprimir = _imprimir_real
check("detecta la copia con menos ventas", inf4["ok"], False)
afirmar("el error dice por que", "ventas" in (inf4.get("error") or ""), f"({inf4.get('error')})")
check("se imprimio el fallo", len(impresos), 1)

print("\n=== 3e. tres respaldos a la vez no se pisan ===")
resultados = []
adentro = {"ahora": 0, "max": 0}


def _snapshot_lento(destino_tmp):    # cuenta cuantos respaldos copian a la vez
    adentro["ahora"] += 1
    adentro["max"] = max(adentro["max"], adentro["ahora"])
    _snapshot_real(destino_tmp)
    time.sleep(0.3)
    adentro["ahora"] -= 1


respaldo._snapshot = _snapshot_lento
hilos = [threading.Thread(target=lambda: resultados.append(respaldo.hacer_respaldo(verboso=False)))
         for _ in range(3)]
for h in hilos:
    h.start()
for h in hilos:
    h.join()
respaldo._snapshot = _snapshot_real
check("los tres ok", [r["ok"] for r in resultados], [True, True, True])
check("de a uno, nunca dos a la vez", adentro["max"], 1)

print("\n=== 3d.los celulares de clientes llegan enmascarados al respaldo ===")
c = db.conectar()
vid = c.execute("SELECT MIN(id) AS i FROM ventas").fetchone()["i"]
c.execute("INSERT INTO avisos (venta_id, telefono, origen, creado_en) VALUES (?,?,?,?)",
          (vid, "56912345678", "caja", db.ahora()))
c.commit()
c.close()
inf5 = respaldo.hacer_respaldo(verboso=False)
check("respaldo ok", inf5["ok"], True)
d5 = next(d for d in inf5["destinos"] if d["ok"])
c = sqlite3.connect(os.path.join(d5["ruta"], inf5["archivo"]))
check("en la copia va enmascarado", c.execute("SELECT telefono FROM avisos").fetchone()[0], "569****5678")
c.close()
with open(os.path.join(d5["ruta"], inf5["archivo"]), "rb") as f:
    afirmar("el numero entero no queda en el archivo", b"56912345678" not in f.read())
c = db.conectar()
check("en la base de la caja sigue entero", c.execute("SELECT telefono FROM avisos").fetchone()[0],
      "56912345678")
c.execute("DELETE FROM avisos")
c.commit()
c.close()

print("\n=== 4. el archivo copiado se abre y tiene los datos ===")
destino = next(d for d in inf["destinos"] if d["ok"])
ruta = os.path.join(destino["ruta"], inf["archivo"])
afirmar("el archivo existe", os.path.isfile(ruta))
c = sqlite3.connect(ruta)
check("ventas en el archivo", c.execute("SELECT COUNT(*) FROM ventas").fetchone()[0], 3)
check("nombre del articulo", c.execute("SELECT nombre FROM articulos").fetchone()[0],
      "Prueba respaldo")
c.close()

print("\n=== 5. rotacion: no se acumulan infinitas copias ===")
carpeta = destino["ruta"]
# Copias falsas viejas, todas del mismo dia para que solo sobrevivan las recientes
base = datetime.now().strftime("%Y%m%d")
for i in range(40):
    open(os.path.join(carpeta, f"pos-{base}-0{i:05d}.db"), "w").close()
antes = len([f for f in os.listdir(carpeta) if f.startswith("pos-")])
respaldo.hacer_respaldo(verboso=False)
despues = len([f for f in os.listdir(carpeta) if f.startswith("pos-")])
afirmar("borro copias viejas", despues < antes, f"{antes} -> {despues}")
afirmar("no borro de mas", despues >= respaldo.MANTENER_RECIENTES,
        f"quedan {despues}, minimo {respaldo.MANTENER_RECIENTES}")

print("\n=== 6. estado y ultimo ===")
u = respaldo.ultimo()
afirmar("hay un ultimo respaldo", u is not None)
if u:
    edad = (datetime.now() - datetime.fromisoformat(u["cuando"])).total_seconds()
    afirmar("es reciente", edad < 120, f"{int(edad)} s")

print("\n=== 7. restaurar ===")
# Se agrega una venta mas, se restaura, y esa venta debe desaparecer
con = db.conectar()
con.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
            "VALUES (?,?,840,160,1000,'credito','completada')", (db.hoy(), db.ahora()))
con.commit()
antes_restaurar = con.execute("SELECT COUNT(*) FROM ventas").fetchone()[0]
con.close()
check("ventas antes de restaurar", antes_restaurar, 4)

respaldo.restaurar(ruta)
con = db.conectar()
check("ventas tras restaurar", con.execute("SELECT COUNT(*) FROM ventas").fetchone()[0], 3)
con.close()

sobrantes = [f for f in os.listdir(db.CARPETA_DATOS) if ".antes-de-restaurar-" in f]
afirmar("guardo la base anterior antes de pisarla", len(sobrantes) >= 1)

print("\n=== 7b. la base apartada incluye lo que solo estaba en el -wal ===")
# Se simula una caida: una venta confirmada que solo vive en el -wal (sin
# volcar a pos.db) y el proceso muerto sin cerrar ordenado.
time.sleep(1.1)                      # otro nombre para la copia "antes-de-restaurar"
con = db.conectar()
con.execute("PRAGMA wal_autocheckpoint = 0")
con.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
            "VALUES (?,?,840,160,1000,'efectivo','completada')", (db.hoy(), db.ahora()))
con.commit()
caida = os.path.join(_TMP, "caida")
os.makedirs(caida)
for suf in ("", "-wal"):
    shutil.copy2(db.RUTA_DB + suf, os.path.join(caida, "pos.db" + suf))
con.close()
for suf in ("", "-wal"):
    shutil.copy2(os.path.join(caida, "pos.db" + suf), db.RUTA_DB + suf)
afirmar("hay un -wal con datos", os.path.getsize(db.RUTA_DB + "-wal") > 0)
antes = set(f for f in os.listdir(db.CARPETA_DATOS) if ".antes-de-restaurar-" in f)
respaldo.restaurar(ruta)
nuevo = [f for f in os.listdir(db.CARPETA_DATOS) if ".antes-de-restaurar-" in f and f not in antes]
check("se aparto la base", len(nuevo), 1)
if nuevo:
    c = sqlite3.connect(os.path.join(db.CARPETA_DATOS, nuevo[0]))
    check("la apartada trae la venta del -wal",
          c.execute("SELECT COUNT(*) FROM ventas").fetchone()[0], 4)
    c.close()

print("\n=== 7d. con la base actual danada, igual se restaura ===")
time.sleep(1.1)                      # otro nombre para la copia "antes-de-restaurar"
for suf in ("-wal", "-shm"):
    if os.path.exists(db.RUTA_DB + suf):
        os.remove(db.RUTA_DB + suf)
with open(db.RUTA_DB, "wb") as f:
    f.write(b"basura que no es una base" * 200)
antes = set(f for f in os.listdir(db.CARPETA_DATOS) if ".antes-de-restaurar-" in f)
try:
    respaldo.restaurar(ruta)
    afirmar("restaura sobre una base danada", True)
except Exception as e:
    afirmar("restaura sobre una base danada", False, f"-> {type(e).__name__}: {e}")
c = db.conectar()
check("la base quedo como la copia", c.execute("SELECT COUNT(*) FROM ventas").fetchone()[0], 3)
c.close()
nuevo = [f for f in os.listdir(db.CARPETA_DATOS) if ".antes-de-restaurar-" in f and f not in antes]
afirmar("aparto los bytes danados tal cual", len(nuevo) == 1 and
        open(os.path.join(db.CARPETA_DATOS, nuevo[0]), "rb").read().startswith(b"basura"))

print("\n=== 7c. no restaura con el servidor corriendo ===")


class _Salud(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *a):
        pass


falso = HTTPServer(("127.0.0.1", int(os.environ["POS_PUERTO"])), _Salud)
threading.Thread(target=falso.serve_forever, daemon=True).start()
con = db.conectar()
con.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
            "VALUES (?,?,840,160,1000,'efectivo','completada')", (db.hoy(), db.ahora()))
con.commit()
con.close()
try:
    respaldo.restaurar(ruta)
    afirmar("se niega con el servidor vivo", False)
except RuntimeError as e:
    afirmar("se niega con el servidor vivo", True, f"({e})")
con = db.conectar()
check("la base quedo intacta", con.execute("SELECT COUNT(*) FROM ventas").fetchone()[0], 4)
con.close()
falso.shutdown()
falso.server_close()

print("\n=== 8. no restaura un archivo corrupto ===")
malo = os.path.join(db.CARPETA_DATOS, "corrupto.db")
with open(malo, "wb") as f:
    f.write(b"esto no es una base de datos" * 50)
try:
    respaldo.restaurar(malo)
    afirmar("rechaza el archivo corrupto", False)
except Exception as e:
    afirmar("rechaza el archivo corrupto", True, f"({type(e).__name__})")
os.remove(malo)

print("\n=== limpieza ===")
shutil.rmtree(_TMP, ignore_errors=True)
print(f"  carpeta temporal borrada entera: {_TMP}")

print()
print(f"FALLARON {len(fallos)}: " + ", ".join(fallos) if fallos else "Todo correcto.")
