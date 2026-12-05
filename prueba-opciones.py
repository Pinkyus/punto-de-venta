"""Opciones en arbol: subgrupos que aparecen al elegir, combinables por defecto.

Levanta su propio servidor con una base temporal: no toca la base real.
"""

import sys

from ayuda_prueba import Marcador, ServidorTemporal

m = Marcador()


def grupo(s, art_id, nombre, padre=None, **extra):
    d = {"nombre": nombre, "opcion_padre_id": padre}
    d.update(extra)
    return s.pedir(f"/api/articulos/{art_id}/grupos", d)["id"]


def opcion(s, grupo_id, nombre, extra=0):
    return s.pedir(f"/api/grupos/{grupo_id}/opciones",
                   {"nombre": nombre, "precio_extra": extra})["id"]


with ServidorTemporal() as s:
    print(f"Servidor de pruebas en {s.base}\n")

    print("=== preparacion: el waffle en arbol ===")
    #  Waffle $3000
    #  └─ Base (combinables, opcional)
    #     ├─ Manjar
    #     │  └─ Fruta: Frutilla +500, Platano +400
    #     ├─ Nutella +800
    #     │  └─ Extra: Helado +1000, Crema +300
    #     └─ Chocolate +600            (sin subgrupo)
    #  └─ Tamano (solo uno, obligatorio): Normal, Grande +1500
    waffle = s.pedir("/api/articulos", {"nombre": "Waffle", "precio": 3000,
                                        "controla_stock": False, "requiere_preparacion": True})
    W = waffle["id"]
    base = grupo(s, W, "Base")
    manjar = opcion(s, base, "Manjar")
    nutella = opcion(s, base, "Nutella", 800)
    chocolate = opcion(s, base, "Chocolate", 600)

    fruta_m = grupo(s, W, "Fruta", padre=manjar)
    frutilla = opcion(s, fruta_m, "Frutilla", 500)
    platano = opcion(s, fruta_m, "Platano", 400)

    extra_n = grupo(s, W, "Extra", padre=nutella)
    helado = opcion(s, extra_n, "Helado", 1000)
    crema = opcion(s, extra_n, "Crema", 300)

    tamano = grupo(s, W, "Tamano", multiple=False, minimo=1)
    normal = opcion(s, tamano, "Normal")
    grande = opcion(s, tamano, "Grande", 1500)
    print("  waffle con Base (arbol) y Tamano (excluyente)")

    print("\n=== 1. el arbol llega armado ===")
    art = next(a for a in s.pedir("/api/articulos") if a["id"] == W)
    m.check("grupos de primer nivel", [g["nombre"] for g in art["grupos"]], ["Base", "Tamano"])
    base_g = art["grupos"][0]
    m.check("por defecto se combinan", base_g["multiple"], 1)
    m.check("y son opcionales", base_g["minimo"], 0)
    man = next(o for o in base_g["opciones"] if o["nombre"] == "Manjar")
    m.check("Manjar tiene subgrupo", [g["nombre"] for g in man["subgrupos"]], ["Fruta"])
    m.check("con sus frutas", [o["nombre"] for o in man["subgrupos"][0]["opciones"]],
            ["Frutilla", "Platano"])
    cho = next(o for o in base_g["opciones"] if o["nombre"] == "Chocolate")
    m.check("Chocolate no tiene subgrupos", cho["subgrupos"], [])

    print("\n=== 2. se pueden combinar bases y frutas ===")
    v = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [manjar, nutella, frutilla, platano,
                                                        helado, normal]}],
                                "medio_pago": "efectivo"})
    m.check("manjar + nutella + 2 frutas + helado", v["total"], 3000 + 800 + 500 + 400 + 1000)

    print("\n=== 3. sin nada de base tambien vale (es opcional) ===")
    v = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [normal]}], "medio_pago": "efectivo"})
    m.check("waffle solo", v["total"], 3000)

    print("\n=== 4. no se puede elegir la fruta sin su base ===")
    r = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [frutilla, normal]}],
                                "medio_pago": "efectivo"})
    m.check("rechazada", r.get("_codigo"), 400)
    m.afirmar("explica que falta la base",
              "Frutilla" in (r.get("_error") or "") and "depende" in (r.get("_error") or ""),
              f"-> {r.get('_error')}")

    print("\n=== 5. la fruta de manjar no vale con nutella sola ===")
    r = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [nutella, frutilla, normal]}],
                                "medio_pago": "efectivo"})
    m.check("rechazada", r.get("_codigo"), 400)

    print("\n=== 6. el grupo excluyente sigue siendo excluyente ===")
    r = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [normal, grande]}],
                                "medio_pago": "efectivo"})
    m.check("dos tamanos rechazados", r.get("_codigo"), 400)
    r = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [manjar]}], "medio_pago": "efectivo"})
    m.check("sin tamano rechazado (obligatorio)", r.get("_codigo"), 400)

    print("\n=== 7. lo elegido se guarda en orden de arbol con su padre ===")
    v = s.pedir("/api/ventas", {"items": [{"articulo_id": W, "cantidad": 1,
                                           "opciones": [manjar, platano, nutella, crema, grande]}],
                                "medio_pago": "debito"})
    dia = s.pedir("/api/ventas/dia")
    linea = next(i for vv in dia["ventas"] if vv["id"] == v["id"] for i in vv["items"])
    secuencia = [(o["nombre"], o["padre"]) for o in linea["opciones"]]
    m.check("orden y padres", secuencia,
            [("Manjar", None), ("Platano", "Manjar"),
             ("Nutella", None), ("Crema", "Nutella"),
             ("Grande", None)])
    m.check("precio unitario", linea["precio_unitario"], 3000 + 400 + 800 + 300 + 1500)

    print("\n=== 8. la pantalla de pedidos recibe padre para agrupar ===")
    pedido = next(p for p in s.pedir("/api/pedidos")["pedidos"] if p["id"] == v["id"])
    ops = pedido["items"][0]["opciones"]
    m.check("trae nombre y padre", [(o["nombre"], o["padre"]) for o in ops][:2],
            [("Manjar", None), ("Platano", "Manjar")])

    print("\n=== 9. un subgrupo no se puede colgar de una opcion de otro articulo ===")
    crepe = s.pedir("/api/articulos", {"nombre": "Crepe", "precio": 2000,
                                       "controla_stock": False, "requiere_preparacion": True})
    r = s.pedir(f"/api/articulos/{crepe['id']}/grupos",
                {"nombre": "Colado", "opcion_padre_id": manjar})
    m.check("rechazado", r.get("_codigo"), 400)

    print("\n=== 10. borrar una opcion se lleva su subarbol ===")
    m.check("borrada", s.pedir(f"/api/opciones/{manjar}", metodo="DELETE").get("ok"), True)
    art = next(a for a in s.pedir("/api/articulos") if a["id"] == W)
    nombres_base = [o["nombre"] for o in art["grupos"][0]["opciones"]]
    m.check("Manjar ya no esta", "Manjar" in nombres_base, False)
    todos = s.pedir(f"/api/articulos/{W}/grupos")
    def nombres_grupos(gs, out=[]):
        for g in gs:
            out.append(g["nombre"])
            for o in g["opciones"]:
                nombres_grupos(o["subgrupos"], out)
        return out
    m.check("el grupo Fruta de Manjar tambien se fue",
            "Fruta" in nombres_grupos(todos, []), False)
    m.check("el Extra de Nutella sigue", "Extra" in nombres_grupos(todos, []), True)

    print("\n=== 11. las ventas viejas conservan Manjar y su fruta ===")
    dia = s.pedir("/api/ventas/dia")
    linea = next(i for vv in dia["ventas"] if vv["id"] == v["id"] for i in vv["items"])
    m.check("siguen ahi", [o["nombre"] for o in linea["opciones"]][:2], ["Manjar", "Platano"])

    print("\n=== 12. borrar un grupo de primer nivel se lleva todo lo de abajo ===")
    s.pedir(f"/api/grupos/{base}", metodo="DELETE")
    todos = s.pedir(f"/api/articulos/{W}/grupos")
    m.check("solo queda Tamano", nombres_grupos(todos, []), ["Tamano"])

    print("\n=== 13. la anulacion copia las opciones con su padre ===")
    s.pedir(f"/api/ventas/{v['id']}/anular", metodo="POST")
    dia = s.pedir("/api/ventas/dia")
    espejo = next(vv for vv in dia["ventas"] if vv.get("anula_a") == v["id"])
    m.check("espejo con padres",
            [(o["nombre"], o["padre"]) for o in espejo["items"][0]["opciones"]][:2],
            [("Manjar", None), ("Platano", "Manjar")])

    print("\n=== 14. una opcion puede llevar su propio stock (Bebestibles > Coca lata) ===")
    beb = s.pedir("/api/articulos", {"nombre": "Bebestibles", "precio": 0,
                                     "controla_stock": False, "requiere_preparacion": False})["id"]
    bebida = grupo(s, beb, "Bebida", multiple=False, minimo=1)
    coca = s.pedir(f"/api/grupos/{bebida}/opciones",
                   {"nombre": "Coca lata", "precio_extra": 1500,
                    "controla_stock": True, "stock": 5})["id"]
    agua = opcion(s, bebida, "Agua", 1000)          # sin stock: no se cuenta

    def opc(oid):
        for a in s.pedir("/api/articulos"):
            if a["id"] == beb:
                for g in a["grupos"]:
                    for o in g["opciones"]:
                        if o["id"] == oid:
                            return o
    m.check("nace con 5", opc(coca)["stock"], 5)
    m.check("el agua no cuenta", opc(agua)["controla_stock"], 0)

    v2 = s.pedir("/api/ventas", {"items": [{"articulo_id": beb, "cantidad": 2, "opciones": [coca]}],
                                 "medio_pago": "efectivo"})
    m.check("cobra 2 x 1500", v2["total"], 3000)
    m.check("descuenta 2", opc(coca)["stock"], 3)

    v_agua = s.pedir("/api/ventas", {"items": [{"articulo_id": beb, "cantidad": 1, "opciones": [agua]}],
                                     "medio_pago": "efectivo"})
    m.check("vender agua no toca la coca", opc(coca)["stock"], 3)
    m.check("ni deja stock raro en el agua", opc(agua)["stock"], 0)

    s.pedir(f"/api/ventas/{v2['id']}/anular", metodo="POST")
    m.check("anular devuelve las 2", opc(coca)["stock"], 5)

    m.check("ingreso", s.pedir(f"/api/opciones/{coca}/ingreso?cantidad=12", metodo="POST").get("ok"), True)
    m.check("ahora 17", opc(coca)["stock"], 17)
    r = s.pedir(f"/api/opciones/{agua}/ingreso?cantidad=3", metodo="POST")
    m.check("no se ingresa a una opcion que no cuenta", r.get("_codigo"), 400)

    # Pasar el agua a contar: la edicion fija el stock por ajuste
    s.pedir(f"/api/opciones/{agua}", {"nombre": "Agua", "precio_extra": 1000,
                                      "controla_stock": True, "stock": 9}, metodo="PUT")
    m.check("agua ahora cuenta y tiene 9", (opc(agua)["controla_stock"], opc(agua)["stock"]), (1, 9))

    print("\n=== 14b. anular solo devuelve lo que la venta desconto ===")
    # El agua se vendio cuando no contaba stock: anular esa venta no le suma.
    s.pedir(f"/api/ventas/{v_agua['id']}/anular", metodo="POST")
    m.check("el agua sigue en 9", opc(agua)["stock"], 9)
    # Lo mismo con un articulo que empezo a contar stock despues de venderse
    pan = s.pedir("/api/articulos", {"nombre": "Pan", "precio": 500,
                                     "controla_stock": False, "requiere_preparacion": False})["id"]
    vp = s.pedir("/api/ventas", {"items": [{"articulo_id": pan, "cantidad": 2}],
                                 "medio_pago": "efectivo"})
    s.pedir(f"/api/articulos/{pan}", {"nombre": "Pan", "precio": 500, "stock": 4,
                                      "controla_stock": True, "requiere_preparacion": False},
            metodo="PUT")
    s.pedir(f"/api/ventas/{vp['id']}/anular", metodo="POST")
    m.check("el pan sigue en 4", next(a for a in s.pedir("/api/articulos") if a["id"] == pan)["stock"], 4)

    print("\n=== 15. borrar una opcion con ventas y stock no rompe nada ===")
    m.check("borrada", s.pedir(f"/api/opciones/{coca}", metodo="DELETE").get("ok"), True)
    dia = s.pedir("/api/ventas/dia")
    linea = next(i for vv in dia["ventas"] if vv["id"] == v2["id"] for i in vv["items"])
    m.check("la venta sigue diciendo Coca lata", linea["opciones"][0]["nombre"], "Coca lata")

sys.exit(m.resumen())
