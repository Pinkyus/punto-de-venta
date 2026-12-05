"""Servidor de pruebas con base temporal.

Las pruebas nunca deben tocar la base real: si alguien las corre un martes
por la tarde, no puede aparecer un "Cafe de prueba" entre las ventas del dia,
ni mucho menos borrarse algo. Aqui se levanta un servidor aparte, con su
propia base en una carpeta temporal que se borra al terminar.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

RAIZ = os.path.dirname(os.path.abspath(__file__))


def _puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServidorTemporal:
    def __init__(self):
        self.carpeta = None
        self.proceso = None
        self.base = None

    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="pos-prueba-")
        puerto = _puerto_libre()
        self.base = f"http://127.0.0.1:{puerto}"

        self.entorno = dict(os.environ)
        self.entorno["POS_DB"] = os.path.join(self.carpeta, "pos.db")
        self.entorno["POS_PUERTO"] = str(puerto)
        return self._lanzar()

    def reiniciar(self, **extra):
        """Apaga y vuelve a levantar el servidor sobre la misma base (con mas variables)."""
        self._apagar()
        self.entorno.update(extra)
        return self._lanzar()

    def _lanzar(self):
        self.proceso = subprocess.Popen(
            [sys.executable, os.path.join(RAIZ, "app.py")],
            cwd=RAIZ, env=self.entorno,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        for _ in range(120):
            try:
                urllib.request.urlopen(self.base + "/api/articulos", timeout=1).read()
                return self
            except Exception:
                if self.proceso.poll() is not None:
                    raise RuntimeError("El servidor de pruebas murio al arrancar")
                time.sleep(0.25)
        raise RuntimeError("El servidor de pruebas no respondio a tiempo")

    def _apagar(self):
        if self.proceso:
            self.proceso.terminate()
            try:
                self.proceso.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proceso.kill()

    def __exit__(self, *_):
        self._apagar()
        if self.carpeta and os.path.isdir(self.carpeta):
            shutil.rmtree(self.carpeta, ignore_errors=True)
        return False

    def pedir(self, ruta, datos=None, metodo=None):
        cuerpo = json.dumps(datos).encode() if datos is not None else None
        req = urllib.request.Request(
            self.base + ruta, data=cuerpo,
            method=metodo or ("POST" if datos else "GET"),
        )
        if cuerpo:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            detalle = e.read().decode()
            try:
                detalle = json.loads(detalle).get("error")
            except Exception:
                pass
            return {"_error": detalle, "_codigo": e.code}


class Marcador:
    """Lleva la cuenta de lo que pasa y lo que falla."""

    def __init__(self):
        self.fallos = []

    def check(self, etiqueta, obtenido, esperado):
        ok = obtenido == esperado
        print(f"  [{'OK ' if ok else 'MAL'}] {etiqueta}: {obtenido}"
              + ("" if ok else f"  (esperaba {esperado})"))
        if not ok:
            self.fallos.append(etiqueta)

    def afirmar(self, etiqueta, condicion, detalle=""):
        print(f"  [{'OK ' if condicion else 'MAL'}] {etiqueta}"
              + (f" {detalle}" if detalle else ""))
        if not condicion:
            self.fallos.append(etiqueta)

    def resumen(self):
        print()
        if self.fallos:
            print(f"FALLARON {len(self.fallos)}: " + ", ".join(self.fallos))
            return 1
        print("Todo correcto.")
        return 0
