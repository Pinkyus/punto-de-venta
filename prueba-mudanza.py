"""Prueba que una base dejada en la carpeta vieja (dentro de OneDrive) se muda sola."""

import os
import shutil
import sqlite3
import tempfile

# Base temporal ANTES de importar db: esta prueba mueve archivos de sitio,
# y no puede hacer eso con la base de verdad.
_TMP = tempfile.mkdtemp(prefix="pos-prueba-mudanza-")
os.environ["POS_DB"] = os.path.join(_TMP, "destino", "pos.db")
os.makedirs(os.path.dirname(os.environ["POS_DB"]), exist_ok=True)

import db

# La "carpeta vieja" tambien apunta al temporal
db.CARPETA_ANTIGUA = os.path.join(_TMP, "onedrive-simulado", "datos")
db.RUTA_DB_ANTIGUA = os.path.join(db.CARPETA_ANTIGUA, "pos.db")

fallos = []


def afirmar(etiqueta, condicion, detalle=""):
    print(f"  [{'OK ' if condicion else 'MAL'}] {etiqueta}{' ' + detalle if detalle else ''}")
    if not condicion:
        fallos.append(etiqueta)


print("=== se simula una base vieja dentro de OneDrive ===")
os.makedirs(db.CARPETA_ANTIGUA, exist_ok=True)
con = sqlite3.connect(db.RUTA_DB_ANTIGUA)
con.executescript(db.ESQUEMA)
con.execute("INSERT INTO articulos (nombre, precio, stock, controla_stock, "
            "requiere_preparacion, activo, creado_en) VALUES "
            "('Articulo historico', 4500, 7, 1, 0, 1, '2026-01-01T00:00:00')")
con.execute("INSERT INTO ventas (fecha, creada_en, neto, iva, total, medio_pago, estado) "
            "VALUES ('2026-01-01','2026-01-01T10:00:00',3782,718,4500,'efectivo','completada')")
con.commit()
con.close()
print(f"  creada en: {db.RUTA_DB_ANTIGUA}")
afirmar("la nueva todavia no existe", not os.path.exists(db.RUTA_DB))

print("\n=== arranca el sistema: deberia mudarla sola ===")
mudada = db.iniciar()
afirmar("informa que mudo", mudada is not None, f"-> {mudada}")
afirmar("la base nueva existe", os.path.exists(db.RUTA_DB))

con = db.conectar()
art = con.execute("SELECT nombre, stock FROM articulos").fetchone()
ventas = con.execute("SELECT COUNT(*) AS c, SUM(total) AS t FROM ventas").fetchone()
con.close()
afirmar("conservo el articulo", art is not None and art["nombre"] == "Articulo historico")
afirmar("conservo el stock", art is not None and art["stock"] == 7, f"({art['stock'] if art else '?'})")
afirmar("conservo la venta", ventas["c"] == 1 and ventas["t"] == 4500,
        f"({ventas['c']} ventas, total {ventas['t']})")

print("\n=== el original no se borro, quedo renombrado ===")
restos = [f for f in os.listdir(db.CARPETA_ANTIGUA) if f.startswith("pos.db.mudada-")]
afirmar("original conservado a un lado", len(restos) >= 1, f"-> {len(restos)} archivo(s)")
afirmar("ya no queda un pos.db activo en OneDrive",
        not os.path.exists(db.RUTA_DB_ANTIGUA))

print("\n=== arrancar de nuevo no vuelve a mudar ===")
segunda = db.iniciar()
afirmar("no hace nada la segunda vez", segunda is None)

print("\n=== limpieza ===")
shutil.rmtree(_TMP, ignore_errors=True)
print(f"  carpeta temporal borrada entera: {_TMP}")

print()
print(f"FALLARON {len(fallos)}: " + ", ".join(fallos) if fallos else "Todo correcto.")
