"""
Base de datos del punto de venta.

Decisiones que conviene conocer antes de tocar nada:

- El dinero se guarda como ENTERO en pesos. El peso chileno no tiene
  decimales, y usar float para plata termina en descuadres de a uno.

- Una venta NUNCA se edita ni se borra. Anular genera una venta nueva,
  espejo y en negativo, que apunta a la original. Asi el historico siempre
  cuadra y se puede auditar.

- Cada linea de venta guarda copia del nombre y el precio del articulo en
  ese momento. Si manana subes el precio, las ventas de ayer no cambian.

- La tabla de ventas ya trae los campos que exige una boleta (neto, IVA,
  folio). Todavia no se emite nada, pero cuando se conecte la emision no
  hay que rehacer la base.
"""

import os
import sqlite3
from datetime import datetime

IVA = 0.19

RAIZ = os.path.dirname(os.path.abspath(__file__))

# La base NO vive en la carpeta del proyecto, porque esa carpeta esta dentro
# de OneDrive. OneDrive bloquea archivos mientras los sube, puede crear
# "copias en conflicto" y con Archivos a Petición llega a dejarlos a medias.
# Sobre una base que se esta escribiendo, eso es corrupcion esperando su turno.
# Aqui vive local, y a OneDrive van solo los respaldos, que son de solo lectura.
# POS_DB permite apuntar a otra base. Lo usan las pruebas para trabajar en
# una base temporal y no tocar nunca la real.
_forzada = os.environ.get("POS_DB")
if _forzada:
    RUTA_DB = os.path.abspath(_forzada)
    CARPETA_DATOS = os.path.dirname(RUTA_DB)
else:
    CARPETA_DATOS = os.path.join(
        os.environ.get("LOCALAPPDATA") or RAIZ, "PuntoDeVenta"
    )
    RUTA_DB = os.path.join(CARPETA_DATOS, "pos.db")


def en_pruebas():
    return bool(_forzada)

# Donde estaba antes, para poder mudarla sin que nadie pierda nada
CARPETA_ANTIGUA = os.path.join(RAIZ, "datos")
RUTA_DB_ANTIGUA = os.path.join(CARPETA_ANTIGUA, "pos.db")


ESQUEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS articulos (
    id                   INTEGER PRIMARY KEY,
    codigo               TEXT UNIQUE,
    nombre               TEXT NOT NULL,
    precio               INTEGER NOT NULL,
    stock                INTEGER NOT NULL DEFAULT 0,
    controla_stock       INTEGER NOT NULL DEFAULT 1,
    requiere_preparacion INTEGER NOT NULL DEFAULT 0,
    activo               INTEGER NOT NULL DEFAULT 1,
    creado_en            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ventas (
    id                INTEGER PRIMARY KEY,
    fecha             TEXT NOT NULL,
    creada_en         TEXT NOT NULL,
    numero_pedido     INTEGER,
    neto              INTEGER NOT NULL,
    iva               INTEGER NOT NULL,
    total             INTEGER NOT NULL,
    medio_pago        TEXT NOT NULL
                      CHECK (medio_pago IN ('efectivo','debito','credito')),
    efectivo_recibido INTEGER,
    vuelto            INTEGER,
    estado            TEXT NOT NULL DEFAULT 'completada'
                      CHECK (estado IN ('completada','anulada','anulacion')),
    anula_a           INTEGER REFERENCES ventas(id),
    nota              TEXT,

    -- Etapa 2: boleta electronica. Sin usar todavia.
    dte_folio         INTEGER,
    dte_estado        TEXT,
    dte_emitida_en    TEXT
);

-- Las opciones forman un ARBOL. Un grupo cuelga del articulo (primer
-- nivel) o de una opcion concreta, y solo aparece si esa opcion se eligio:
--
--   Waffle
--   └─ Base                          grupo del articulo
--      ├─ Manjar
--      │  └─ Fruta                   aparece al elegir Manjar
--      │     ├─ Frutilla
--      │     └─ Platano
--      └─ Nutella
--         └─ Fruta                   aparece al elegir Nutella
--            └─ Platano
--
-- El arbol dice QUE APARECE, no que se excluye: por defecto en cada grupo
-- se pueden elegir varias cosas y ninguna es obligatoria. Manjar y Nutella
-- juntos, frutilla y platano juntos. Si un grupo concreto necesita ser
-- excluyente (un tamano, por ejemplo), se configura aparte.
--
-- articulo_id va siempre, aunque el grupo cuelgue de una opcion, para poder
-- cargar el arbol entero de un articulo con una sola consulta.
CREATE TABLE IF NOT EXISTS grupos_opcion (
    id              INTEGER PRIMARY KEY,
    articulo_id     INTEGER NOT NULL REFERENCES articulos(id),
    opcion_padre_id INTEGER REFERENCES opciones(id),   -- NULL = primer nivel
    nombre          TEXT NOT NULL,
    multiple        INTEGER NOT NULL DEFAULT 1,        -- 1 = se combinan
    minimo          INTEGER NOT NULL DEFAULT 0,        -- 0 = opcional
    maximo          INTEGER,                           -- NULL = sin tope
    orden           INTEGER NOT NULL DEFAULT 0
);

-- Una opcion puede llevar su propio stock (controla_stock = 1). Sirve para
-- el caso "Bebestibles > Coca lata": el articulo es solo un contenedor y lo
-- que de verdad se cuenta es cada bebida. Por defecto no se cuenta, porque
-- "manjar" o "grande" no son unidades que existan en un estante.
CREATE TABLE IF NOT EXISTS opciones (
    id             INTEGER PRIMARY KEY,
    grupo_id       INTEGER NOT NULL REFERENCES grupos_opcion(id),
    nombre         TEXT NOT NULL,
    precio_extra   INTEGER NOT NULL DEFAULT 0,
    activa         INTEGER NOT NULL DEFAULT 1,
    orden          INTEGER NOT NULL DEFAULT 0,
    controla_stock INTEGER NOT NULL DEFAULT 0,
    stock          INTEGER NOT NULL DEFAULT 0
);

-- Lo que se eligio en cada linea de venta. Copia historica igual que el
-- resto: si manana cambias el nombre o el precio de una opcion, las ventas
-- de ayer siguen diciendo lo que se vendio y lo que se cobro.
CREATE TABLE IF NOT EXISTS venta_item_opciones (
    id            INTEGER PRIMARY KEY,
    venta_item_id INTEGER NOT NULL REFERENCES venta_items(id),
    grupo         TEXT NOT NULL,
    nombre        TEXT NOT NULL,
    padre         TEXT,                    -- opcion de la que colgaba, si alguna
    precio_extra  INTEGER NOT NULL DEFAULT 0,
    opcion_id     INTEGER REFERENCES opciones(id)  -- para devolver stock al anular
);

CREATE TABLE IF NOT EXISTS venta_items (
    id                   INTEGER PRIMARY KEY,
    venta_id             INTEGER NOT NULL REFERENCES ventas(id),
    articulo_id          INTEGER NOT NULL REFERENCES articulos(id),
    nombre               TEXT NOT NULL,
    precio_unitario      INTEGER NOT NULL,
    cantidad             INTEGER NOT NULL,
    subtotal             INTEGER NOT NULL,
    requiere_preparacion INTEGER NOT NULL DEFAULT 0
);

-- Con opcion_id, el movimiento es del stock de esa opcion (articulo_id
-- queda como el articulo al que pertenece, para poder listar la historia
-- de un articulo entero).
CREATE TABLE IF NOT EXISTS movimientos_stock (
    id          INTEGER PRIMARY KEY,
    articulo_id INTEGER NOT NULL REFERENCES articulos(id),
    opcion_id   INTEGER REFERENCES opciones(id),
    delta       INTEGER NOT NULL,
    motivo      TEXT NOT NULL,
    referencia  TEXT,
    fecha       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contador_pedidos (
    fecha  TEXT PRIMARY KEY,
    ultimo INTEGER NOT NULL
);

-- Un turno es una caja que se abre con un fondo y se cierra contando.
-- Puede haber varios al dia (manana y tarde) y solo uno abierto a la vez.
-- Las ventas y los movimientos se cuelgan del turno, no de la fecha: asi
-- un turno que cruza la medianoche cuadra igual.
CREATE TABLE IF NOT EXISTS turnos (
    id               INTEGER PRIMARY KEY,
    fecha            TEXT NOT NULL,           -- dia en que se abrio
    abierto_en       TEXT NOT NULL,
    cerrado_en       TEXT,
    fondo_inicial    INTEGER NOT NULL DEFAULT 0,
    abierto_auto     INTEGER NOT NULL DEFAULT 0,  -- 1 si lo abrio una venta sin turno
    efectivo_contado INTEGER,
    efectivo_sistema INTEGER,
    diferencia       INTEGER,
    nota             TEXT
);

-- Plata que entra o sale de la caja sin ser una venta: un retiro al banco,
-- pagarle al proveedor con efectivo del cajon, reponer sencillo. Sin esto
-- el conteo del cierre nunca cuadra y el sistema deja de creerse.
CREATE TABLE IF NOT EXISTS movimientos_caja (
    id        INTEGER PRIMARY KEY,
    fecha     TEXT NOT NULL,
    tipo      TEXT NOT NULL CHECK (tipo IN ('ingreso','retiro')),
    monto     INTEGER NOT NULL,
    motivo    TEXT,
    creado_en TEXT NOT NULL
);

-- Avisos por WhatsApp de "tu pedido esta listo". Uno por cliente que dejo su
-- numero (en la caja o escribiendo el mismo). El telefono es dato personal:
-- se enmascara en cuanto el aviso ya no hace falta (ver wsp.py).
--   esperando  el pedido aun se prepara
--   pendiente  ya esta listo; por enviar (o reintentando)
--   enviado    llego a WhatsApp
--   fallo      no se pudo mandar tras varios intentos
--   respondido el cliente pregunto cuando ya estaba listo y se le contesto ahi
--   cancelado  se entrego sin haber avisado, o el aviso quedo viejo
CREATE TABLE IF NOT EXISTS avisos (
    id         INTEGER PRIMARY KEY,
    venta_id   INTEGER NOT NULL REFERENCES ventas(id),
    telefono   TEXT NOT NULL,
    origen     TEXT NOT NULL CHECK (origen IN ('caja','whatsapp')),
    estado     TEXT NOT NULL DEFAULT 'esperando'
               CHECK (estado IN ('esperando','pendiente','enviado','fallo','respondido','cancelado')),
    intentos   INTEGER NOT NULL DEFAULT 0,
    error      TEXT,
    creado_en  TEXT NOT NULL,
    enviado_en TEXT
);

-- Cosas que se configuran desde las pantallas (textos de WhatsApp, etc.)
CREATE TABLE IF NOT EXISTS ajustes (
    clave TEXT PRIMARY KEY,
    valor TEXT
);

"""


# Los indices van aparte y se crean DESPUES de migrar. Si un indice apunta a
# una columna nueva y se creara junto con las tablas, en una base ya
# existente fallaria antes de que la migracion agregue esa columna.
INDICES = """
CREATE INDEX IF NOT EXISTS idx_ventas_fecha ON ventas(fecha);
CREATE INDEX IF NOT EXISTS idx_grupos_padre ON grupos_opcion(opcion_padre_id);
CREATE INDEX IF NOT EXISTS idx_grupos_articulo ON grupos_opcion(articulo_id);
CREATE INDEX IF NOT EXISTS idx_opciones_grupo ON opciones(grupo_id);
CREATE INDEX IF NOT EXISTS idx_itemopc_item ON venta_item_opciones(venta_item_id);
CREATE INDEX IF NOT EXISTS idx_items_venta ON venta_items(venta_id);
CREATE INDEX IF NOT EXISTS idx_mov_articulo ON movimientos_stock(articulo_id);
CREATE INDEX IF NOT EXISTS idx_movcaja_fecha ON movimientos_caja(fecha);
CREATE INDEX IF NOT EXISTS idx_ventas_turno ON ventas(turno_id);
CREATE INDEX IF NOT EXISTS idx_movcaja_turno ON movimientos_caja(turno_id);
CREATE INDEX IF NOT EXISTS idx_turnos_fecha ON turnos(fecha);
CREATE INDEX IF NOT EXISTS idx_avisos_venta ON avisos(venta_id);
CREATE INDEX IF NOT EXISTS idx_avisos_estado ON avisos(estado);
-- Solo un turno abierto a la vez, y lo garantiza la base, no el codigo.
CREATE UNIQUE INDEX IF NOT EXISTS idx_turno_abierto ON turnos(cerrado_en) WHERE cerrado_en IS NULL;
"""


# Columnas que se agregaron despues de la primera version. Se aplican solas
# al arrancar, para que una base ya en uso no haya que rehacerla.
COLUMNAS_NUEVAS = [
    ("ventas", "estado_pedido", "TEXT"),
    ("ventas", "listo_en", "TEXT"),
    ("ventas", "entregado_en", "TEXT"),
    ("grupos_opcion", "opcion_padre_id", "INTEGER REFERENCES opciones(id)"),
    ("venta_item_opciones", "padre", "TEXT"),
    ("ventas", "turno_id", "INTEGER REFERENCES turnos(id)"),
    ("movimientos_caja", "turno_id", "INTEGER REFERENCES turnos(id)"),
    ("opciones", "controla_stock", "INTEGER NOT NULL DEFAULT 0"),
    ("opciones", "stock", "INTEGER NOT NULL DEFAULT 0"),
    ("movimientos_stock", "opcion_id", "INTEGER REFERENCES opciones(id)"),
    ("venta_item_opciones", "opcion_id", "INTEGER REFERENCES opciones(id)"),
]


def _migrar_caja_dia_a_turnos(con):
    """La caja 'una por dia' se convierte en un turno por dia.

    Cada renglon de caja_dia pasa a ser un turno, y las ventas y movimientos
    de esa fecha se le cuelgan. Al final caja_dia desaparece.
    """
    existe = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='caja_dia'"
    ).fetchone()
    if not existe:
        return

    for c in con.execute("SELECT * FROM caja_dia ORDER BY fecha").fetchall():
        cur = con.execute(
            "INSERT INTO turnos (fecha, abierto_en, cerrado_en, fondo_inicial, "
            "efectivo_contado, efectivo_sistema, diferencia, nota) VALUES (?,?,?,?,?,?,?,?)",
            (c["fecha"], c["abierta_en"], c["cerrada_en"], c["fondo_inicial"],
             c["efectivo_contado"], c["efectivo_sistema"], c["diferencia"], c["nota"]),
        )
        tid = cur.lastrowid
        con.execute("UPDATE ventas SET turno_id = ? WHERE fecha = ? AND turno_id IS NULL",
                    (tid, c["fecha"]))
        con.execute("UPDATE movimientos_caja SET turno_id = ? WHERE fecha = ? AND turno_id IS NULL",
                    (tid, c["fecha"]))

    con.execute("DROP TABLE caja_dia")


def migrar(con):
    for tabla, columna, tipo in COLUMNAS_NUEVAS:
        existentes = {f["name"] for f in con.execute(f"PRAGMA table_info({tabla})")}
        if columna not in existentes:
            con.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}")

    _migrar_caja_dia_a_turnos(con)

    # Las ventas con pedido que son anteriores a esta funcion quedan como
    # entregadas: son de dias pasados y no tiene sentido reabrirlas.
    con.execute(
        "UPDATE ventas SET estado_pedido = 'entregado' "
        "WHERE numero_pedido IS NOT NULL AND estado_pedido IS NULL AND fecha < ?",
        (datetime.now().strftime("%Y-%m-%d"),),
    )
    con.execute(
        "UPDATE ventas SET estado_pedido = 'preparando' "
        "WHERE numero_pedido IS NOT NULL AND estado_pedido IS NULL",
    )

    # La tabla vieja de cierres queda sin uso; se quita solo si esta vacia.
    try:
        hay = con.execute("SELECT COUNT(*) AS c FROM cierres_caja").fetchone()["c"]
        if hay == 0:
            con.execute("DROP TABLE cierres_caja")
    except sqlite3.Error:
        pass


def conectar():
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    con = sqlite3.connect(RUTA_DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def mudar_si_hace_falta():
    """Traslada una base que haya quedado en la carpeta vieja (dentro de OneDrive).

    Se copia, no se mueve: el original queda renombrado como respaldo por si
    algo saliera mal en el traslado.
    """
    if os.path.exists(RUTA_DB) or not os.path.exists(RUTA_DB_ANTIGUA):
        return None

    os.makedirs(CARPETA_DATOS, exist_ok=True)

    # Con la API de SQLite, para no arrastrar un -wal a medio aplicar
    origen = sqlite3.connect(RUTA_DB_ANTIGUA)
    destino = sqlite3.connect(RUTA_DB)
    try:
        origen.backup(destino)
    finally:
        destino.close()
        origen.close()

    marca = datetime.now().strftime("%Y%m%d-%H%M%S")
    os.rename(RUTA_DB_ANTIGUA, RUTA_DB_ANTIGUA + f".mudada-{marca}")
    for sufijo in ("-wal", "-shm"):
        resto = RUTA_DB_ANTIGUA + sufijo
        if os.path.exists(resto):
            try:
                os.remove(resto)
            except OSError:
                pass

    return RUTA_DB


def _migraciones_pendientes(con):
    """True si la base ya existia y le falta algo que migrar() va a cambiar."""
    tablas = {f["name"] for f in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "caja_dia" in tablas:
        return True
    for tabla, columna, _ in COLUMNAS_NUEVAS:
        if tabla in tablas and columna not in {
                f["name"] for f in con.execute(f"PRAGMA table_info({tabla})")}:
            return True
    return False


def iniciar():
    mudada = mudar_si_hace_falta()
    con = conectar()
    try:
        # Antes de cambiar la estructura de una base en uso, una copia tal
        # como estaba: si la migracion sale mal, se vuelve a esta.
        if _migraciones_pendientes(con):
            copia = RUTA_DB + datetime.now().strftime(".pre-migracion-%Y%m%d-%H%M%S")
            # A un .tmp y se renombra solo si termino: nunca una copia a medias
            # con nombre de copia buena.
            destino = sqlite3.connect(copia + ".tmp")
            try:
                con.backup(destino)
                destino.close()
                os.replace(copia + ".tmp", copia)
            except BaseException:
                destino.close()
                if os.path.exists(copia + ".tmp"):
                    os.remove(copia + ".tmp")
                raise
            print(f"[base] copia antes de migrar: {copia}")
        con.executescript(ESQUEMA)
        migrar(con)
        con.executescript(INDICES)
        con.commit()
    finally:
        con.close()
    return mudada


# ----------------------------------------------------------------- utilidades

def ahora():
    return datetime.now().isoformat(timespec="seconds")


def ajuste(con, clave, defecto=None):
    f = con.execute("SELECT valor FROM ajustes WHERE clave = ?", (clave,)).fetchone()
    return f["valor"] if f else defecto


def guardar_ajuste(con, clave, valor):
    con.execute(
        "INSERT INTO ajustes (clave, valor) VALUES (?, ?) "
        "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
        (clave, valor),
    )


def hoy():
    return datetime.now().strftime("%Y-%m-%d")


def desglosar_iva(total_con_iva: int):
    """Separa un precio con IVA incluido en neto + IVA.

    En Chile el precio de vitrina lleva IVA dentro, y la boleta debe
    mostrarlo desglosado. El neto se redondea y el IVA se calcula por
    diferencia, para que neto + iva == total exacto y nunca falte un peso.
    """
    neto = round(total_con_iva / (1 + IVA))
    return neto, total_con_iva - neto


def siguiente_numero_pedido(con, fecha: str) -> int:
    """Numero de pedido correlativo que se reinicia cada dia.

    Si fuera un autoincremental global, al mes estarias gritando
    'pedido cuatro mil setecientos dieciocho' en el mostrador.
    """
    fila = con.execute(
        "SELECT ultimo FROM contador_pedidos WHERE fecha = ?", (fecha,)
    ).fetchone()
    siguiente = (fila["ultimo"] + 1) if fila else 1
    con.execute(
        "INSERT INTO contador_pedidos (fecha, ultimo) VALUES (?, ?) "
        "ON CONFLICT(fecha) DO UPDATE SET ultimo = excluded.ultimo",
        (fecha, siguiente),
    )
    return siguiente


def registrar_movimiento(con, articulo_id, delta, motivo, referencia=None):
    con.execute(
        "INSERT INTO movimientos_stock (articulo_id, delta, motivo, referencia, fecha) "
        "VALUES (?, ?, ?, ?, ?)",
        (articulo_id, delta, motivo, referencia, ahora()),
    )
    con.execute(
        "UPDATE articulos SET stock = stock + ? WHERE id = ? AND controla_stock = 1",
        (delta, articulo_id),
    )


def registrar_movimiento_opcion(con, opcion_id, delta, motivo, referencia=None):
    """Igual que registrar_movimiento, pero sobre el stock de una opcion."""
    art = con.execute(
        "SELECT g.articulo_id FROM opciones o JOIN grupos_opcion g ON o.grupo_id = g.id "
        "WHERE o.id = ?", (opcion_id,)
    ).fetchone()
    if not art:
        return
    con.execute(
        "INSERT INTO movimientos_stock (articulo_id, opcion_id, delta, motivo, referencia, fecha) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (art["articulo_id"], opcion_id, delta, motivo, referencia, ahora()),
    )
    con.execute(
        "UPDATE opciones SET stock = stock + ? WHERE id = ? AND controla_stock = 1",
        (delta, opcion_id),
    )


if __name__ == "__main__":
    iniciar()
    print(f"Base lista en: {RUTA_DB}")
