# -*- coding: utf-8 -*-
"""Arma el ZIP del plugin para el repositorio oficial de QGIS (plugins.qgis.org).

Uso (desde la raíz del repositorio):
    python scripts/build_zip.py

Crea dist/QMachine_Water-<versión>.zip con una sola carpeta raíz (QMachine_Water/) que
contiene solo los archivos versionados en git del plugin: sin manuales, pruebas, código
antiguo, __pycache__ ni binarios.
"""
import configparser
import os
import subprocess
import sys
import zipfile

PACKAGE = "QMachine_Water"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INCLUDE_FILES = {"__init__.py", "qmachine_water.py", "metadata.txt", "LICENSE",
                 "README.md", "icon.svg"}
INCLUDE_DIRS = ("engine/", "gis/", "gui/", "icons/")
MAX_MB = 20


def tracked_files():
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [f for f in out.decode("utf-8").split("\0") if f]


def main():
    meta = configparser.ConfigParser(interpolation=None)
    meta.read(os.path.join(ROOT, "metadata.txt"), encoding="utf-8")
    g = meta["general"]
    for key in ("name", "description", "about", "version", "author", "email",
                "qgisMinimumVersion", "repository", "tracker"):
        if not g.get(key, "").strip():
            sys.exit("metadata.txt: falta el campo obligatorio '%s'" % key)

    files = sorted(f for f in tracked_files()
                   if (f in INCLUDE_FILES or f.startswith(INCLUDE_DIRS))
                   and not f.endswith((".pyc", ".pyo")) and "__pycache__" not in f)
    missing = INCLUDE_FILES - set(files)
    if missing:
        sys.exit("Faltan en git: %s" % ", ".join(sorted(missing)))

    dist = os.path.join(ROOT, "dist")
    os.makedirs(dist, exist_ok=True)
    out = os.path.join(dist, "%s-%s.zip" % (PACKAGE, g["version"]))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(os.path.join(ROOT, f), "%s/%s" % (PACKAGE, f))

    mb = os.path.getsize(out) / 1e6
    print("%s  (%d archivos, %.2f MB)" % (out, len(files), mb))
    if mb > MAX_MB:
        sys.exit("El ZIP supera %d MB" % MAX_MB)


if __name__ == "__main__":
    main()
