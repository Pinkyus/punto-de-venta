"""Vigilante del punto de venta: lo mantiene andando, sin ventana.

Arranca el servidor escondido, lo mira cada pocos segundos y, si se cae o
deja de contestar, lo levanta de nuevo. Deja un icono junto al reloj para
saber que esta vivo, abrir las pantallas, reiniciarlo o cerrarlo.

Se lanza con iniciar-oculto.cmd, o solo al encender el PC si esta marcado
"Iniciar con Windows" en el menu del icono (ver arranque.py).

Registro de lo que hace: vigilante.log, en la carpeta de datos. Lo que
imprime el servidor queda en servidor.log, al lado.
"""

import ctypes
import json
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime

import arranque
import db

RAIZ = os.path.dirname(os.path.abspath(__file__))
PUERTO = int(os.environ.get("POS_PUERTO", 8000))
URL = f"http://127.0.0.1:{PUERTO}"          # para vigilar
URL_NAVEGADOR = f"http://localhost:{PUERTO}"  # para abrir las pantallas
CARPETA_DATOS = db.CARPETA_DATOS
REGISTRO = os.path.join(CARPETA_DATOS, "vigilante.log")
REGISTRO_SERVIDOR = os.path.join(CARPETA_DATOS, "servidor.log")

CREATE_NO_WINDOW = 0x08000000
MUTEX_UNICO = r"Local\PuntoDeVenta.Vigilante"   # un solo vigilante por sesion
EVENTO_SALIR = r"Local\PuntoDeVenta.Salir"      # "python vigilante.py salir" lo enciende

# El servidor se lanza con python.exe (no pythonw) para que lo que imprime
# llegue a servidor.log; la ventana la esconde CREATE_NO_WINDOW.
_python = os.path.join(os.path.dirname(sys.executable), "python.exe")
PYTHON = _python if os.path.exists(_python) else sys.executable

log = logging.getLogger("vigilante")


def _preparar_registro():
    os.makedirs(CARPETA_DATOS, exist_ok=True)
    formato = logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S")
    archivo = logging.handlers.RotatingFileHandler(
        REGISTRO, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    archivo.setFormatter(formato)
    log.addHandler(archivo)
    if sys.stderr is not None:            # con consola (pruebas), tambien ahi
        consola = logging.StreamHandler()
        consola.setFormatter(formato)
        log.addHandler(consola)
    log.setLevel(logging.INFO)


# =================================================================== vigilante

class Vigilante:
    """Mira el servidor y lo levanta cuando hace falta. No sabe nada del icono.

    Estados: arrancando, funcionando, externo (lo inicio otra ventana y
    contesta, asi que no hay que hacer nada), reiniciando, detenido.
    """

    ESPERA_MINIMA = 2     # segundos hasta el primer reintento tras una caida
    ESPERA_MAXIMA = 60    # si se sigue cayendo, no insistir mas seguido que esto
    ESTABLE = 60          # tras este rato sano se olvida la racha de caidas

    def __init__(self, intervalo=5, gracia=30, fallos_para_reiniciar=3, al_cambiar=None):
        self.intervalo = intervalo                    # cada cuanto se mira
        self.gracia = gracia                          # segundos que se le dan para arrancar
        self.fallos_para_reiniciar = fallos_para_reiniciar
        self.al_cambiar = al_cambiar or (lambda estado, detalle: None)

        self.estado = "detenido"
        self.detalle = ""
        self.proceso = None
        self.caidas = 0            # veces que se cerro solo o se colgo
        self.desde = None          # desde cuando esta sano

        self._racha = 0            # caidas seguidas sin un rato estable en medio
        self._fallos = 0           # comprobaciones seguidas sin respuesta
        self._espera = self.ESPERA_MINIMA
        self._proximo_intento = 0
        self._arrancado_en = 0
        self._parar = threading.Event()
        self._despertar = threading.Event()
        self._candado = threading.Lock()
        self._hilo = None

    # ------------------------------------------------------------ ciclo

    def iniciar(self):
        self._hilo = threading.Thread(target=self._ciclo, name="vigilante", daemon=True)
        self._hilo.start()

    def _ciclo(self):
        while not self._parar.is_set():
            try:
                self._vuelta()
            except Exception:
                log.exception("fallo inesperado del vigilante")
            self._despertar.wait(self.intervalo)
            self._despertar.clear()

    def _vuelta(self):
        with self._candado:
            if self.proceso is not None:
                codigo = self.proceso.poll()
                if codigo is not None:
                    self._murio(codigo)
                elif self._sano():
                    self._fallos = 0
                    if self.estado != "funcionando":
                        self.desde = datetime.now()
                        if self._racha:
                            log.info("el servidor volvio a contestar")
                        self._cambiar("funcionando", f"desde las {self.desde:%H:%M}")
                    elif self._racha and time.monotonic() - self._arrancado_en > self.ESTABLE:
                        self._racha = 0
                        self._espera = self.ESPERA_MINIMA
                elif time.monotonic() - self._arrancado_en > self.gracia:
                    self._fallos += 1
                    log.warning("el servidor no contesta (%d de %d)",
                                self._fallos, self.fallos_para_reiniciar)
                    if self._fallos >= self.fallos_para_reiniciar:
                        log.error("el servidor esta colgado: lo cierro a la fuerza para levantarlo")
                        self._matar()
                        self.caidas += 1
                        self._programar_reintento("no contestaba")

            if self.proceso is None and not self._parar.is_set():
                if self._sano():
                    if self.estado != "externo":
                        self._cambiar("externo", "lo inicio otra ventana")
                elif time.monotonic() >= self._proximo_intento:
                    self._lanzar()

    # ------------------------------------------------------------ acciones

    def _lanzar(self):
        self._rotar_registro_servidor()
        entorno = dict(os.environ, POS_OCULTO="1", PYTHONUNBUFFERED="1", PYTHONUTF8="1")
        salida = open(REGISTRO_SERVIDOR, "ab")
        try:
            self.proceso = subprocess.Popen(
                [PYTHON, os.path.join(RAIZ, "app.py")], cwd=RAIZ, env=entorno,
                stdin=subprocess.DEVNULL, stdout=salida, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        finally:
            salida.close()          # el hijo ya tiene su propia copia
        self._arrancado_en = time.monotonic()
        self._fallos = 0
        log.info("servidor lanzado (pid %d) en %s", self.proceso.pid, URL_NAVEGADOR)
        self._cambiar("arrancando", "")

    def _murio(self, codigo):
        self.proceso = None
        self.caidas += 1
        log.error("el servidor se cerro solo (codigo %s)", codigo)
        self._copiar_cola_servidor()
        self._programar_reintento(f"se cerro con codigo {codigo}")

    def _programar_reintento(self, motivo):
        self._racha += 1
        self._proximo_intento = time.monotonic() + self._espera
        log.info("reintento en %d s", self._espera)
        self._cambiar("reiniciando", f"{motivo}; reintento en {self._espera} s")
        self._espera = min(self._espera * 2, self.ESPERA_MAXIMA)

    def _sano(self):
        try:
            with urllib.request.urlopen(URL + "/api/salud", timeout=4) as r:
                return json.loads(r.read().decode()).get("ok") is True
        except Exception:
            return False

    def _pedir_apagado(self):
        req = urllib.request.Request(URL + "/api/apagar", method="POST")
        with urllib.request.urlopen(req, timeout=3) as r:
            r.read()

    def _apagar(self, motivo):
        """Le pide al servidor que cierre (asi respalda) y solo si no hace caso, lo mata."""
        p = self.proceso
        if p is None:
            return
        if p.poll() is not None:
            self.proceso = None
            return
        log.info("cerrando el servidor: %s", motivo)
        try:
            self._pedir_apagado()
        except Exception as e:
            log.warning("no acepto la orden de cerrar (%s); lo cierro a la fuerza", e)
        try:
            p.wait(timeout=10)
            log.info("el servidor cerro ordenadamente")
        except subprocess.TimeoutExpired:
            log.warning("no cerro a tiempo; lo cierro a la fuerza")
            self._matar()
        self.proceso = None

    def _matar(self):
        p = self.proceso
        if p is None:
            return
        try:
            p.terminate()
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
        except Exception:
            pass
        self.proceso = None

    def reiniciar(self):
        """Lo pide el usuario desde el icono: cierra ordenado y vuelve a lanzar."""
        with self._candado:
            log.info("reinicio pedido desde el icono")
            if self.proceso is None and self._sano():
                # Lo inicio otra ventana: se le pide que cierre y lo toma el vigilante
                try:
                    self._pedir_apagado()
                    for _ in range(40):
                        if not self._sano():
                            break
                        time.sleep(0.25)
                    log.info("el servidor de otra ventana cerro; lo tomo el vigilante")
                except Exception as e:
                    log.warning("el servidor de otra ventana no acepto cerrar (%s)", e)
            else:
                self._apagar("reinicio pedido")
            self._espera = self.ESPERA_MINIMA
            self._proximo_intento = 0
            self._cambiar("reiniciando", "reinicio pedido")
        self._despertar.set()

    def detener(self):
        """Termina el vigilante y cierra el servidor que el lanzo."""
        self._parar.set()
        self._despertar.set()
        if self._hilo is not None and self._hilo is not threading.current_thread():
            self._hilo.join(timeout=30)
        with self._candado:
            self._apagar("salida del vigilante")
            self._cambiar("detenido", "")

    # ------------------------------------------------------------ apoyo

    def _cambiar(self, estado, detalle):
        cambio = (estado, detalle) != (self.estado, self.detalle)
        self.estado, self.detalle = estado, detalle
        if cambio:
            log.info("estado: %s%s", estado, f" ({detalle})" if detalle else "")
            try:
                self.al_cambiar(estado, detalle)
            except Exception:
                log.exception("fallo avisando del cambio de estado")

    def _rotar_registro_servidor(self):
        try:
            if os.path.getsize(REGISTRO_SERVIDOR) > 2_000_000:
                os.replace(REGISTRO_SERVIDOR, REGISTRO_SERVIDOR + ".1")
        except OSError:
            pass

    def _copiar_cola_servidor(self, lineas=25):
        """Las ultimas lineas del servidor, al registro del vigilante: si se
        cayo, ahi esta el por que, sin tener que abrir dos archivos."""
        try:
            with open(REGISTRO_SERVIDOR, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 6000))
                cola = f.read().decode("utf-8", "replace").splitlines()[-lineas:]
        except OSError:
            return
        if cola:
            log.info("ultimas lineas del servidor:\n" + "\n".join("    | " + l for l in cola))


# ===================================================================== bandeja

def _aviso(texto, pregunta=False):
    """Un cuadro de dialogo normal de Windows. Devuelve True si dijo que si.

    Se llama SIEMPRE fuera del hilo del icono (ver _salir): un cuadro modal
    dentro del bucle de mensajes de la bandeja se queda pegado.
    """
    MB_YESNO, MB_ICONWARNING, MB_ICONINFORMATION = 0x4, 0x30, 0x40
    MB_SETFOREGROUND, MB_TOPMOST, IDYES = 0x10000, 0x40000, 6
    # Permitir traer el cuadro al frente aunque haya pasado el plazo de foco.
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
    except Exception:
        pass
    banderas = MB_SETFOREGROUND | MB_TOPMOST
    banderas |= (MB_YESNO | MB_ICONWARNING) if pregunta else MB_ICONINFORMATION
    return ctypes.windll.user32.MessageBoxW(None, texto, "Punto de venta", banderas) == IDYES


def _icono(color):
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((2, 2, 62, 62), fill=color)
    try:
        d.text((32, 31), "$", fill="white", font=ImageFont.load_default(size=44), anchor="mm")
    except Exception:
        d.rectangle((24, 16, 40, 48), fill="white")
    return im


class Bandeja:
    """El icono junto al reloj. Traduce el estado del vigilante a color y menu."""

    COLORES = {
        "funcionando": (46, 158, 91),
        "externo": (46, 158, 91),
        "arrancando": (222, 160, 30),
        "reiniciando": (222, 160, 30),
        "detenido": (130, 130, 130),
    }

    def __init__(self, vigilante):
        import pystray
        self.vigilante = vigilante
        vigilante.al_cambiar = self._al_cambiar
        self._avisado_caida = False
        M, SEP = pystray.MenuItem, pystray.Menu.SEPARATOR
        self.icono = pystray.Icon(
            "punto-de-venta", _icono(self.COLORES["detenido"]), "Punto de venta",
            menu=pystray.Menu(
                M(lambda item: self._texto_estado(), None, enabled=False),
                SEP,
                M("Abrir la caja", lambda: self._abrir("/"), default=True),
                M("Pantalla de pedidos", lambda: self._abrir("/pedidos")),
                M("Turno", lambda: self._abrir("/turno")),
                M("Artículos", lambda: self._abrir("/articulos")),
                M("WhatsApp", lambda: self._abrir("/whatsapp")),
                SEP,
                M("Reiniciar el servidor", self._reiniciar),
                M("Ver registro", lambda: os.startfile(REGISTRO)),
                M("Abrir carpeta de datos", lambda: os.startfile(CARPETA_DATOS)),
                SEP,
                M("Iniciar con Windows", self._alternar_arranque,
                  checked=lambda item: arranque.instalado()),
                SEP,
                M("Salir", self._salir),
            ),
        )

    def correr(self):
        self.icono.run(setup=self._listo)

    def _listo(self, icono):
        icono.visible = True
        threading.Thread(target=self._esperar_orden_de_salida, daemon=True).start()
        self.vigilante.iniciar()

    def _esperar_orden_de_salida(self):
        """Para cerrarlo sin el icono: python vigilante.py salir"""
        k = ctypes.windll.kernel32
        evento = k.CreateEventW(None, True, False, EVENTO_SALIR)
        k.WaitForSingleObject(evento, 0xFFFFFFFF)
        log.info("salida pedida desde fuera")
        self._apagar_y_cerrar()

    # ------------------------------------------------------------ estado

    def _texto_estado(self):
        v = self.vigilante
        if v.estado == "funcionando":
            return f"Funcionando {v.detalle}"
        if v.estado == "externo":
            return "Funcionando (lo inició otra ventana)"
        if v.estado == "arrancando":
            return "Arrancando…"
        if v.estado == "reiniciando":
            return f"Reiniciando: {v.detalle}"
        return "Detenido"

    def _al_cambiar(self, estado, detalle):
        texto = self._texto_estado()
        self.icono.icon = _icono(self.COLORES.get(estado, self.COLORES["detenido"]))
        self.icono.title = f"Punto de venta · {texto}"[:120]
        self.icono.update_menu()
        if estado == "reiniciando" and detalle != "reinicio pedido" and not self._avisado_caida:
            self._avisado_caida = True
            self._notificar("El servidor se cerró solo. Lo estoy levantando de nuevo.")
        elif estado == "funcionando" and self._avisado_caida:
            self._avisado_caida = False
            self._notificar("El servidor volvió. La caja sigue funcionando.")

    def _notificar(self, texto):
        try:
            self.icono.notify(texto, "Punto de venta")
        except Exception:
            log.exception("no se pudo mostrar el aviso")

    # ------------------------------------------------------------ acciones

    def _abrir(self, ruta):
        webbrowser.open(URL_NAVEGADOR + ruta)

    def _reiniciar(self):
        # Cerrar ordenado tarda unos segundos: fuera del hilo del icono
        threading.Thread(target=self.vigilante.reiniciar, daemon=True).start()

    def _alternar_arranque(self):
        try:
            if arranque.instalado():
                arranque.quitar()
                log.info("arranque con Windows quitado")
            else:
                log.info("arranque con Windows instalado: %s", arranque.instalar())
        except Exception as e:
            log.exception("no se pudo cambiar el arranque con Windows")
            # El cuadro va fuera del hilo del icono; si no, se queda pegado.
            threading.Thread(
                target=lambda: _aviso(f"No se pudo cambiar el arranque con Windows:\n{e}"),
                daemon=True).start()
        self.icono.update_menu()

    def _salir(self):
        # Todo en un hilo aparte: preguntar con un cuadro DENTRO del hilo del
        # icono lo deja pegado (el menu todavia se esta cerrando y se pelean
        # por el mismo bucle de mensajes). Asi el menu se cierra primero y el
        # cuadro responde normal.
        threading.Thread(target=self._confirmar_y_salir, daemon=True).start()

    def _confirmar_y_salir(self):
        if self.vigilante.estado in ("funcionando", "arrancando", "reiniciando"):
            seguir = _aviso(
                "Si sales, la caja deja de funcionar hasta que la vuelvas a abrir\n"
                "(o hasta encender el PC de nuevo, si está marcado \"Iniciar con Windows\").\n\n"
                "¿Salir de todas formas?", pregunta=True)
            if not seguir:
                return
        self._apagar_y_cerrar()

    def _apagar_y_cerrar(self):
        self.vigilante.detener()
        self.icono.stop()


# ======================================================================== main

_mutex = None


def _ya_esta_corriendo():
    """Un solo vigilante por sesion: un segundo doble clic no abre otro."""
    global _mutex
    k = ctypes.windll.kernel32
    _mutex = k.CreateMutexW(None, False, MUTEX_UNICO)
    return k.GetLastError() == 183       # ERROR_ALREADY_EXISTS


def _hay_vigilante():
    """Mira si hay uno corriendo, sin quedarse con el mutex (a diferencia de arriba)."""
    k = ctypes.windll.kernel32
    h = k.OpenMutexW(0x00100000, False, MUTEX_UNICO)   # SYNCHRONIZE
    if not h:
        return False
    k.CloseHandle(h)
    return True


def _pedir_salida():
    """Le avisa al vigilante que esta corriendo que cierre todo. True si habia uno."""
    k = ctypes.windll.kernel32
    evento = k.OpenEventW(0x0002, False, EVENTO_SALIR)   # EVENT_MODIFY_STATE
    if not evento:
        return False
    k.SetEvent(evento)
    k.CloseHandle(evento)
    return True


def _asegurar_bandeja():
    try:
        import pystray  # noqa: F401
        return True
    except ImportError:
        pass
    log.info("falta pystray: instalando")
    try:
        subprocess.run(
            [PYTHON, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
             "pystray", "pillow"],
            capture_output=True, timeout=600, creationflags=CREATE_NO_WINDOW)
        import importlib
        importlib.invalidate_caches()
        import pystray  # noqa: F401
        log.info("pystray instalado")
        return True
    except Exception as e:
        log.error("no se pudo instalar pystray: %s", e)
        _aviso("Falta un componente (pystray) y no se pudo instalar solo.\n\n"
               "Abre una consola y ejecuta:\n"
               f"  \"{PYTHON}\" -m pip install pystray pillow\n\n"
               "y vuelve a abrir el punto de venta.")
        return False


def main():
    _preparar_registro()
    if _ya_esta_corriendo():
        _aviso("El punto de venta ya está funcionando.\n"
               "Busca el icono verde con el $ junto al reloj.")
        return 0
    if not _asegurar_bandeja():
        return 1
    log.info("=== vigilante iniciado (pid %d) ===", os.getpid())
    try:
        Bandeja(Vigilante()).correr()
    except Exception:
        log.exception("el vigilante se cayo")
        raise
    finally:
        log.info("=== vigilante terminado ===")
    return 0


if __name__ == "__main__":
    orden = sys.argv[1] if len(sys.argv) > 1 else ""
    if orden == "salir":
        if _pedir_salida():
            print("Cerrando el punto de venta...")
            for _ in range(80):
                if not _hay_vigilante():
                    break
                time.sleep(0.25)
            print("Cerrado." if not _hay_vigilante() else "Sigue abierto; revisa vigilante.log")
        else:
            print("No habia ningun vigilante corriendo.")
        sys.exit(0)
    if orden:
        print("Uso: python vigilante.py            (arranca, mejor con iniciar-oculto.cmd)")
        print("     python vigilante.py salir      (cierra el que este corriendo)")
        sys.exit(1)
    sys.exit(main())
