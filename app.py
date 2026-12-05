"""
Punto de venta - servidor local.

Arranca con iniciar.cmd y se usa desde el navegador en http://localhost:8000
"""

import atexit
import os
import sqlite3
import threading
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

import db
import respaldo
import wsp

RAIZ = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(RAIZ, "web")

# Cada cuanto se respalda solo, mientras el sistema esta abierto
MINUTOS_RESPALDO = 30

app = FastAPI(title="Punto de venta")

_ultimo_respaldo = {"informe": None}
_parar = threading.Event()
_servidor = {"uvicorn": None}   # lo llena __main__; lo usa /api/apagar


def _ciclo_respaldo():
    """Respalda cada rato en segundo plano, sin estorbar a la caja."""
    while not _parar.is_set():
        # Espera primero: al arrancar ya se hizo uno.
        if _parar.wait(MINUTOS_RESPALDO * 60):
            return
        try:
            _ultimo_respaldo["informe"] = respaldo.hacer_respaldo(verboso=True)
        except Exception as e:
            print(f"[respaldo] fallo: {e}")


@app.on_event("startup")
def arrancar():
    mudada = db.iniciar()
    if mudada:
        print(f"[base] Mudada fuera de OneDrive a: {mudada}")
    print(f"[base] {db.RUTA_DB}")

    # Los telefonos viejos se enmascaran aunque WhatsApp este apagado: si no,
    # con POS_WSP=0 quedarian enteros para siempre (el hilo de avisos no corre).
    try:
        wsp.limpiar_viejos()
    except Exception as e:
        print(f"[whatsapp] no se pudieron enmascarar los avisos viejos: {e}")

    # Uno al abrir: si el dia anterior termino mal, esto lo captura.
    try:
        _ultimo_respaldo["informe"] = respaldo.hacer_respaldo(verboso=True)
    except Exception as e:
        print(f"[respaldo] fallo al arrancar: {e}")

    threading.Thread(target=_ciclo_respaldo, daemon=True).start()
    print(f"[respaldo] automatico cada {MINUTOS_RESPALDO} min")

    wsp.iniciar()


def _respaldo_final():
    """Un ultimo respaldo al cerrar: es cuando mas duele perder el dia.

    Es el mejor esfuerzo, no una garantia: si cierran la ventana a la fuerza
    o se corta la luz, esto no alcanza a correr. Lo que de verdad protege es
    el respaldo periodico de arriba.
    """
    if _parar.is_set():
        return
    _parar.set()
    try:
        respaldo.hacer_respaldo(verboso=True)
    except Exception:
        pass


@app.on_event("shutdown")
def _al_apagar():
    wsp.detener()
    _respaldo_final()


atexit.register(_respaldo_final)


# ===================================================================== modelos

class ArticuloEntrada(BaseModel):
    codigo: Optional[str] = None
    nombre: str = Field(min_length=1)
    precio: int = Field(ge=0)
    # Al editar, None = no tocar el stock: el formulario pudo cargarse antes
    # de unas ventas y su numero viejo las desharia.
    stock: Optional[int] = None
    controla_stock: bool = True
    requiere_preparacion: bool = False


class GrupoEntrada(BaseModel):
    nombre: str = Field(min_length=1)
    multiple: bool = True            # por defecto se combinan
    minimo: int = Field(default=0, ge=0)   # y ninguna es obligatoria
    maximo: Optional[int] = None
    orden: int = 0
    opcion_padre_id: Optional[int] = None  # cuelga de esta opcion, o del articulo


class OpcionEntrada(BaseModel):
    nombre: str = Field(min_length=1)
    precio_extra: int = 0
    activa: bool = True
    orden: int = 0
    controla_stock: bool = False   # una bebida si; "manjar" o "grande" no
    stock: int = 0


class LineaVenta(BaseModel):
    articulo_id: int
    cantidad: int = Field(gt=0)
    opciones: List[int] = []      # ids de opciones elegidas


class VentaEntrada(BaseModel):
    items: List[LineaVenta]
    medio_pago: str
    efectivo_recibido: Optional[int] = None
    nota: Optional[str] = None


# ================================================================== articulos

def _grupos_de(con, articulo_id):
    """El arbol de opciones de un articulo.

    Devuelve los grupos de primer nivel; cada opcion trae en 'subgrupos' los
    grupos que cuelgan de ella. Se carga todo con dos consultas y se arma en
    memoria, en vez de una consulta por nivel.
    """
    grupos = [dict(g) for g in con.execute(
        "SELECT * FROM grupos_opcion WHERE articulo_id = ? ORDER BY orden, id",
        (articulo_id,),
    )]
    opciones = [dict(o) for o in con.execute(
        "SELECT o.* FROM opciones o JOIN grupos_opcion g ON o.grupo_id = g.id "
        "WHERE g.articulo_id = ? AND o.activa = 1 ORDER BY o.orden, o.id",
        (articulo_id,),
    )]

    por_grupo = {}
    for o in opciones:
        por_grupo.setdefault(o["grupo_id"], []).append(o)

    hijos_de = {}
    for g in grupos:
        if g["opcion_padre_id"] is not None:
            hijos_de.setdefault(g["opcion_padre_id"], []).append(g)

    def armar(g):
        g = dict(g)
        g["opciones"] = []
        for o in por_grupo.get(g["id"], []):
            o = dict(o)
            o["subgrupos"] = [armar(h) for h in hijos_de.get(o["id"], [])]
            g["opciones"].append(o)
        return g

    return [armar(g) for g in grupos if g["opcion_padre_id"] is None]


def _borrar_grupo_en_cascada(con, grupo_id):
    """Un grupo se lleva sus opciones, y cada opcion los grupos que cuelgan de ella."""
    for o in con.execute("SELECT id FROM opciones WHERE grupo_id = ?", (grupo_id,)).fetchall():
        _borrar_opcion_en_cascada(con, o["id"])
    con.execute("DELETE FROM grupos_opcion WHERE id = ?", (grupo_id,))


def _borrar_opcion_en_cascada(con, opcion_id):
    for g in con.execute(
        "SELECT id FROM grupos_opcion WHERE opcion_padre_id = ?", (opcion_id,)
    ).fetchall():
        _borrar_grupo_en_cascada(con, g["id"])
    # Las ventas y los movimientos viejos apuntaban a esta opcion solo para
    # el stock; se sueltan (la copia del nombre y el precio sigue ahi).
    con.execute("UPDATE venta_item_opciones SET opcion_id = NULL WHERE opcion_id = ?", (opcion_id,))
    con.execute("UPDATE movimientos_stock SET opcion_id = NULL WHERE opcion_id = ?", (opcion_id,))
    con.execute("DELETE FROM opciones WHERE id = ?", (opcion_id,))


@app.get("/api/articulos")
def listar_articulos(incluir_inactivos: bool = False):
    con = db.conectar()
    try:
        sql = "SELECT * FROM articulos"
        if not incluir_inactivos:
            sql += " WHERE activo = 1"
        sql += " ORDER BY nombre"
        salida = []
        for f in con.execute(sql):
            d = dict(f)
            d["grupos"] = _grupos_de(con, f["id"])
            salida.append(d)
        return salida
    finally:
        con.close()


# --------------------------------------------------- grupos y opciones

@app.get("/api/articulos/{articulo_id}/grupos")
def listar_grupos(articulo_id: int):
    con = db.conectar()
    try:
        return _grupos_de(con, articulo_id)
    finally:
        con.close()


@app.post("/api/articulos/{articulo_id}/grupos")
def crear_grupo(articulo_id: int, g: GrupoEntrada):
    con = db.conectar()
    try:
        if not con.execute("SELECT 1 FROM articulos WHERE id=?", (articulo_id,)).fetchone():
            raise HTTPException(404, "No existe ese articulo")

        # Si cuelga de una opcion, esa opcion tiene que ser de este mismo
        # articulo. Si no, se podria colgar el arbol del waffle en el crepe.
        if g.opcion_padre_id is not None:
            ok = con.execute(
                "SELECT 1 FROM opciones o JOIN grupos_opcion gr ON o.grupo_id = gr.id "
                "WHERE o.id = ? AND gr.articulo_id = ?",
                (g.opcion_padre_id, articulo_id),
            ).fetchone()
            if not ok:
                raise HTTPException(400, "Esa opcion no pertenece a este articulo")

        cur = con.execute(
            "INSERT INTO grupos_opcion (articulo_id, opcion_padre_id, nombre, multiple, "
            "minimo, maximo, orden) VALUES (?,?,?,?,?,?,?)",
            (articulo_id, g.opcion_padre_id, g.nombre.strip(), int(g.multiple),
             g.minimo, g.maximo, g.orden),
        )
        con.commit()
        return {"id": cur.lastrowid}
    finally:
        con.close()


@app.put("/api/grupos/{grupo_id}")
def editar_grupo(grupo_id: int, g: GrupoEntrada):
    con = db.conectar()
    try:
        con.execute(
            "UPDATE grupos_opcion SET nombre=?, multiple=?, minimo=?, maximo=?, orden=? "
            "WHERE id=?",
            (g.nombre.strip(), int(g.multiple), g.minimo, g.maximo, g.orden, grupo_id),
        )
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.delete("/api/grupos/{grupo_id}")
def borrar_grupo(grupo_id: int):
    """Se borra de verdad, con todo lo que cuelga. Las ventas guardan su copia."""
    con = db.conectar()
    try:
        _borrar_grupo_en_cascada(con, grupo_id)
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/grupos/{grupo_id}/opciones")
def crear_opcion(grupo_id: int, o: OpcionEntrada):
    con = db.conectar()
    try:
        if not con.execute("SELECT 1 FROM grupos_opcion WHERE id=?", (grupo_id,)).fetchone():
            raise HTTPException(404, "No existe ese grupo")
        cur = con.execute(
            "INSERT INTO opciones (grupo_id, nombre, precio_extra, activa, orden, "
            "controla_stock, stock) VALUES (?,?,?,?,?,?,?)",
            (grupo_id, o.nombre.strip(), o.precio_extra, int(o.activa), o.orden,
             int(o.controla_stock), 0),
        )
        # Nace en 0 y el stock inicial entra como movimiento: asi la suma de
        # movimientos siempre cuadra con el stock.
        if o.controla_stock and o.stock:
            db.registrar_movimiento_opcion(con, cur.lastrowid, o.stock, "inicial", "alta")
        con.commit()
        return {"id": cur.lastrowid}
    finally:
        con.close()


@app.put("/api/opciones/{opcion_id}")
def editar_opcion(opcion_id: int, o: OpcionEntrada):
    con = db.conectar()
    try:
        actual = con.execute("SELECT * FROM opciones WHERE id = ?", (opcion_id,)).fetchone()
        if not actual:
            raise HTTPException(404, "No existe esa opcion")
        con.execute(
            "UPDATE opciones SET nombre=?, precio_extra=?, activa=?, orden=?, controla_stock=? "
            "WHERE id=?",
            (o.nombre.strip(), o.precio_extra, int(o.activa), o.orden,
             int(o.controla_stock), opcion_id),
        )
        # Igual que en los articulos: el stock no se pisa, se ajusta con un
        # movimiento para que quede rastro.
        diferencia = o.stock - actual["stock"]
        if o.controla_stock and diferencia:
            db.registrar_movimiento_opcion(con, opcion_id, diferencia, "ajuste", "edicion")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/opciones/{opcion_id}/ingreso")
def ingresar_stock_opcion(opcion_id: int, cantidad: int):
    if cantidad == 0:
        raise HTTPException(400, "La cantidad no puede ser cero")
    con = db.conectar()
    try:
        o = con.execute("SELECT controla_stock FROM opciones WHERE id=?", (opcion_id,)).fetchone()
        if not o:
            raise HTTPException(404, "No existe esa opcion")
        if not o["controla_stock"]:
            raise HTTPException(400, "Esa opcion no controla stock")
        db.registrar_movimiento_opcion(con, opcion_id, cantidad, "ingreso")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.delete("/api/opciones/{opcion_id}")
def borrar_opcion(opcion_id: int):
    """Se lleva tambien los grupos que colgaban de ella."""
    con = db.conectar()
    try:
        _borrar_opcion_en_cascada(con, opcion_id)
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/articulos")
def crear_articulo(a: ArticuloEntrada):
    con = db.conectar()
    try:
        cur = con.execute(
            "INSERT INTO articulos (codigo, nombre, precio, stock, controla_stock, "
            "requiere_preparacion, activo, creado_en) VALUES (?,?,?,?,?,?,1,?)",
            (a.codigo or None, a.nombre.strip(), a.precio, 0,
             int(a.controla_stock), int(a.requiere_preparacion), db.ahora()),
        )
        # Nace en 0 y el stock inicial entra como movimiento: asi la suma de
        # movimientos siempre cuadra con el stock.
        if a.stock and a.controla_stock:
            db.registrar_movimiento(con, cur.lastrowid, a.stock, "inicial", "alta")
        con.commit()
        return {"id": cur.lastrowid}
    except sqlite3.IntegrityError:
        raise HTTPException(400, "Ya existe un articulo con ese codigo")
    finally:
        con.close()


@app.put("/api/articulos/{articulo_id}")
def editar_articulo(articulo_id: int, a: ArticuloEntrada):
    con = db.conectar()
    try:
        actual = con.execute(
            "SELECT * FROM articulos WHERE id = ?", (articulo_id,)
        ).fetchone()
        if not actual:
            raise HTTPException(404, "No existe ese articulo")

        # El stock no se pisa a mano: se ajusta con un movimiento, para que
        # quede rastro de por que cambio.
        diferencia = 0 if a.stock is None else a.stock - actual["stock"]

        con.execute(
            "UPDATE articulos SET codigo=?, nombre=?, precio=?, controla_stock=?, "
            "requiere_preparacion=? WHERE id=?",
            (a.codigo or None, a.nombre.strip(), a.precio,
             int(a.controla_stock), int(a.requiere_preparacion), articulo_id),
        )
        if diferencia:
            db.registrar_movimiento(con, articulo_id, diferencia, "ajuste", "edicion")
        con.commit()
        return {"ok": True}
    except sqlite3.IntegrityError:
        raise HTTPException(400, "Ya existe un articulo con ese codigo")
    finally:
        con.close()


@app.delete("/api/articulos/{articulo_id}")
def desactivar_articulo(articulo_id: int):
    """No se borra: se desactiva. Las ventas viejas deben seguir apuntando a el."""
    con = db.conectar()
    try:
        con.execute("UPDATE articulos SET activo = 0 WHERE id = ?", (articulo_id,))
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@app.post("/api/articulos/{articulo_id}/ingreso")
def ingresar_stock(articulo_id: int, cantidad: int):
    if cantidad == 0:
        raise HTTPException(400, "La cantidad no puede ser cero")
    con = db.conectar()
    try:
        if not con.execute("SELECT 1 FROM articulos WHERE id=?", (articulo_id,)).fetchone():
            raise HTTPException(404, "No existe ese articulo")
        db.registrar_movimiento(con, articulo_id, cantidad, "ingreso")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


# ===================================================================== ventas

def _validar_opciones(con, art, ids_elegidos):
    """Comprueba que lo elegido cumple las reglas del arbol del articulo.

    Se recorre el arbol bajando SOLO por las opciones elegidas: los grupos
    que cuelgan de una opcion no elegida no aplican, y si alguien marco algo
    ahi dentro, es un error (no se puede elegir la fruta del manjar sin
    elegir el manjar).

    Devuelve las opciones en orden de arbol, con su grupo, su padre y su
    precio, listas para guardar.
    """
    arbol = _grupos_de(con, art["id"])
    elegidos = set(ids_elegidos)

    if not arbol:
        if elegidos:
            raise HTTPException(400, f"{art['nombre']} no tiene opciones")
        return []

    conocidas = {}

    def indexar(grupos):
        for g in grupos:
            for o in g["opciones"]:
                conocidas[o["id"]] = o
                indexar(o["subgrupos"])

    indexar(arbol)
    desconocidas = sorted(elegidos - conocidas.keys())
    if desconocidas:
        raise HTTPException(400, f"Opciones no validas para {art['nombre']}: {desconocidas}")

    resultado = []
    alcanzadas = set()

    def recorrer(grupos, padre):
        for g in grupos:
            del_grupo = [o for o in g["opciones"] if o["id"] in elegidos]
            n = len(del_grupo)

            if not g["multiple"] and n > 1:
                raise HTTPException(400, f"En '{g['nombre']}' solo se puede elegir una opcion")
            if n < g["minimo"]:
                raise HTTPException(
                    400,
                    f"Falta elegir en '{g['nombre']}'" if g["minimo"] == 1
                    else f"En '{g['nombre']}' hay que elegir al menos {g['minimo']}")
            if g["maximo"] is not None and n > g["maximo"]:
                raise HTTPException(400, f"En '{g['nombre']}' como maximo {g['maximo']}")

            for o in del_grupo:
                alcanzadas.add(o["id"])
                resultado.append({
                    "grupo": g["nombre"],
                    "nombre": o["nombre"],
                    "padre": padre,
                    "precio_extra": o["precio_extra"],
                    "opcion_id": o["id"],
                    "controla_stock": o["controla_stock"],
                })
                recorrer(o["subgrupos"], o["nombre"])

    recorrer(arbol, None)

    huerfanas = elegidos - alcanzadas
    if huerfanas:
        nombres = ", ".join(conocidas[i]["nombre"] for i in sorted(huerfanas))
        raise HTTPException(
            400, f"Elegiste {nombres} sin haber elegido la opcion de la que depende")

    return resultado


@app.post("/api/ventas")
def crear_venta(v: VentaEntrada):
    if not v.items:
        raise HTTPException(400, "La venta no tiene articulos")
    if v.medio_pago not in ("efectivo", "debito", "credito"):
        raise HTTPException(400, "Medio de pago no valido")

    con = db.conectar()
    try:
        con.execute("BEGIN IMMEDIATE")

        lineas = []
        total = 0
        hay_preparacion = False

        for linea in v.items:
            art = con.execute(
                "SELECT * FROM articulos WHERE id = ?", (linea.articulo_id,)
            ).fetchone()
            if not art:
                raise HTTPException(400, f"Articulo {linea.articulo_id} no existe")
            if not art["activo"]:
                raise HTTPException(400, f"{art['nombre']} esta desactivado; recarga la caja")

            # Las opciones se validan y se cobran SIEMPRE contra la base.
            # El precio que mande la pantalla no se usa para nada: si no,
            # bastaria con retocar el navegador para cobrarse lo que quiera.
            elegidas = _validar_opciones(con, art, linea.opciones)
            extra = sum(o["precio_extra"] for o in elegidas)

            precio_unitario = art["precio"] + extra
            subtotal = precio_unitario * linea.cantidad
            total += subtotal
            if art["requiere_preparacion"]:
                hay_preparacion = True

            lineas.append({
                "articulo_id": art["id"],
                "nombre": art["nombre"],
                "precio_unitario": precio_unitario,
                "cantidad": linea.cantidad,
                "subtotal": subtotal,
                "requiere_preparacion": art["requiere_preparacion"],
                "controla_stock": art["controla_stock"],
                "opciones": elegidas,
            })

        if v.medio_pago == "efectivo" and v.efectivo_recibido is not None:
            if v.efectivo_recibido < total:
                raise HTTPException(400, "El efectivo recibido es menor que el total")
            vuelto = v.efectivo_recibido - total
        else:
            vuelto = None

        neto, iva = db.desglosar_iva(total)
        fecha = db.hoy()

        # El numero de pedido solo tiene sentido si hay algo que esperar.
        numero = db.siguiente_numero_pedido(con, fecha) if hay_preparacion else None
        turno_id = _turno_para_venta(con)

        cur = con.execute(
            "INSERT INTO ventas (fecha, creada_en, numero_pedido, neto, iva, total, "
            "medio_pago, efectivo_recibido, vuelto, estado, nota, estado_pedido, turno_id) "
            "VALUES (?,?,?,?,?,?,?,?,?, 'completada', ?, ?, ?)",
            (fecha, db.ahora(), numero, neto, iva, total, v.medio_pago,
             v.efectivo_recibido, vuelto, v.nota,
             "preparando" if numero else None, turno_id),
        )
        venta_id = cur.lastrowid

        for l in lineas:
            cur_item = con.execute(
                "INSERT INTO venta_items (venta_id, articulo_id, nombre, precio_unitario, "
                "cantidad, subtotal, requiere_preparacion) VALUES (?,?,?,?,?,?,?)",
                (venta_id, l["articulo_id"], l["nombre"], l["precio_unitario"],
                 l["cantidad"], l["subtotal"], l["requiere_preparacion"]),
            )
            for o in l.get("opciones", []):
                con.execute(
                    "INSERT INTO venta_item_opciones "
                    "(venta_item_id, grupo, nombre, padre, precio_extra, opcion_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (cur_item.lastrowid, o["grupo"], o["nombre"], o["padre"],
                     o["precio_extra"], o["opcion_id"]),
                )
                # Una opcion con stock propio (una bebida) se descuenta como
                # si fuera un articulo: tantas como unidades lleve la linea.
                if o["controla_stock"]:
                    db.registrar_movimiento_opcion(con, o["opcion_id"], -l["cantidad"],
                                                   "venta", f"venta:{venta_id}")
            # Solo si de verdad cuenta stock: asi el movimiento 'venta' dice
            # que se desconto, y la anulacion sabe que devolver.
            if l["controla_stock"]:
                db.registrar_movimiento(con, l["articulo_id"], -l["cantidad"],
                                        "venta", f"venta:{venta_id}")

        con.commit()
        return {
            "id": venta_id,
            "numero_pedido": numero,
            "total": total,
            "neto": neto,
            "iva": iva,
            "vuelto": vuelto,
        }
    except HTTPException:
        con.rollback()
        raise
    except Exception as e:
        con.rollback()
        raise HTTPException(500, str(e))
    finally:
        con.close()


@app.post("/api/ventas/{venta_id}/anular")
def anular_venta(venta_id: int, motivo: Optional[str] = None):
    """Genera una venta espejo en negativo. La original no se toca salvo su estado."""
    con = db.conectar()
    try:
        con.execute("BEGIN IMMEDIATE")
        original = con.execute("SELECT * FROM ventas WHERE id = ?", (venta_id,)).fetchone()
        if not original:
            raise HTTPException(404, "No existe esa venta")
        if original["estado"] != "completada":
            raise HTTPException(400, f"Esa venta esta {original['estado']}, no se puede anular")

        items = con.execute(
            "SELECT * FROM venta_items WHERE venta_id = ?", (venta_id,)
        ).fetchall()

        # La anulacion cae en el turno ABIERTO ahora, no en el de la venta
        # original: si se anula manana una venta de hoy, es la caja de manana
        # la que devuelve la plata.
        cur = con.execute(
            "INSERT INTO ventas (fecha, creada_en, numero_pedido, neto, iva, total, "
            "medio_pago, estado, anula_a, nota, turno_id) "
            "VALUES (?,?,NULL,?,?,?,?, 'anulacion', ?, ?, ?)",
            (db.hoy(), db.ahora(), -original["neto"], -original["iva"],
             -original["total"], original["medio_pago"], venta_id, motivo,
             _turno_para_venta(con)),
        )
        anulacion_id = cur.lastrowid

        # Se devuelve solo lo que la venta desconto de verdad (su movimiento
        # 'venta'): una opcion o un articulo que empezo a contar stock despues
        # no debe ganar unidades que nunca salieron.
        ref = f"venta:{venta_id}"

        def desconto(articulo_id, opcion_id):
            return con.execute(
                "SELECT 1 FROM movimientos_stock WHERE motivo = 'venta' AND referencia = ? "
                "AND articulo_id = ? AND opcion_id IS ?", (ref, articulo_id, opcion_id),
            ).fetchone() is not None

        for it in items:
            cur_item = con.execute(
                "INSERT INTO venta_items (venta_id, articulo_id, nombre, precio_unitario, "
                "cantidad, subtotal, requiere_preparacion) VALUES (?,?,?,?,?,?,?)",
                (anulacion_id, it["articulo_id"], it["nombre"], it["precio_unitario"],
                 -it["cantidad"], -it["subtotal"], it["requiere_preparacion"]),
            )
            # El espejo tambien copia lo elegido, para que la anulacion diga
            # exactamente que se deshizo y no solo cuanto.
            for o in con.execute(
                "SELECT grupo, nombre, padre, precio_extra, opcion_id FROM venta_item_opciones "
                "WHERE venta_item_id = ? ORDER BY id", (it["id"],)
            ):
                con.execute(
                    "INSERT INTO venta_item_opciones "
                    "(venta_item_id, grupo, nombre, padre, precio_extra, opcion_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (cur_item.lastrowid, o["grupo"], o["nombre"], o["padre"],
                     o["precio_extra"], o["opcion_id"]),
                )
                # La bebida vuelve al estante (si la opcion aun existe y
                # sigue contando stock; si no, el UPDATE no hace nada).
                if o["opcion_id"] is not None and desconto(it["articulo_id"], o["opcion_id"]):
                    db.registrar_movimiento_opcion(con, o["opcion_id"], it["cantidad"],
                                                   "anulacion", ref)
            if desconto(it["articulo_id"], None):
                db.registrar_movimiento(con, it["articulo_id"], it["cantidad"], "anulacion", ref)

        con.execute("UPDATE ventas SET estado = 'anulada' WHERE id = ?", (venta_id,))
        con.commit()
        # Sin pedido no hay a quien avisar: fuera el numero. La anulacion ya
        # quedo hecha; si esto falla no se responde error (limpiar_viejos lo cubre).
        try:
            wsp.al_entregar(venta_id)
        except Exception as e:
            print(f"[whatsapp] no se pudieron cancelar los avisos de la venta {venta_id}: {e}")
        return {"ok": True, "anulacion_id": anulacion_id}
    except HTTPException:
        con.rollback()
        raise
    finally:
        con.close()


@app.get("/api/ventas/dia")
def ventas_del_dia(fecha: Optional[str] = None):
    fecha = fecha or db.hoy()
    con = db.conectar()
    try:
        ventas = [dict(f) for f in con.execute(
            "SELECT * FROM ventas WHERE fecha = ? ORDER BY id DESC", (fecha,)
        )]
        for v in ventas:
            v["items"] = []
            for i in con.execute("SELECT * FROM venta_items WHERE venta_id = ?", (v["id"],)):
                d = dict(i)
                d["opciones"] = [dict(o) for o in con.execute(
                    "SELECT grupo, nombre, padre, precio_extra FROM venta_item_opciones "
                    "WHERE venta_item_id = ? ORDER BY id", (i["id"],)
                )]
                v["items"].append(d)

        # Se suman TODAS las filas, sin excluir ninguna. La venta anulada
        # sigue sumando en positivo y su espejo resta lo mismo, asi que el
        # par se cancela solo. Si se filtraran las anuladas, quedaria el
        # negativo suelto y el total saldria al reves.
        totales = {}
        for medio in ("efectivo", "debito", "credito"):
            fila = con.execute(
                "SELECT COALESCE(SUM(total),0) AS t FROM ventas "
                "WHERE fecha = ? AND medio_pago = ?",
                (fecha, medio),
            ).fetchone()
            totales[medio] = fila["t"]

        cantidad = con.execute(
            "SELECT COUNT(*) AS c FROM ventas WHERE fecha = ? AND estado = 'completada'",
            (fecha,),
        ).fetchone()["c"]

        return {
            "fecha": fecha,
            "ventas": ventas,
            "totales": totales,
            "total_dia": sum(totales.values()),
            "cantidad": cantidad,
        }
    finally:
        con.close()


# ==================================================================== pedidos

@app.get("/api/pedidos")
def pedidos_activos():
    """Los pedidos del dia que todavia no se entregan.

    Solo se listan los articulos que se preparan. Si alguien llevo ademas
    una bebida de la nevera, esa no tiene que aparecer en la pantalla de
    cocina: ya se la llevo.
    """
    con = db.conectar()
    try:
        filas = con.execute(
            "SELECT id, numero_pedido, creada_en, listo_en, estado_pedido "
            "FROM ventas WHERE fecha = ? AND numero_pedido IS NOT NULL "
            "AND estado_pedido IN ('preparando','listo') AND estado != 'anulada' "
            "ORDER BY numero_pedido",
            (db.hoy(),),
        ).fetchall()

        pedidos = []
        for f in filas:
            items = []
            for i in con.execute(
                "SELECT id, nombre, cantidad FROM venta_items "
                "WHERE venta_id = ? AND requiere_preparacion = 1",
                (f["id"],),
            ):
                # Sin las opciones, quien prepara no sabe si el waffle es de
                # manjar o de nutella. Es el dato mas util de la pantalla.
                # Van en orden de arbol, con su padre, para mostrar
                # "Manjar › Frutilla" y no una lista plana ambigua.
                opciones = [dict(o) for o in con.execute(
                    "SELECT nombre, padre FROM venta_item_opciones WHERE venta_item_id = ? "
                    "ORDER BY id", (i["id"],)
                )]
                items.append({"nombre": i["nombre"], "cantidad": i["cantidad"],
                              "opciones": opciones})
            pedidos.append({
                "id": f["id"],
                "numero": f["numero_pedido"],
                "estado": f["estado_pedido"],
                "creada_en": f["creada_en"],
                "listo_en": f["listo_en"],
                "items": items,
            })
        return {"pedidos": pedidos, "ahora": db.ahora()}
    finally:
        con.close()


def _cambiar_estado(venta_id: int, nuevo: str, campo_fecha: Optional[str]):
    con = db.conectar()
    try:
        v = con.execute(
            "SELECT numero_pedido, estado_pedido, estado FROM ventas WHERE id = ?", (venta_id,)
        ).fetchone()
        if not v:
            raise HTTPException(404, "No existe ese pedido")
        if v["numero_pedido"] is None:
            raise HTTPException(400, "Esa venta no genero pedido")
        if v["estado"] == "anulada":
            raise HTTPException(400, "Esa venta esta anulada")

        if campo_fecha:
            con.execute(
                f"UPDATE ventas SET estado_pedido = ?, {campo_fecha} = ? WHERE id = ?",
                (nuevo, db.ahora(), venta_id),
            )
        else:
            con.execute(
                "UPDATE ventas SET estado_pedido = ? WHERE id = ?", (nuevo, venta_id)
            )
        con.commit()
        return {"ok": True, "numero": v["numero_pedido"], "estado": nuevo}
    finally:
        con.close()


@app.post("/api/pedidos/{venta_id}/listo")
def pedido_listo(venta_id: int):
    r = _cambiar_estado(venta_id, "listo", "listo_en")
    r["avisos"] = wsp.marcar_listo(venta_id)     # el hilo de avisos los manda
    return r


@app.post("/api/pedidos/{venta_id}/entregado")
def pedido_entregado(venta_id: int):
    r = _cambiar_estado(venta_id, "entregado", "entregado_en")
    wsp.al_entregar(venta_id)
    return r


@app.post("/api/pedidos/{venta_id}/volver")
def pedido_volver(venta_id: int):
    """Deshacer un clic equivocado: vuelve a preparacion."""
    r = _cambiar_estado(venta_id, "preparando", None)
    wsp.volver_a_preparacion(venta_id)
    return r


class AvisoEntrada(BaseModel):
    telefono: str = Field(min_length=1)


@app.post("/api/ventas/{venta_id}/aviso")
def registrar_aviso(venta_id: int, a: AvisoEntrada):
    """La cajera anoto el celular del cliente: avisarle cuando este listo."""
    try:
        return wsp.registrar(venta_id, a.telefono, origen="caja")
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


# ===================================================================== turnos

class FondoTurno(BaseModel):          # al abrir y al corregir el fondo
    fondo_inicial: int = Field(ge=0)


class MovimientoCaja(BaseModel):
    tipo: str
    monto: int = Field(gt=0)
    motivo: Optional[str] = None


class CierreTurno(BaseModel):
    efectivo_contado: int = Field(ge=0)
    nota: Optional[str] = None


def _turno_abierto(con):
    return con.execute("SELECT * FROM turnos WHERE cerrado_en IS NULL").fetchone()


def _abrir_turno(con, fondo, auto=False):
    cur = con.execute(
        "INSERT INTO turnos (fecha, abierto_en, fondo_inicial, abierto_auto) VALUES (?,?,?,?)",
        (db.hoy(), db.ahora(), fondo, int(auto)),
    )
    return cur.lastrowid


def _turno_para_venta(con):
    """El turno al que va una venta. Si no hay ninguno abierto, se abre uno
    solo, con fondo cero y marcado como automatico: una venta nunca se
    rechaza por un olvido, pero el informe deja constancia."""
    t = _turno_abierto(con)
    if t:
        return t["id"]
    return _abrir_turno(con, 0, auto=True)


def _minutos(desde, hasta):
    from datetime import datetime as _dt
    try:
        return (_dt.fromisoformat(hasta) - _dt.fromisoformat(desde)).total_seconds() / 60
    except Exception:
        return None


def _informe_turno(con, turno_id):
    """Todo lo que paso en un turno, calculado en el momento a partir de las
    ventas. No se guarda como texto: si un dia se corrige algo, el informe
    refleja la correccion."""
    t = con.execute("SELECT * FROM turnos WHERE id = ?", (turno_id,)).fetchone()
    if not t:
        raise HTTPException(404, "No existe ese turno")

    hasta = t["cerrado_en"] or db.ahora()

    # -- ventas: todo neteado (las anulaciones restan solas)
    tot = con.execute(
        "SELECT COALESCE(SUM(total),0) AS total, COALESCE(SUM(neto),0) AS neto, "
        "COALESCE(SUM(iva),0) AS iva FROM ventas WHERE turno_id = ?", (turno_id,),
    ).fetchone()
    cantidad = con.execute(
        "SELECT COUNT(*) AS c FROM ventas WHERE turno_id = ? AND estado = 'completada'",
        (turno_id,),
    ).fetchone()["c"]

    por_medio = {}
    for medio in ("efectivo", "debito", "credito"):
        por_medio[medio] = con.execute(
            "SELECT COALESCE(SUM(total),0) AS t FROM ventas WHERE turno_id = ? AND medio_pago = ?",
            (turno_id, medio),
        ).fetchone()["t"]

    anul = con.execute(
        "SELECT COUNT(*) AS c, COALESCE(SUM(total),0) AS t FROM ventas "
        "WHERE turno_id = ? AND estado = 'anulada'", (turno_id,),
    ).fetchone()

    # -- efectivo
    ingresos = con.execute(
        "SELECT COALESCE(SUM(monto),0) AS t FROM movimientos_caja "
        "WHERE turno_id = ? AND tipo = 'ingreso'", (turno_id,)).fetchone()["t"]
    retiros = con.execute(
        "SELECT COALESCE(SUM(monto),0) AS t FROM movimientos_caja "
        "WHERE turno_id = ? AND tipo = 'retiro'", (turno_id,)).fetchone()["t"]
    esperado = t["fondo_inicial"] + por_medio["efectivo"] + ingresos - retiros

    # -- mas vendidos: cantidad neteada por articulo (la anulacion resta)
    mas_vendidos = [dict(f) for f in con.execute(
        "SELECT vi.nombre, SUM(vi.cantidad) AS cantidad, SUM(vi.subtotal) AS total "
        "FROM venta_items vi JOIN ventas v ON v.id = vi.venta_id "
        "WHERE v.turno_id = ? GROUP BY vi.articulo_id, vi.nombre "
        "HAVING SUM(vi.cantidad) > 0 ORDER BY cantidad DESC, total DESC LIMIT 10",
        (turno_id,),
    )]

    opciones = [dict(f) for f in con.execute(
        "SELECT vio.nombre, SUM(vi.cantidad) AS veces "
        "FROM venta_item_opciones vio "
        "JOIN venta_items vi ON vi.id = vio.venta_item_id "
        "JOIN ventas v ON v.id = vi.venta_id "
        "WHERE v.turno_id = ? GROUP BY vio.nombre "
        "HAVING SUM(vi.cantidad) > 0 ORDER BY veces DESC LIMIT 10",
        (turno_id,),
    )]

    # -- pedidos: cuantos y cuanto tardaron en estar listos
    pedidos = con.execute(
        "SELECT creada_en, listo_en, estado_pedido FROM ventas "
        "WHERE turno_id = ? AND numero_pedido IS NOT NULL AND estado != 'anulada'",
        (turno_id,),
    ).fetchall()
    tiempos = [m for m in (_minutos(p["creada_en"], p["listo_en"]) for p in pedidos
                           if p["listo_en"]) if m is not None]
    pendientes = sum(1 for p in pedidos if p["estado_pedido"] in ("preparando", "listo"))

    movimientos = [dict(m) for m in con.execute(
        "SELECT * FROM movimientos_caja WHERE turno_id = ? ORDER BY id", (turno_id,))]

    # -- detalle, en el orden en que se teclea en el portal del SII
    detalle = [dict(f) for f in con.execute(
        "SELECT id, creada_en, numero_pedido, total, medio_pago, estado, anula_a "
        "FROM ventas WHERE turno_id = ? ORDER BY id", (turno_id,))]

    return {
        "abierto": t["cerrado_en"] is None,
        "turno": {
            "id": t["id"], "fecha": t["fecha"],
            "abierto_en": t["abierto_en"], "cerrado_en": t["cerrado_en"],
            "abierto": t["cerrado_en"] is None,
            "abierto_auto": bool(t["abierto_auto"]),
            "duracion_min": round(_minutos(t["abierto_en"], hasta) or 0),
            "nota": t["nota"],
        },
        "ventas": {
            "cantidad": cantidad,
            "total": tot["total"], "neto": tot["neto"], "iva": tot["iva"],
            "ticket_promedio": round(tot["total"] / cantidad) if cantidad else 0,
            "por_medio": por_medio,
            "anuladas": {"cantidad": anul["c"], "total": anul["t"]},
        },
        "efectivo": {
            "fondo_inicial": t["fondo_inicial"],
            "ventas": por_medio["efectivo"],
            "ingresos": ingresos, "retiros": retiros,
            "esperado": esperado,
            "contado": t["efectivo_contado"],
            "sistema_al_cerrar": t["efectivo_sistema"],
            "diferencia": t["diferencia"],
        },
        "mas_vendidos": mas_vendidos,
        "opciones_mas_pedidas": opciones,
        "pedidos": {
            "cantidad": len(pedidos),
            "pendientes": pendientes,
            "minutos_promedio": round(sum(tiempos) / len(tiempos), 1) if tiempos else None,
            "minutos_maximo": round(max(tiempos), 1) if tiempos else None,
            "avisos": wsp.resumen_turno(con, turno_id),
        },
        "movimientos": movimientos,
        "detalle": detalle,
    }


@app.get("/api/turnos/actual")
def turno_actual():
    con = db.conectar()
    try:
        t = _turno_abierto(con)
        if not t:
            return {"abierto": False}
        return _informe_turno(con, t["id"])
    finally:
        con.close()


@app.post("/api/turnos/abrir")
def abrir_turno(a: FondoTurno):
    con = db.conectar()
    try:
        if _turno_abierto(con):
            raise HTTPException(400, "Ya hay un turno abierto. Cierralo antes de abrir otro.")
        tid = _abrir_turno(con, a.fondo_inicial)
        con.commit()
        return _informe_turno(con, tid)
    finally:
        con.close()


@app.put("/api/turnos/actual/fondo")
def corregir_fondo(f: FondoTurno):
    """Se puede corregir el fondo mientras el turno siga abierto: es lo que
    arregla un turno que se abrio solo con fondo cero."""
    con = db.conectar()
    try:
        t = _turno_abierto(con)
        if not t:
            raise HTTPException(400, "No hay turno abierto")
        con.execute("UPDATE turnos SET fondo_inicial = ?, abierto_auto = 0 WHERE id = ?",
                    (f.fondo_inicial, t["id"]))
        con.commit()
        return _informe_turno(con, t["id"])
    finally:
        con.close()


@app.post("/api/turnos/movimiento")
def movimiento_caja(m: MovimientoCaja):
    if m.tipo not in ("ingreso", "retiro"):
        raise HTTPException(400, "El tipo debe ser ingreso o retiro")
    con = db.conectar()
    try:
        t = _turno_abierto(con)
        if not t:
            raise HTTPException(400, "Abre el turno antes de anotar movimientos")
        con.execute(
            "INSERT INTO movimientos_caja (fecha, turno_id, tipo, monto, motivo, creado_en) "
            "VALUES (?,?,?,?,?,?)",
            (db.hoy(), t["id"], m.tipo, m.monto, m.motivo, db.ahora()),
        )
        con.commit()
        return _informe_turno(con, t["id"])
    finally:
        con.close()


@app.delete("/api/turnos/movimiento/{mov_id}")
def borrar_movimiento(mov_id: int):
    """Los movimientos si se borran: son anotaciones, no ventas. Solo del turno abierto."""
    con = db.conectar()
    try:
        t = _turno_abierto(con)
        if not t:
            raise HTTPException(400, "No hay turno abierto")
        con.execute("DELETE FROM movimientos_caja WHERE id = ? AND turno_id = ?",
                    (mov_id, t["id"]))
        con.commit()
        return _informe_turno(con, t["id"])
    finally:
        con.close()


@app.post("/api/turnos/cerrar")
def cerrar_turno(c: CierreTurno):
    con = db.conectar()
    try:
        # Tomada la base desde ya: una venta que entrara entre calcular lo
        # esperado y cerrar quedaria en un turno cerrado sin estar en su cuadre.
        con.execute("BEGIN IMMEDIATE")
        t = _turno_abierto(con)
        if not t:
            raise HTTPException(400, "No hay turno abierto")
        inf = _informe_turno(con, t["id"])
        esperado = inf["efectivo"]["esperado"]
        con.execute(
            "UPDATE turnos SET cerrado_en = ?, efectivo_contado = ?, efectivo_sistema = ?, "
            "diferencia = ?, nota = ? WHERE id = ?",
            (db.ahora(), c.efectivo_contado, esperado,
             c.efectivo_contado - esperado, c.nota, t["id"]),
        )
        con.commit()
        return _informe_turno(con, t["id"])
    finally:
        con.close()


@app.get("/api/turnos")
def historial_turnos(limite: int = 60):
    """Los ultimos turnos con sus numeros clave, del mas nuevo al mas viejo."""
    con = db.conectar()
    try:
        salida = []
        for t in con.execute(
            "SELECT id FROM turnos ORDER BY abierto_en DESC, id DESC LIMIT ?", (limite,)
        ).fetchall():
            inf = _informe_turno(con, t["id"])
            salida.append({
                "turno": inf["turno"],
                "ventas": inf["ventas"]["cantidad"],
                "total": inf["ventas"]["total"],
                "efectivo": inf["efectivo"]["ventas"],
                "diferencia": inf["efectivo"]["diferencia"],
            })
        return salida
    finally:
        con.close()


@app.get("/api/turnos/{turno_id}/informe")
def informe_turno(turno_id: int):
    con = db.conectar()
    try:
        return _informe_turno(con, turno_id)
    finally:
        con.close()


def _celda(valor):
    """Un texto que empieza con = + - @ Excel lo toma como formula: se le
    antepone ' para que se vea tal cual. Los numeros (negativos incluidos) no."""
    if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@"):
        return "'" + valor
    return valor


@app.get("/api/turnos/{turno_id}/ventas.csv")
def ventas_turno_csv(turno_id: int):
    """Las ventas del turno en CSV, para el contador o para Excel."""
    import csv
    import io

    con = db.conectar()
    try:
        t = con.execute("SELECT fecha FROM turnos WHERE id = ?", (turno_id,)).fetchone()
        if not t:
            raise HTTPException(404, "No existe ese turno")
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["venta", "hora", "pedido", "estado", "medio_pago",
                    "neto", "iva", "total", "articulo", "opciones", "cantidad",
                    "precio_unitario", "subtotal"])
        for v in con.execute(
            "SELECT * FROM ventas WHERE turno_id = ? ORDER BY id", (turno_id,)
        ).fetchall():
            for it in con.execute(
                "SELECT * FROM venta_items WHERE venta_id = ? ORDER BY id", (v["id"],)
            ).fetchall():
                ops = " | ".join(
                    (o["padre"] + " > " if o["padre"] else "") + o["nombre"]
                    for o in con.execute(
                        "SELECT nombre, padre FROM venta_item_opciones "
                        "WHERE venta_item_id = ? ORDER BY id", (it["id"],))
                )
                w.writerow([_celda(x) for x in (
                    v["id"], v["creada_en"][11:16], v["numero_pedido"] or "",
                    v["estado"], v["medio_pago"], v["neto"], v["iva"], v["total"],
                    it["nombre"], ops, it["cantidad"], it["precio_unitario"],
                    it["subtotal"])])
        # BOM para que Excel en Windows abra los acentos bien
        cuerpo = "﻿" + buf.getvalue()
        return Response(
            content=cuerpo.encode("utf-8"), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="turno-{turno_id}-{t["fecha"]}.csv"'},
        )
    finally:
        con.close()

# =================================================================== respaldos

@app.get("/api/respaldo/estado")
def estado_respaldo():
    return {
        "ultimo": respaldo.ultimo(),
        "cada_minutos": MINUTOS_RESPALDO,
        "base": db.RUTA_DB,
        "informe": _ultimo_respaldo["informe"],
    }


@app.post("/api/respaldo")
def respaldar_ahora():
    informe = respaldo.hacer_respaldo(verboso=True)
    _ultimo_respaldo["informe"] = informe
    if not informe["ok"]:
        raise HTTPException(500, informe.get("error", "No se pudo respaldar"))
    return informe


@app.get("/api/respaldo/lista")
def lista_respaldos():
    return respaldo.listar()


# ===================================================================== whatsapp

class AjustesWsp(BaseModel):
    texto_listo: Optional[str] = None
    texto_bienvenida: Optional[str] = None
    texto_registrado: Optional[str] = None
    texto_ya_listo: Optional[str] = None
    qr_en_pantalla: Optional[bool] = None


class PruebaWsp(BaseModel):
    telefono: str = Field(min_length=1)


class EntranteWsp(BaseModel):
    telefono: str
    nombre: Optional[str] = None
    texto: Optional[str] = ""


@app.get("/api/wsp/estado")
def estado_wsp():
    e = wsp.estado()
    e["hoy"] = wsp.resumen_hoy()
    e["ajustes"] = wsp.ajustes()
    e["ajustes"]["qr_en_pantalla"] = e["ajustes"]["qr_en_pantalla"] == "1"
    return e


@app.get("/api/wsp/qr.png")
def qr_vinculacion():
    """El QR para vincular la cuenta: se escanea desde el celular del chip aparte."""
    texto = wsp.qr()
    if not texto:
        raise HTTPException(404, "No hay QR pendiente")
    return Response(content=wsp.qr_png(texto), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/wsp/mostrador.png")
def qr_mostrador():
    """El QR para el cliente: abre WhatsApp con 'Pedido ' escrito; agrega su numero y manda."""
    e = wsp.estado()
    if not e.get("numero"):
        raise HTTPException(404, "WhatsApp no esta vinculado todavia")
    return Response(content=wsp.qr_png(wsp.enlace_mostrador(e["numero"])), media_type="image/png")


@app.get("/api/wsp/avisos")
def avisos_wsp():
    return {"avisos": wsp.avisos_de_hoy(), "hoy": wsp.resumen_hoy()}


@app.post("/api/wsp/prueba")
def prueba_wsp(p: PruebaWsp):
    try:
        telefono = wsp.normalizar(p.telefono)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ok, error, _ = wsp.enviar(telefono, "Mensaje de prueba del punto de venta 👋")
    if not ok:
        raise HTTPException(502, error)
    return {"ok": True, "telefono": wsp.bonito(telefono)}


@app.post("/api/wsp/cerrar-sesion")
def cerrar_sesion_wsp():
    codigo, d = wsp.cerrar_sesion()
    if codigo != 200:
        raise HTTPException(502, d.get("error", "No se pudo cerrar la sesion"))
    return d


@app.post("/api/wsp/entrante")
def entrante_wsp(m: EntranteWsp, request: Request):
    """Lo llama el servicio de Node por cada mensaje que llega."""
    if not _es_local(request):
        raise HTTPException(403, "Solo desde este equipo")
    return {"responder": wsp.procesar_entrante(m.telefono, m.nombre, m.texto or "")}


@app.put("/api/wsp/ajustes")
def guardar_ajustes_wsp(a: AjustesWsp):
    con = db.conectar()
    try:
        for clave in ("texto_listo", "texto_bienvenida", "texto_registrado", "texto_ya_listo"):
            valor = getattr(a, clave)
            if valor is not None:
                db.guardar_ajuste(con, clave, valor.strip() or wsp.TEXTOS[clave])
        if a.qr_en_pantalla is not None:
            db.guardar_ajuste(con, "qr_en_pantalla", "1" if a.qr_en_pantalla else "0")
        con.commit()
        aj = wsp.ajustes(con)
        aj["qr_en_pantalla"] = aj["qr_en_pantalla"] == "1"
        return aj
    finally:
        con.close()


# ==================================================================== vigilante

@app.get("/api/salud")
def salud():
    """Lo consulta el vigilante cada pocos segundos. Si esto no contesta, reinicia."""
    con = db.conectar()
    try:
        con.execute("SELECT 1").fetchone()
    finally:
        con.close()
    return {"ok": True, "pid": os.getpid(), "base": db.RUTA_DB}


def _es_local(request: Request):
    return (request.client is None
            or request.client.host in ("127.0.0.1", "::1", "localhost"))


@app.post("/api/apagar")
def apagar(request: Request):
    """Cierre ordenado: termina de atender, respalda y sale.

    Solo desde este mismo equipo. Lo usa el vigilante al reiniciar o al salir,
    para que el respaldo final alcance a hacerse en vez de matar el proceso.
    """
    if not _es_local(request):
        raise HTTPException(403, "Solo se puede apagar desde este equipo")
    servidor = _servidor["uvicorn"]
    if servidor is not None:
        servidor.should_exit = True
    else:
        import signal
        signal.raise_signal(signal.SIGINT)
    return {"ok": True}


# ===================================================================== paginas

@app.get("/")
def pagina_venta():
    return FileResponse(os.path.join(WEB, "venta.html"))


@app.get("/articulos")
def pagina_articulos():
    return FileResponse(os.path.join(WEB, "articulos.html"))


@app.get("/pedidos")
def pagina_pedidos():
    return FileResponse(os.path.join(WEB, "pedidos.html"))


@app.get("/turno")
def pagina_turno():
    return FileResponse(os.path.join(WEB, "turno.html"))


@app.get("/whatsapp")
def pagina_whatsapp():
    return FileResponse(os.path.join(WEB, "whatsapp.html"))


@app.get("/cierre")
def pagina_cierre():
    # Ruta vieja: sigue llevando al mismo sitio
    return FileResponse(os.path.join(WEB, "turno.html"))


@app.exception_handler(HTTPException)
def error_legible(request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


def _puerto_ocupado(puerto):
    import socket
    with socket.socket() as s:
        try:
            s.bind(("0.0.0.0", puerto))
            return False
        except OSError:
            return True


if __name__ == "__main__":
    import sys
    import uvicorn

    puerto = int(os.environ.get("POS_PUERTO", 8000))
    if _puerto_ocupado(puerto):
        print(f"Ya hay un punto de venta corriendo en http://localhost:{puerto}")
        print("(si esta el icono junto al reloj, usalo desde ahi; no hace falta esta ventana)")
        _parar.set()             # que el respaldo de salida no corra: no arranco nada
        sys.exit(2)

    # Sin ventana (bajo el vigilante) no tiene sentido anotar cada peticion:
    # la pantalla de pedidos pregunta cada 3 s y llenaria el registro.
    oculto = bool(os.environ.get("POS_OCULTO"))
    config = uvicorn.Config(app, host="0.0.0.0", port=puerto, access_log=not oculto)
    _servidor["uvicorn"] = uvicorn.Server(config)
    _servidor["uvicorn"].run()
