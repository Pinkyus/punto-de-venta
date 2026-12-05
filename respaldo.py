"""
Respaldo de la base del punto de venta.

Por que no es un simple copiar y pegar:

SQLite escribe en varios archivos a la vez (.db, .db-wal, .db-shm). Copiar
el .db mientras hay una venta en curso puede dejarte una copia rota, y lo
peor es que no te enteras hasta el dia que la necesitas. Aqui se usa la API
de respaldo de SQLite, que produce un archivo consistente aunque el sistema
este vendiendo en ese mismo momento.

Y cada copia se VERIFICA despues de hacerla: se abre, se revisa su
integridad y se comparan los totales contra el original. Un respaldo que
nunca se comprobo no es un respaldo, es una ilusion.

Uso:
    python respaldo.py            hace un respaldo ahora
    python respaldo.py estado     muestra los respaldos existentes
    python respaldo.py restaurar  vuelve atras desde una copia
"""

import os
import shutil
import sqlite3
import sys
import threading
import urllib.request
from datetime import datetime

import db
import wsp

# Cuantas copias conservar en cada destino
MANTENER_RECIENTES = 24     # las ultimas, sin importar el dia
MANTENER_DIAS = 30          # ademas, la ultima de cada uno de estos dias


def destinos():
    """Carpetas donde dejar las copias. Se omiten las que no existan."""
    # En pruebas, solo la carpeta temporal: los respaldos de verdad no se tocan.
    if db.en_pruebas():
        return [("local", os.path.join(db.CARPETA_DATOS, "respaldos"))]

    lista = []

    # Disco secundario: sobrevive a que se muera el disco del sistema
    if os.path.isdir("D:\\"):
        lista.append(("D:", os.path.join("D:\\", "Respaldos", "punto-de-venta")))

    # OneDrive: sobrevive a que se muera el PC entero
    one = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if one and os.path.isdir(one):
        lista.append(("OneDrive", os.path.join(one, "Respaldos", "punto-de-venta")))

    # Copia local, por si no hay ninguno de los anteriores
    lista.append(("local", os.path.join(db.CARPETA_DATOS, "respaldos")))
    return lista


def _snapshot(destino_tmp):
    """Copia consistente usando la API de respaldo de SQLite."""
    origen = sqlite3.connect(db.RUTA_DB)
    copia = sqlite3.connect(destino_tmp)
    try:
        origen.backup(copia)
    finally:
        copia.close()
        origen.close()


def _enmascarar_telefonos(ruta):
    """Los celulares de los clientes no viajan a los respaldos (D:, OneDrive):
    en la copia quedan enmascarados, con la misma regla que usa wsp."""
    con = sqlite3.connect(ruta)
    try:
        con.execute("PRAGMA secure_delete = ON")   # que el numero viejo no quede en paginas libres
        try:
            filas = con.execute("SELECT id, telefono FROM avisos").fetchall()
        except sqlite3.OperationalError:              # base vieja, sin tabla de avisos
            return
        for id_, telefono in filas:
            oculto = wsp.enmascarar(telefono)
            if oculto != telefono:
                con.execute("UPDATE avisos SET telefono = ? WHERE id = ?", (oculto, id_))
        con.commit()
    finally:
        con.close()


def _resumen(ruta):
    """Numeros con los que comprobar que la copia trae lo mismo que el original."""
    con = sqlite3.connect(ruta)
    try:
        integridad = con.execute("PRAGMA integrity_check").fetchone()[0]
        datos = {"integridad": integridad}
        for tabla in ("articulos", "ventas", "venta_items", "movimientos_stock"):
            try:
                datos[tabla] = con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
            except sqlite3.Error:
                datos[tabla] = None
        return datos
    finally:
        con.close()


def _limpiar(carpeta):
    """Borra copias viejas, conservando las recientes y una por dia."""
    if not os.path.isdir(carpeta):
        return 0

    copias = sorted(
        (f for f in os.listdir(carpeta) if f.startswith("pos-") and f.endswith(".db")),
        reverse=True,
    )
    conservar = set(copias[:MANTENER_RECIENTES])

    # La mas nueva de cada dia, hasta MANTENER_DIAS dias distintos
    dias = []
    for f in copias:
        dia = f[4:12]          # pos-YYYYMMDD-HHMMSS.db
        if dia not in dias:
            dias.append(dia)
            conservar.add(f)
        if len(dias) >= MANTENER_DIAS:
            break

    borradas = 0
    for f in copias:
        if f not in conservar:
            try:
                os.remove(os.path.join(carpeta, f))
                borradas += 1
            except OSError:
                pass
    return borradas


# El periodico, el boton "Respaldar ahora" y el del apagado pueden coincidir
# en el mismo segundo: compartirian el mismo .tmp y uno borraria el del otro.
_candado = threading.Lock()


def hacer_respaldo(verboso=True):
    """Hace, verifica y distribuye una copia. Devuelve un informe."""
    with _candado:
        return _hacer_respaldo(verboso)


def _hacer_respaldo(verboso):
    if not os.path.exists(db.RUTA_DB):
        informe = {"ok": False, "error": "No existe la base todavia", "destinos": []}
        if verboso:
            _imprimir(informe)
        return informe

    marca = datetime.now().strftime("%Y%m%d-%H%M%S")
    nombre = f"pos-{marca}.db"
    temporal = os.path.join(db.CARPETA_DATOS, f".tmp-{nombre}")

    informe = {"ok": False, "archivo": nombre, "cuando": db.ahora(), "destinos": []}

    try:
        # Lo esperado se mide ANTES de copiar: una venta que entre durante el
        # respaldo solo puede dejar la copia con mas, nunca con menos.
        esperado = _resumen(db.RUTA_DB)
        _snapshot(temporal)
        _enmascarar_telefonos(temporal)
        obtenido = _resumen(temporal)

        if obtenido["integridad"] != "ok":
            raise RuntimeError(f"La copia salio corrupta: {obtenido['integridad']}")

        # Las ventas solo crecen. Si la copia trae menos, algo salio mal.
        if obtenido["ventas"] is not None and esperado["ventas"] is not None:
            if obtenido["ventas"] < esperado["ventas"]:
                raise RuntimeError(
                    f"La copia tiene {obtenido['ventas']} ventas y el original "
                    f"{esperado['ventas']}"
                )

        informe["verificacion"] = obtenido

        for etiqueta, carpeta in destinos():
            try:
                os.makedirs(carpeta, exist_ok=True)
                shutil.copy2(temporal, os.path.join(carpeta, nombre))
                borradas = _limpiar(carpeta)
                informe["destinos"].append(
                    {"destino": etiqueta, "ruta": carpeta, "ok": True, "borradas": borradas}
                )
            except Exception as e:
                informe["destinos"].append(
                    {"destino": etiqueta, "ruta": carpeta, "ok": False, "error": str(e)}
                )

        informe["ok"] = any(d["ok"] for d in informe["destinos"])
        if not informe["ok"]:
            informe["error"] = "Ningun destino acepto la copia"

    except Exception as e:
        informe["error"] = str(e)
    finally:
        if os.path.exists(temporal):
            try:
                os.remove(temporal)
            except OSError:
                pass

    if verboso:
        _imprimir(informe)
    return informe


def _imprimir(informe):
    if informe["ok"]:
        v = informe.get("verificacion", {})
        print(f"Respaldo {informe['archivo']} - verificado "
              f"({v.get('ventas', '?')} ventas, {v.get('articulos', '?')} articulos)")
    else:
        print(f"FALLO: {informe.get('error')}")
    for d in informe["destinos"]:
        if d["ok"]:
            extra = f", {d['borradas']} viejas borradas" if d["borradas"] else ""
            print(f"   {d['destino']}: {d['ruta']}{extra}")
        else:
            print(f"   {d['destino']}: FALLO - {d['error']}")


def listar():
    """Respaldos existentes, del mas nuevo al mas viejo, por destino."""
    salida = []
    for etiqueta, carpeta in destinos():
        copias = []
        if os.path.isdir(carpeta):
            for f in sorted(os.listdir(carpeta), reverse=True):
                if f.startswith("pos-") and f.endswith(".db"):
                    ruta = os.path.join(carpeta, f)
                    st = os.stat(ruta)
                    copias.append({
                        "archivo": f,
                        "kb": round(st.st_size / 1024),
                        "cuando": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                    })
        salida.append({"destino": etiqueta, "ruta": carpeta, "copias": copias})
    return salida


def ultimo():
    """El respaldo mas reciente que exista en cualquier destino."""
    mejor = None
    for d in listar():
        if d["copias"]:
            c = d["copias"][0]
            if mejor is None or c["cuando"] > mejor["cuando"]:
                mejor = {"cuando": c["cuando"], "archivo": c["archivo"], "destino": d["destino"]}
    return mejor


def _servidor_vivo():
    puerto = os.environ.get("POS_PUERTO", 8000)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/salud", timeout=2):
            return True
    except Exception:
        return False


def restaurar(ruta_copia):
    """Reemplaza la base actual por una copia, guardando antes la que habia."""
    if not os.path.isfile(ruta_copia):
        raise FileNotFoundError(ruta_copia)

    # Con el servidor vivo, pisar la base bajo sus pies puede corromperla.
    if _servidor_vivo():
        raise RuntimeError("El punto de venta esta corriendo. Cierralo primero "
                           "(icono junto al reloj > Salir) y vuelve a restaurar.")

    estado = _resumen(ruta_copia)
    if estado["integridad"] != "ok":
        raise RuntimeError(f"Esa copia esta corrupta: {estado['integridad']}")

    # Nunca se pisa la base actual sin dejarla a un lado primero. Con la API
    # de respaldo, no copy2: tras una caida las ultimas ventas pueden estar
    # solo en el -wal, que se borra mas abajo.
    if os.path.exists(db.RUTA_DB):
        aparte = db.RUTA_DB + datetime.now().strftime(".antes-de-restaurar-%Y%m%d-%H%M%S")
        try:
            _snapshot(aparte)
        except sqlite3.Error:
            # Base danada: justo cuando mas se necesita restaurar. Se apartan
            # los archivos tal cual, y la restauracion sigue.
            for sufijo in ("", "-wal", "-shm"):
                if os.path.exists(db.RUTA_DB + sufijo):
                    shutil.copy2(db.RUTA_DB + sufijo, aparte + sufijo)
        print(f"La base que habia quedo guardada en:\n   {aparte}")

    for sufijo in ("-wal", "-shm"):
        resto = db.RUTA_DB + sufijo
        if os.path.exists(resto):
            os.remove(resto)

    shutil.copy2(ruta_copia, db.RUTA_DB)
    print(f"Restaurado desde {os.path.basename(ruta_copia)}")
    print(f"   {estado['ventas']} ventas, {estado['articulos']} articulos")


def _cli_restaurar():
    todos = []
    for d in listar():
        for c in d["copias"]:
            todos.append((c["cuando"], os.path.join(d["ruta"], c["archivo"]), d["destino"], c))
    todos.sort(reverse=True)

    if not todos:
        print("No hay respaldos para restaurar.")
        return

    print("\nRespaldos disponibles:\n")
    for i, (_, ruta, destino, c) in enumerate(todos[:20], 1):
        print(f"  {i:2}) {c['cuando']}   {c['kb']:>6} KB   [{destino}]")

    print("\nOJO: esto reemplaza la base actual. Lo que se haya vendido despues")
    print("de esa copia se pierde. La base actual se guarda a un lado por si acaso.\n")

    eleccion = input("Numero a restaurar (Enter para cancelar): ").strip()
    if not eleccion.isdigit():
        print("Cancelado.")
        return
    idx = int(eleccion) - 1
    if not 0 <= idx < len(todos[:20]):
        print("Fuera de rango.")
        return

    if input('Escribe RESTAURAR para confirmar: ').strip() != "RESTAURAR":
        print("Cancelado.")
        return

    restaurar(todos[idx][1])


if __name__ == "__main__":
    orden = sys.argv[1] if len(sys.argv) > 1 else "ahora"

    if orden == "estado":
        u = ultimo()
        print(f"\nBase: {db.RUTA_DB}")
        print(f"Ultimo respaldo: {u['cuando']} ({u['destino']})" if u else "Ultimo respaldo: ninguno")
        for d in listar():
            print(f"\n{d['destino']} - {d['ruta']}")
            if not d["copias"]:
                print("   (sin copias)")
            for c in d["copias"][:5]:
                print(f"   {c['cuando']}   {c['kb']:>6} KB   {c['archivo']}")
            if len(d["copias"]) > 5:
                print(f"   ... y {len(d['copias']) - 5} mas")
        print()

    elif orden == "restaurar":
        _cli_restaurar()

    else:
        hacer_respaldo()
