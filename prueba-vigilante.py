"""El vigilante levanta el servidor, lo reinicia si se cae y cierra ordenado.

Corre el vigilante dentro de este proceso (sin icono), con una base y un
puerto temporales: no toca la base real ni la carpeta Inicio de Windows.
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

_TMP = tempfile.mkdtemp(prefix="pos-prueba-vigilante-")
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    _PUERTO = _s.getsockname()[1]
os.environ["POS_DB"] = os.path.join(_TMP, "pos.db")
os.environ["POS_PUERTO"] = str(_PUERTO)
os.environ["POS_CARPETA_INICIO"] = os.path.join(_TMP, "inicio")

import arranque            # noqa: E402
import vigilante           # noqa: E402
from ayuda_prueba import Marcador  # noqa: E402

m = Marcador()
RAIZ = os.path.dirname(os.path.abspath(__file__))
URL = f"http://127.0.0.1:{_PUERTO}"
RESPALDOS = os.path.join(_TMP, "respaldos")


def esperar(condicion, segundos, etiqueta):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.2)
    print(f"  (se acabo la espera de {segundos}s para: {etiqueta})")
    return False


def salud():
    try:
        with urllib.request.urlopen(URL + "/api/salud", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def respaldos():
    # Los respaldos se llaman por segundo: dos en el mismo segundo se pisan.
    # Antes de contar, se deja pasar uno para que el siguiente tenga nombre propio.
    time.sleep(1.05)
    return len(os.listdir(RESPALDOS)) if os.path.isdir(RESPALDOS) else 0


vigilante._preparar_registro()
cambios = []
v = vigilante.Vigilante(intervalo=0.5, gracia=4, fallos_para_reiniciar=3,
                        al_cambiar=lambda e, d: cambios.append(e))
v.iniciar()

print("=== 1. levanta el servidor y lo declara funcionando ===")
m.afirmar("llega a funcionando", esperar(lambda: v.estado == "funcionando", 30, "arranque"))
m.afirmar("el servidor contesta", salud())
pid1 = v.proceso.pid if v.proceso else None
m.afirmar("hay un proceso hijo", pid1 is not None, f"(pid {pid1})")
m.check("paso por arrancando", "arrancando" in cambios, True)
m.afirmar("existe servidor.log", os.path.exists(vigilante.REGISTRO_SERVIDOR))

print("\n=== 2. si el servidor muere, lo levanta de nuevo ===")
subprocess.run(["taskkill", "/F", "/PID", str(pid1)], capture_output=True)
m.afirmar("nota la caida", esperar(lambda: v.estado == "reiniciando", 10, "caida"))
m.afirmar("vuelve a funcionar",
          esperar(lambda: v.estado == "funcionando" and v.proceso and v.proceso.pid != pid1,
                  30, "reinicio"))
m.check("caidas contadas", v.caidas, 1)
m.afirmar("el servidor contesta otra vez", salud())
pid2 = v.proceso.pid

print("\n=== 3. si esta vivo pero no contesta, lo mata y lo levanta ===")
v._sano = lambda: False           # simula un servidor colgado
m.afirmar("lo da por colgado", esperar(lambda: v.estado == "reiniciando", 15, "colgado"))
del v._sano                       # vuelve a mirar de verdad
m.afirmar("proceso anterior muerto",
          esperar(lambda: subprocess.run(["tasklist", "/FI", f"PID eq {pid2}"],
                                         capture_output=True, text=True).stdout.find(str(pid2)) < 0,
                  10, "muerte del colgado"))
m.afirmar("vuelve a funcionar",
          esperar(lambda: v.estado == "funcionando" and v.proceso.pid != pid2, 40, "reinicio 2"))
m.check("caidas contadas", v.caidas, 2)
m.afirmar("la espera crece entre caidas", v._espera > vigilante.Vigilante.ESPERA_MINIMA,
          f"(proxima espera {v._espera} s)")

print("\n=== 4. reiniciar a mano cierra ordenado (con respaldo) y vuelve ===")
antes = respaldos()
pid3 = v.proceso.pid
v.reiniciar()                     # vuelve cuando el servidor ya cerro
m.check("hubo respaldo al cerrar", respaldos(), antes + 1)
m.afirmar("vuelve a funcionar con otro proceso",
          esperar(lambda: v.estado == "funcionando" and v.proceso.pid != pid3, 40, "reinicio manual"))
m.check("un reinicio pedido no cuenta como caida", v.caidas, 2)

print("\n=== 5. apagar solo se acepta desde este equipo ===")
ip = None
try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
except Exception:
    pass
if ip and not ip.startswith("127."):
    try:
        req = urllib.request.Request(f"http://{ip}:{_PUERTO}/api/apagar", method="POST")
        urllib.request.urlopen(req, timeout=3).read()
        m.afirmar("rechaza apagar desde la red", False, "(lo acepto)")
    except urllib.error.HTTPError as e:
        m.check("rechaza apagar desde la red", e.code, 403)
    except Exception as e:
        print(f"  (no se pudo probar por la red: {e})")
    m.afirmar("sigue vivo", salud())
else:
    print("  (sin direccion de red; se salta)")

print("\n=== 6. segundo servidor en el mismo puerto: avisa y se va ===")
r = subprocess.run([sys.executable, os.path.join(RAIZ, "app.py")], cwd=RAIZ,
                   capture_output=True, text=True, timeout=30)
m.check("sale con codigo 2", r.returncode, 2)
m.afirmar("explica que ya hay uno", "Ya hay un punto de venta" in r.stdout)

print("\n=== 7. al detener el vigilante, el servidor cierra ordenado ===")
antes = respaldos()
hijo = v.proceso
v.detener()
m.check("estado detenido", v.estado, "detenido")
m.afirmar("el hijo termino", hijo.poll() is not None)
m.check("con codigo 0 (no lo mataron)", hijo.returncode, 0)
m.afirmar("dejo respaldo final", respaldos() == antes + 1, f"({antes} -> {respaldos()})")
m.check("ya no contesta", salud(), False)

print("\n=== 8. si otra ventana ya tiene el servidor, el vigilante no lanza otro ===")
externo = subprocess.Popen([sys.executable, os.path.join(RAIZ, "app.py")], cwd=RAIZ,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
m.afirmar("servidor externo arriba", esperar(salud, 30, "externo"))
v2 = vigilante.Vigilante(intervalo=0.5, gracia=4)
v2.iniciar()
m.afirmar("lo reconoce como externo", esperar(lambda: v2.estado == "externo", 10, "externo"))
time.sleep(2)
m.check("no lanzo un hijo propio", v2.proceso, None)

print("\n=== 9. cuando el externo se va, el vigilante toma el relevo ===")
externo.terminate()
externo.wait(timeout=10)
m.afirmar("lanza el suyo", esperar(lambda: v2.estado == "funcionando", 40, "relevo"))
m.afirmar("con proceso propio", v2.proceso is not None)
v2.detener()
m.check("cierra bien", v2.proceso, None)

print("\n=== 10. el registro cuenta lo que paso ===")
with open(vigilante.REGISTRO, encoding="utf-8") as f:
    registro = f.read()
m.afirmar("anota la caida", "se cerro solo" in registro)
m.afirmar("anota al colgado", "colgado" in registro)
m.afirmar("copia la cola del servidor", "ultimas lineas del servidor" in registro)
m.afirmar("anota el reinicio pedido", "reinicio pedido" in registro)
m.afirmar("anota el cierre ordenado", "cerro ordenadamente" in registro)

print("\n=== 11. arranque con Windows (en una carpeta Inicio de mentira) ===")
m.check("no instalado al principio", arranque.instalado(), False)
ruta = arranque.instalar()
m.afirmar("crea el acceso directo", os.path.exists(ruta), f"({ruta})")
datos = arranque.leer()
m.afirmar("apunta a pythonw", datos["destino"].lower().endswith("pythonw.exe"), f"({datos['destino']})")
m.afirmar("con vigilante.py", "vigilante.py" in datos["argumentos"], f"({datos['argumentos']})")
m.check("desde la carpeta del programa", os.path.normcase(datos["carpeta"]), os.path.normcase(RAIZ))
arranque.instalar()
m.check("instalar dos veces deja uno solo", len(os.listdir(arranque.carpeta_inicio())), 1)
arranque.quitar()
m.check("quitar lo borra", arranque.instalado(), False)

print("\n=== limpieza ===")
shutil.rmtree(_TMP, ignore_errors=True)
print(f"  carpeta temporal borrada: {_TMP}")

sys.exit(m.resumen())
