"""Ventas, stock, anulaciones, vuelto e IVA.

Levanta su propio servidor con una base temporal: no toca la base real ni
hace falta tener el sistema corriendo.
"""

import sys

from ayuda_prueba import Marcador, ServidorTemporal

m = Marcador()

with ServidorTemporal() as s:
    print(f"Servidor de pruebas en {s.base}\n")

    print("=== 1. articulos ===")
    cafe = s.pedir("/api/articulos", {"nombre": "Cafe cortado", "precio": 2500,
                                      "controla_stock": False, "requiere_preparacion": True})
    bebida = s.pedir("/api/articulos", {"nombre": "Bebida lata", "precio": 1500,
                                        "stock": 10, "controla_stock": True,
                                        "requiere_preparacion": False})
    galleta = s.pedir("/api/articulos", {"nombre": "Galleta", "precio": 900,
                                         "stock": 5, "controla_stock": True,
                                         "requiere_preparacion": False})
    m.afirmar("creados", all("id" in x for x in (cafe, bebida, galleta)))
    m.check("codigo repetido rechazado",
            s.pedir("/api/articulos", {"nombre": "A", "precio": 1, "codigo": "X"}) and
            s.pedir("/api/articulos", {"nombre": "B", "precio": 1, "codigo": "X"}).get("_codigo"),
            400)

    print("\n=== 2. venta solo de estanteria: sin numero de pedido ===")
    v1 = s.pedir("/api/ventas", {"items": [{"articulo_id": bebida["id"], "cantidad": 2}],
                                 "medio_pago": "debito"})
    m.check("total", v1["total"], 3000)
    m.check("numero_pedido", v1["numero_pedido"], None)
    m.check("neto+iva == total", v1["neto"] + v1["iva"], v1["total"])

    print("\n=== 3. venta mixta: pedido 1 y vuelto ===")
    v2 = s.pedir("/api/ventas", {"items": [{"articulo_id": cafe["id"], "cantidad": 1},
                                           {"articulo_id": galleta["id"], "cantidad": 1}],
                                 "medio_pago": "efectivo", "efectivo_recibido": 5000})
    m.check("total", v2["total"], 3400)
    m.check("numero_pedido", v2["numero_pedido"], 1)
    m.check("vuelto", v2["vuelto"], 1600)

    print("\n=== 4. el numero de pedido avanza ===")
    v3 = s.pedir("/api/ventas", {"items": [{"articulo_id": cafe["id"], "cantidad": 2}],
                                 "medio_pago": "credito"})
    m.check("numero_pedido", v3["numero_pedido"], 2)
    m.check("total", v3["total"], 5000)

    print("\n=== 5. stock descontado ===")
    arts = {a["nombre"]: a for a in s.pedir("/api/articulos")}
    m.check("bebida", arts["Bebida lata"]["stock"], 8)
    m.check("galleta", arts["Galleta"]["stock"], 4)
    m.check("cafe no controla stock", arts["Cafe cortado"]["controla_stock"], 0)

    print("\n=== 6. totales del dia ===")
    d = s.pedir("/api/ventas/dia")
    m.check("efectivo", d["totales"]["efectivo"], 3400)
    m.check("debito", d["totales"]["debito"], 3000)
    m.check("credito", d["totales"]["credito"], 5000)
    m.check("total dia", d["total_dia"], 11400)
    m.check("cantidad", d["cantidad"], 3)

    print("\n=== 7. anulacion: devuelve stock y descuenta del total ===")
    m.check("anulada", s.pedir(f"/api/ventas/{v2['id']}/anular", metodo="POST").get("ok"), True)
    arts = {a["nombre"]: a for a in s.pedir("/api/articulos")}
    m.check("galleta vuelve a 5", arts["Galleta"]["stock"], 5)
    d = s.pedir("/api/ventas/dia")
    m.check("efectivo vuelve a 0", d["totales"]["efectivo"], 0)
    m.check("total dia", d["total_dia"], 8000)
    m.check("no cuenta como venta", d["cantidad"], 2)

    print("\n=== 8. no se puede anular dos veces ===")
    m.check("rechazada", s.pedir(f"/api/ventas/{v2['id']}/anular", metodo="POST").get("_codigo"), 400)

    print("\n=== 9. validaciones ===")
    m.check("venta vacia",
            s.pedir("/api/ventas", {"items": [], "medio_pago": "efectivo"}).get("_codigo"), 400)
    m.check("medio invalido",
            s.pedir("/api/ventas", {"items": [{"articulo_id": bebida["id"], "cantidad": 1}],
                                    "medio_pago": "cheque"}).get("_codigo"), 400)
    m.check("efectivo insuficiente",
            s.pedir("/api/ventas", {"items": [{"articulo_id": bebida["id"], "cantidad": 1}],
                                    "medio_pago": "efectivo",
                                    "efectivo_recibido": 100}).get("_codigo"), 400)
    m.check("articulo inexistente",
            s.pedir("/api/ventas", {"items": [{"articulo_id": 99999, "cantidad": 1}],
                                    "medio_pago": "efectivo"}).get("_codigo"), 400)
    viejo = s.pedir("/api/articulos", {"nombre": "Ya no se vende", "precio": 100,
                                       "controla_stock": False})
    s.pedir(f"/api/articulos/{viejo['id']}", metodo="DELETE")
    m.check("articulo desactivado",
            s.pedir("/api/ventas", {"items": [{"articulo_id": viejo["id"], "cantidad": 1}],
                                    "medio_pago": "efectivo"}).get("_codigo"), 400)
    m.check("cantidad cero",
            s.pedir("/api/ventas", {"items": [{"articulo_id": bebida["id"], "cantidad": 0}],
                                    "medio_pago": "efectivo"}).get("_codigo"), 422)

    print("\n=== 10. el precio historico no cambia al subir el precio ===")
    s.pedir(f"/api/articulos/{galleta['id']}",
            {"nombre": "Galleta", "precio": 1500, "stock": 5,
             "controla_stock": True, "requiere_preparacion": False}, metodo="PUT")
    d = s.pedir("/api/ventas/dia")
    linea = next(i for v in d["ventas"] for i in v["items"] if i["nombre"] == "Galleta")
    m.check("la venta vieja conserva su precio", abs(linea["precio_unitario"]), 900)

    print("\n=== 11. redondeo de IVA en precios feos ===")
    raro = s.pedir("/api/articulos", {"nombre": "Precio raro", "precio": 1333,
                                      "controla_stock": False, "requiere_preparacion": False})
    vr = s.pedir("/api/ventas", {"items": [{"articulo_id": raro["id"], "cantidad": 3}],
                                 "medio_pago": "debito"})
    m.check("neto+iva == total", vr["neto"] + vr["iva"], vr["total"])
    m.check("total", vr["total"], 3999)

    print("\n=== 12. editar sin tocar el stock no deshace ventas ===")
    # Bebida quedo en 8. Se vende 1 mas (7) y se edita el precio desde un
    # formulario que no manda stock: debe seguir en 7, no volver a 8.
    s.pedir("/api/ventas", {"items": [{"articulo_id": bebida["id"], "cantidad": 1}],
                            "medio_pago": "debito"})
    s.pedir(f"/api/articulos/{bebida['id']}",
            {"nombre": "Bebida lata", "precio": 1600,
             "controla_stock": True, "requiere_preparacion": False}, metodo="PUT")
    arts = {a["nombre"]: a for a in s.pedir("/api/articulos")}
    m.check("stock intacto al editar sin stock", arts["Bebida lata"]["stock"], 7)
    m.check("precio editado", arts["Bebida lata"]["precio"], 1600)
    s.pedir(f"/api/articulos/{bebida['id']}",
            {"nombre": "Bebida lata", "precio": 1600, "stock": 12,
             "controla_stock": True, "requiere_preparacion": False}, metodo="PUT")
    arts = {a["nombre"]: a for a in s.pedir("/api/articulos")}
    m.check("stock cambiado a mano se aplica", arts["Bebida lata"]["stock"], 12)

    print("\n=== 13. la suma de movimientos cuadra con el stock ===")
    import os
    import sqlite3
    con = sqlite3.connect(os.path.join(s.carpeta, "pos.db"))
    for nombre, stock, suma in con.execute(
        "SELECT a.nombre, a.stock, COALESCE(SUM(mv.delta), 0) FROM articulos a "
        "LEFT JOIN movimientos_stock mv ON mv.articulo_id = a.id AND mv.opcion_id IS NULL "
        "WHERE a.controla_stock = 1 GROUP BY a.id"
    ).fetchall():
        m.check(f"{nombre}: movimientos = stock", suma, stock)
    con.close()

sys.exit(m.resumen())
