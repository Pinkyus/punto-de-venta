"""Arranque con Windows: un acceso directo en la carpeta Inicio del usuario.

El acceso directo lanza pythonw.exe (sin ventana) con vigilante.py. Al ser
un archivo normal en la carpeta Inicio, Windows lo muestra en
Configuracion > Aplicaciones > Inicio, y se puede quitar desde ahi, desde
el menu del icono junto al reloj, o con:  python arranque.py quitar
"""

import os
import subprocess
import sys

RAIZ = os.path.dirname(os.path.abspath(__file__))
NOMBRE = "Punto de venta.lnk"
CREATE_NO_WINDOW = 0x08000000


def carpeta_inicio():
    forzada = os.environ.get("POS_CARPETA_INICIO")   # solo para pruebas
    if forzada:
        return forzada
    return os.path.join(os.environ["APPDATA"], "Microsoft", "Windows",
                        "Start Menu", "Programs", "Startup")


def ruta_acceso():
    return os.path.join(carpeta_inicio(), NOMBRE)


def pythonw():
    """El python sin consola, al lado del que esta corriendo."""
    candidato = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return candidato if os.path.exists(candidato) else sys.executable


def instalado():
    return os.path.exists(ruta_acceso())


def _ps(texto):
    # Dentro de comillas simples de PowerShell solo hay que doblar la comilla simple
    return texto.replace("'", "''")


def _powershell(guion):
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", guion],
        capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW,
    )
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"powershell devolvio {r.returncode}")
    return r.stdout


def instalar():
    os.makedirs(carpeta_inicio(), exist_ok=True)
    _powershell(f"""
$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{_ps(ruta_acceso())}')
$s.TargetPath = '{_ps(pythonw())}'
$s.Arguments = '"{_ps(os.path.join(RAIZ, "vigilante.py"))}"'
$s.WorkingDirectory = '{_ps(RAIZ)}'
$s.Description = 'Punto de venta: arranca escondido y deja un icono junto al reloj'
$s.Save()
""")
    return ruta_acceso()


def quitar():
    if instalado():
        os.remove(ruta_acceso())


def leer():
    """A donde apunta el acceso directo (para comprobarlo)."""
    if not instalado():
        return None
    salida = _powershell(f"""
$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{_ps(ruta_acceso())}')
Write-Output $s.TargetPath
Write-Output $s.Arguments
Write-Output $s.WorkingDirectory
""")
    lineas = salida.splitlines()
    return {"destino": lineas[0], "argumentos": lineas[1], "carpeta": lineas[2]}


if __name__ == "__main__":
    orden = sys.argv[1] if len(sys.argv) > 1 else "estado"
    if orden == "instalar":
        print("Acceso directo creado en:", instalar())
    elif orden == "quitar":
        quitar()
        print("Arranque con Windows quitado.")
    elif orden == "estado":
        if instalado():
            print("Arranca con Windows:", ruta_acceso())
            for k, v in leer().items():
                print(f"  {k}: {v}")
        else:
            print("No arranca con Windows.")
    else:
        print("Uso: python arranque.py instalar | quitar | estado")
        sys.exit(1)
