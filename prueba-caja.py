"""Turnos: apertura, ventas, movimientos, cierre e informe. Y el ciclo de pedidos.

Levanta su propio servidor con una base temporal: no toca la base real.
"""

import sys

from ayuda_prueba import Marcador, ServidorTemporal

m = Marcador()

with ServidorTemporal() as s:
    print(f"Servidor de pruebas en {s.base}\n")

    cafe = s.pedir("/api/articulos", {"nombre": "Cafe", "precio": 2000,
                                      "controla_stock": False, "requiere_preparacion": True})
    agua = s.pedir("/api/articulos", {"nombre": "Agua", "precio": 1000, "stock": 50,
                                      "controla_stock": True, "requiere_preparacion": False})
    C, A = cafe["id"], agua["id"]

    def vender(items, medio, **extra):
        d = {"items": [{"articulo_id": a, "cantidad": c} for a, c in items], "medio_pago": medio}
        d.update(extra)
        return s.pedir("/api/ventas", d)

    print("=== 1. sin turno abierto ===")
    m.check("no hay turno", s.pedir("/api/turnos/actual")["abierto"], False)
    m.check("no se puede anotar movimiento sin turno",
            s.pedir("/api/turnos/movimiento", {"tipo": "retiro", "monto": 100}).get("_codigo"), 400)

    print("\n=== 2. una venta sin turno lo abre sola, marcado como automatico ===")
    v0 = vender([(A, 1)], "efectivo")
    t = s.pedir("/api/turnos/actual")
    m.check("se abrio", t["abierto"], True)
    m.check("marcado automatico", t["turno"]["abierto_auto"], True)
    m.check("fondo cero", t["efectivo"]["fondo_inicial"], 0)
    m.check("la venta quedo dentro", t["ventas"]["cantidad"], 1)

    print("\n=== 3. corregir el fondo quita la marca de automatico ===")
    t = s.pedir("/api/turnos/actual/fondo", {"fondo_inicial": 20000}, metodo="PUT")
    m.check("fondo corregido", t["efectivo"]["fondo_inicial"], 20000)
    m.check("ya no es automatico", t["turno"]["abierto_auto"], False)
    m.check("no se puede abrir otro mientras este abierto",
            s.pedir("/api/turnos/abrir", {"fondo_inicial": 5000}).get("_codigo"), 400)

    print("\n=== 4. ventas, movimientos y anulacion dentro del turno ===")
    vender([(A, 2)], "efectivo")                     # +2000 efectivo
    vender([(C, 1), (A, 1)], "debito")               # 3000 debito, pedido 1
    v_anular = vender([(A, 3)], "efectivo")          # +3000 efectivo
    s.pedir("/api/turnos/movimiento", {"tipo": "retiro", "monto": 5000, "motivo": "Banco"})
    s.pedir("/api/turnos/movimiento", {"tipo": "ingreso", "monto": 1000, "motivo": "Sencillo"})
    s.pedir(f"/api/ventas/{v_anular['id']}/anular", metodo="POST")
    t = s.pedir("/api/turnos/actual")
    m.check("ventas completadas", t["ventas"]["cantidad"], 3)
    m.check("efectivo neto (1000+2000+3000-3000)", t["ventas"]["por_medio"]["efectivo"], 3000)
    m.check("debito", t["ventas"]["por_medio"]["debito"], 3000)
    m.check("esperado = 20000+3000+1000-5000", t["efectivo"]["esperado"], 19000)
    m.check("anuladas contadas", t["ventas"]["anuladas"]["cantidad"], 1)
    m.check("anuladas monto", t["ventas"]["anuladas"]["total"], 3000)

    print("\n=== 5. cerrar devuelve el informe ===")
    inf = s.pedir("/api/turnos/cerrar", {"efectivo_contado": 18500, "nota": "Faltan 500"})
    m.check("cerrado", inf["turno"]["abierto"], False)
    m.check("contado", inf["efectivo"]["contado"], 18500)
    m.check("sistema congelado", inf["efectivo"]["sistema_al_cerrar"], 19000)
    m.check("diferencia", inf["efectivo"]["diferencia"], -500)
    m.check("nota", inf["turno"]["nota"], "Faltan 500")
    m.check("ticket promedio (6000 neto / 3)", inf["ventas"]["ticket_promedio"], 2000)
    m.check("mas vendido es el agua", inf["mas_vendidos"][0]["nombre"], "Agua")
    m.check("unidades netas de agua (1+2+1+3-3)", inf["mas_vendidos"][0]["cantidad"], 4)
    m.check("movimientos en el informe", len(inf["movimientos"]), 2)
    m.check("detalle con todas las filas (4 ventas + 1 anulacion)", len(inf["detalle"]), 5)
    m.check("pedidos del turno", inf["pedidos"]["cantidad"], 1)
    m.check("neto+iva == total", inf["ventas"]["neto"] + inf["ventas"]["iva"], inf["ventas"]["total"])
    m.check("no se puede cerrar dos veces",
            s.pedir("/api/turnos/cerrar", {"efectivo_contado": 1}).get("_codigo"), 400)

    print("\n=== 6. segundo turno el mismo dia, independiente del primero ===")
    t2 = s.pedir("/api/turnos/abrir", {"fondo_inicial": 10000})
    m.check("abierto limpio", t2["ventas"]["cantidad"], 0)
    m.check("no arrastra efectivo del anterior", t2["efectivo"]["esperado"], 10000)
    vender([(C, 2)], "efectivo")
    t2 = s.pedir("/api/turnos/actual")
    m.check("solo sus ventas", t2["ventas"]["cantidad"], 1)
    m.check("esperado", t2["efectivo"]["esperado"], 14000)

    print("\n=== 7. anular hoy una venta del turno anterior afecta al turno actual ===")
    primera_del_t1 = v0["id"]
    s.pedir(f"/api/ventas/{primera_del_t1}/anular", metodo="POST")
    t2 = s.pedir("/api/turnos/actual")
    m.check("la devolucion sale de esta caja", t2["efectivo"]["esperado"], 13000)
    inf1 = s.pedir(f"/api/turnos/{inf['turno']['id']}/informe")
    m.check("el turno 1 no cambia su esperado", inf1["efectivo"]["esperado"], 19000)

    print("\n=== 8. historial y csv ===")
    inf2 = s.pedir("/api/turnos/cerrar", {"efectivo_contado": 13000})
    m.check("cuadro exacto", inf2["efectivo"]["diferencia"], 0)
    h = s.pedir("/api/turnos")
    m.check("dos turnos", len(h), 2)
    m.check("el mas nuevo primero", h[0]["turno"]["id"], inf2["turno"]["id"])
    m.check("con su diferencia", h[1]["diferencia"], -500)

    import urllib.request
    with urllib.request.urlopen(f"{s.base}/api/turnos/{inf['turno']['id']}/ventas.csv") as r:
        csv = r.read().decode("utf-8-sig")
        tipo = r.headers.get("Content-Type", "")
    m.afirmar("csv con cabecera", csv.startswith("venta;hora;pedido"))
    m.afirmar("csv con filas", csv.count("\n") >= 5, f"({csv.count(chr(10))} lineas)")
    m.afirmar("tipo csv", "text/csv" in tipo)

    print("\n=== 9. ciclo de pedidos ===")
    mixta = vender([(C, 2), (A, 1)], "efectivo")
    pedido = next(x for x in s.pedir("/api/pedidos")["pedidos"] if x["id"] == mixta["id"])
    m.check("estado inicial", pedido["estado"], "preparando")
    m.check("solo lo que se prepara", [i["nombre"] for i in pedido["items"]], ["Cafe"])
    m.check("listo", s.pedir(f"/api/pedidos/{mixta['id']}/listo", metodo="POST")["estado"], "listo")
    m.check("entregado",
            s.pedir(f"/api/pedidos/{mixta['id']}/entregado", metodo="POST")["estado"], "entregado")
    m.check("desaparece",
            any(x["id"] == mixta["id"] for x in s.pedir("/api/pedidos")["pedidos"]), False)
    s.pedir(f"/api/pedidos/{mixta['id']}/volver", metodo="POST")
    m.check("deshacer", next(x for x in s.pedir("/api/pedidos")["pedidos"]
                              if x["id"] == mixta["id"])["estado"], "preparando")

    print("\n=== 10. el informe mide el tiempo de preparacion ===")
    s.pedir(f"/api/pedidos/{mixta['id']}/listo", metodo="POST")
    t3 = s.pedir("/api/turnos/actual")
    m.afirmar("tiene promedio", t3["pedidos"]["minutos_promedio"] is not None,
              f"({t3['pedidos']['minutos_promedio']} min)")
    m.check("un pedido pendiente (listo sin entregar)", t3["pedidos"]["pendientes"], 1)

    print("\n=== 11. el csv no deja formulas sueltas y respeta los negativos ===")
    raro = s.pedir("/api/articulos", {"nombre": "=1+1", "precio": 700, "controla_stock": False})
    vr = vender([(raro["id"], 1)], "efectivo")
    s.pedir(f"/api/ventas/{vr['id']}/anular", metodo="POST")
    with urllib.request.urlopen(f"{s.base}/api/turnos/{t3['turno']['id']}/ventas.csv") as r:
        csv = r.read().decode("utf-8-sig")
    m.afirmar("el nombre va con ' delante", ";'=1+1;" in csv)
    m.afirmar("el negativo de la anulacion queda como numero", ";-700;" in csv and "'-700" not in csv)

sys.exit(m.resumen())
