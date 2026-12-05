"""Una base creada con una version anterior tiene que arrancar sin romperse.

Las demas pruebas parten de una base nueva, que ya nace con todas las
columnas. Esta parte de una base VIEJA (tablas sin las columnas que se
agregaron despues) y comprueba que iniciar() la pone al dia. Es el caso
real: la base del negocio se creo un dia y el codigo siguio cambiando.
"""

import os
import shutil
import sqlite3
import tempfile

_TMP = tempfile.mkdtemp(prefix="pos-prueba-migracion-")
os.environ["POS_DB"] = os.path.join(_TMP, "pos.db")

import db

fallos = []


def afirmar(etiqueta, condicion, detalle=""):
    print(f"  [{'OK ' if condicion else 'MAL'}] {etiqueta}{' ' + detalle if detalle else ''}")
    if not condicion:
        fallos.append(etiqueta)


print("=== se crea una base con el esquema VIEJO ===")
con = sqlite3.connect(db.RUTA_DB)
con.executescript("""
CREATE TABLE articulos (
    id INTEGER PRIMARY KEY, codigo TEXT UNIQUE, nombre TEXT NOT NULL,
    precio INTEGER NOT NULL, stock INTEGER NOT NULL DEFAULT 0,
    controla_stock INTEGER NOT NULL DEFAULT 1,
    requiere_preparacion INTEGER NOT NULL DEFAULT 0,
    activo INTEGER NOT NULL DEFAULT 1, creado_en TEXT NOT NULL
);
CREATE TABLE ventas (
    id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, creada_en TEXT NOT NULL,
    numero_pedido INTEGER, neto INTEGER NOT NULL, iva INTEGER NOT NULL,
    total INTEGER NOT NULL, medio_pago TEXT NOT NULL,
    efectivo_recibido INTEGER, vuelto INTEGER,
    estado TEXT NOT NULL DEFAULT 'completada', anula_a INTEGER, nota TEXT,
    dte_folio INTEGER, dte_estado TEXT, dte_emitida_en TEXT
);
-- grupos_opcion tal como era ANTES del arbol: sin opcion_padre_id
CREATE TABLE grupos_opcion (
    id INTEGER PRIMARY KEY, articulo_id INTEGER NOT NULL, nombre TEXT NOT NULL,
    multiple INTEGER NOT NULL DEFAULT 0, minimo INTEGER NOT NULL DEFAULT 1,
    maximo INTEGER, orden INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE opciones (
    id INTEGER PRIMARY KEY, grupo_id INTEGER NOT NULL, nombre TEXT NOT NULL,
    precio_extra INTEGER NOT NULL DEFAULT 0, activa INTEGER NOT NULL DEFAULT 1,
    orden INTEGER NOT NULL DEFAULT 0
);
-- venta_item_opciones sin 'padre'
CREATE TABLE venta_item_opciones (
    id INTEGER PRIMARY KEY, venta_item_id INTEGER NOT NULL,
    grupo TEXT NOT NULL, nombre TEXT NOT NULL, precio_extra INTEGER NOT NULL DEFAULT 0
);
-- la caja 'una por dia' de antes de los turnos
CREATE TABLE caja_dia (
    fecha TEXT PRIMARY KEY, fondo_inicial INTEGER NOT NULL DEFAULT 0,
    abierta_en TEXT NOT NULL, cerrada_en TEXT, efectivo_contado INTEGER,
    efectivo_sistema INTEGER, diferencia INTEGER, nota TEXT
);
CREATE TABLE movimientos_caja (
    id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, tipo TEXT NOT NULL,
    monto INTEGER NOT NULL, motivo TEXT, creado_en TEXT NOT NULL
);
INSERT INTO articulos (nombre, precio, creado_en) VALUES ('Waffle viejo', 3000, '2026-01-01');
INSERT INTO grupos_opcion (articulo_id, nombre) VALUES (1, 'Relleno');
INSERT INTO opciones (grupo_id, nombre, precio_extra) VALUES (1, 'Manjar', 0);
INSERT INTO ventas (fecha, creada_en, numero_pedido, neto, iva, total, medio_pago)
    VALUES ('2026-01-01', '2026-01-01T10:00:00', 7, 2521, 479, 3000, 'efectivo');
INSERT INTO ventas (fecha, creada_en, numero_pedido, neto, iva, total, medio_pago)
    VALUES ('2026-01-02', '2026-01-02T11:00:00', NULL, 840, 160, 1000, 'debito');
INSERT INTO caja_dia (fecha, fondo_inicial, abierta_en, cerrada_en, efectivo_contado,
    efectivo_sistema, diferencia, nota)
    VALUES ('2026-01-01', 15000, '2026-01-01T09:00:00', '2026-01-01T20:00:00',
            17900, 18000, -100, 'faltaron 100');
INSERT INTO movimientos_caja (fecha, tipo, monto, motivo, creado_en)
    VALUES ('2026-01-01', 'retiro', 2000, 'banco', '2026-01-01T15:00:00');
""")
con.commit()
con.close()
print("  tablas viejas con datos dentro")

print("\n=== arranca el sistema sobre esa base ===")
try:
    db.iniciar()
    afirmar("iniciar() no revienta", True)
except Exception as e:
    afirmar("iniciar() no revienta", False, f"-> {type(e).__name__}: {e}")

copias = [f for f in os.listdir(db.CARPETA_DATOS) if ".pre-migracion-" in f]
afirmar("dejo una copia antes de migrar", len(copias) == 1, f"({copias})")
if copias:
    c = sqlite3.connect(os.path.join(db.CARPETA_DATOS, copias[0]))
    tablas_copia = {f[0] for f in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    afirmar("la copia es la base vieja, sin migrar", "caja_dia" in tablas_copia and "turnos" not in tablas_copia)
    c.close()

con = db.conectar()
cols_grupos ={f["name"] for f in con.execute("PRAGMA table_info(grupos_opcion)")}
cols_vio = {f["name"] for f in con.execute("PRAGMA table_info(venta_item_opciones)")}
cols_ventas = {f["name"] for f in con.execute("PRAGMA table_info(ventas)")}
indices = {f["name"] for f in con.execute("PRAGMA index_list(grupos_opcion)")}

afirmar("grupos_opcion gano opcion_padre_id", "opcion_padre_id" in cols_grupos)
afirmar("venta_item_opciones gano padre", "padre" in cols_vio)
afirmar("ventas gano estado_pedido", "estado_pedido" in cols_ventas)
afirmar("el indice sobre la columna nueva se creo", "idx_grupos_padre" in indices)

print("\n=== los datos viejos siguen ahi y son utilizables ===")
art = con.execute("SELECT nombre FROM articulos").fetchone()
afirmar("el articulo sobrevivio", art and art["nombre"] == "Waffle viejo")
g = con.execute("SELECT nombre, opcion_padre_id FROM grupos_opcion").fetchone()
afirmar("el grupo viejo queda como primer nivel", g and g["opcion_padre_id"] is None)
v = con.execute("SELECT estado_pedido FROM ventas WHERE numero_pedido IS NOT NULL").fetchone()
afirmar("la venta vieja con pedido quedo como entregada", v and v["estado_pedido"] == "entregado",
        f"({v['estado_pedido'] if v else '?'})")

print("\n=== la caja por dia se convirtio en turnos ===")
tablas = {f["name"] for f in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
afirmar("existe turnos", "turnos" in tablas)
afirmar("caja_dia desaparecio", "caja_dia" not in tablas)
t = con.execute("SELECT * FROM turnos").fetchall()
afirmar("un turno por cada caja_dia", len(t) == 1, f"({len(t)})")
if t:
    t = t[0]
    afirmar("conservo el fondo", t["fondo_inicial"] == 15000)
    afirmar("conservo el conteo y la diferencia",
            t["efectivo_contado"] == 17900 and t["diferencia"] == -100)
    afirmar("conservo la nota", t["nota"] == "faltaron 100")
    v1 = con.execute("SELECT turno_id FROM ventas WHERE fecha = '2026-01-01'").fetchone()
    afirmar("la venta de ese dia quedo colgada del turno", v1["turno_id"] == t["id"])
    v2 = con.execute("SELECT turno_id FROM ventas WHERE fecha = '2026-01-02'").fetchone()
    afirmar("la venta de un dia sin caja queda sin turno", v2["turno_id"] is None)
    mv = con.execute("SELECT turno_id FROM movimientos_caja").fetchone()
    afirmar("el movimiento tambien", mv["turno_id"] == t["id"])
con.close()

print("\n=== arrancar por segunda vez no hace nada raro ===")
try:
    db.iniciar()
    afirmar("iniciar() es idempotente", True)
except Exception as e:
    afirmar("iniciar() es idempotente", False, f"-> {e}")
afirmar("sin nada que migrar, no hace otra copia",
        len([f for f in os.listdir(db.CARPETA_DATOS) if ".pre-migracion-" in f]) == 1)

print("\n=== limpieza ===")
shutil.rmtree(_TMP, ignore_errors=True)
print(f"  carpeta temporal borrada: {_TMP}")

print()
print(f"FALLARON {len(fallos)}: " + ", ".join(fallos) if fallos else "Todo correcto.")
