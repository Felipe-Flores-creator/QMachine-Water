# -*- coding: utf-8 -*-
"""
Funciones de alto nivel para usar QMachine-Water desde Python, sin ventanas: en la
consola de Python de QGIS, en un script o en la línea de comandos
(``python -m QMachine_Water.engine.cli``). Solo usa NumPy (y SciPy si está), así que
también corre fuera de QGIS.

Ejemplo (consola de Python de QGIS)::

    from QMachine_Water.engine import scripting as qr
    p = qr.load(r"C:/proyectos/mi_rio.qras")
    qr.run_steady(p)
    filas = qr.results_table(p, profile="Q100")
    qr.export_csv(filas, r"C:/proyectos/resultados.csv")
    # ¿cuánto sube el agua en la RS 975 si el caudal crece un 20 % o el n un 10 %?
    for f in qr.sweep(p, "flow_factor", [1.0, 1.2], rs=975):
        print(f["value"], f["profile"], f["ws"])
"""
import copy
import csv

import numpy as np

from .project import Project
from . import calibration as _cal

COLUMNS = [("reach", "Tramo"), ("rs", "RS"), ("profile", "Perfil"), ("q", "Q total"),
           ("min_ch_el", "Fondo"), ("ws", "W.S."), ("crit_ws", "Crítico"), ("eg", "E.G."),
           ("eg_slope", "Pendiente E.G."), ("vel", "Vel. cauce"), ("flow_area", "Área"),
           ("top_width", "Ancho superficial"), ("froude", "Froude"),
           ("max_depth", "Profundidad máx.")]


def current_project():
    """Proyecto abierto en la ventana principal de QMachine-Water (solo dentro de QGIS)."""
    try:
        from qgis.utils import plugins
    except ImportError:
        raise ValueError("current_project() solo funciona dentro de QGIS.")
    pkg = __name__.split(".")[0]        # carpeta del plugin (QMachine_Water, Q_RAS...)
    plug = plugins.get(pkg)
    main = getattr(plug, "main", None)
    if main is not None and hasattr(main, "project"):
        return main.project
    raise ValueError("Abra primero la ventana principal de QMachine-Water.")


def load(path):
    """Abre un proyecto .qras."""
    return Project.load(path)


def save(project, path=None):
    project.save(path)


def run_steady(project, log=None):
    """Flujo permanente. Devuelve True si terminó sin errores."""
    ok, _ = project.compute(log)
    return ok


def run_unsteady(project, log=None, progress=None):
    """Flujo no permanente. Devuelve True si terminó sin errores."""
    ok, _ = project.compute_unsteady(log, progress)
    return ok


def set_fluid(project, kind="water", **options):
    """Tipo de fluido del flujo no permanente: "water" (Manning), "bingham"
    (barro, FLO-2D: material, cv, K o tau_y/eta con material="manual") o
    "voellmy" (detritos, RAMMS: mu, xi). bulk=True multiplica los hidrogramas de
    agua por 1/(1 − Cv). Devuelve el dict guardado en project.unsteady."""
    from . import debris as _deb
    rh = dict(_deb.default_rheology(), **(project.unsteady.get("rheology") or {}))
    rh.update(options, type=kind)
    errs = _deb.validate(rh)
    if errs:
        raise ValueError(" ".join(errs))
    project.unsteady["rheology"] = rh
    return rh


def debris_table(project, reach=None):
    """Filas (dict) con profundidad, velocidad, h·v, presión de impacto máximas y
    espesor final por sección del último flujo de detritos calculado."""
    d = (project.results or {}).get("debris")
    if not d:
        raise ValueError("No hay resultados de flujo de detritos: elija un fluido con "
                         "set_fluid y ejecute run_unsteady.")
    rows = []
    for r in project.reaches:
        if reach is not None and r is not _reach(project, reach):
            continue
        x = d["reaches"][r.key]
        for i, rs in enumerate(x["rs"]):
            rows.append({"reach": r.label, "rs": rs, "h_max": x["h_max"][i],
                         "v_max": x["v_max"][i], "hv_max": x["hv_max"][i],
                         "p_max_kpa": x["p_max_kpa"][i], "h_end": x["h_end"][i]})
    return rows


def run_sediment(project, log=None, progress=None, apply_bed=False, **options):
    """Transporte de sedimentos con lecho móvil. ``options`` actualiza
    project.sediment (method, gradation, inflow, series, ...). Con apply_bed=True
    el lecho final queda en la geometría. Devuelve los resultados (dict)."""
    from . import sediment as _sed
    project.sediment.update(options)
    ok, msgs = project.compute_sediment(log, progress)
    if not ok:
        raise ValueError("; ".join(str(m) for m in msgs) or "No se pudo calcular.")
    if apply_bed:
        _sed.apply_final_bed(project, project.sed_results)
    return project.sed_results


def sediment_table(project, t_index=-1):
    """Filas (dict) con el lecho inicial, final, cambio, Qs y D50 superficial en
    cada sección, en la salida t_index (por defecto la última)."""
    from . import sediment as _sed
    if not project.sed_results:
        raise ValueError("El proyecto no tiene resultados de sedimentos: ejecute "
                         "run_sediment.")
    return _sed.results_rows(project, project.sed_results, t_index)


def messages(project):
    return [str(m) for m in (project.results or {}).get("messages", [])]


def results_table(project, profile=None, reach=None):
    """Lista de dicts (una fila por sección y perfil) con los resultados principales."""
    res = project.results
    if not res:
        raise ValueError("El proyecto no tiene resultados: ejecute run_steady o run_unsteady.")
    rows = []
    for r in project.reaches:
        if reach not in (None, r.key, r.label, r.reach):
            continue
        for j, prof in enumerate(res["profiles"]):
            if profile not in (None, prof):
                continue
            for rec in res["data"].get(r.key, [[]] * (j + 1))[j]:
                rows.append({"reach": r.label, "rs": rec["rs"], "profile": prof,
                             "q": rec.get("q_total"), "min_ch_el": rec.get("min_ch_el"),
                             "ws": rec.get("ws"), "crit_ws": rec.get("crit_ws"),
                             "eg": rec.get("eg"), "eg_slope": rec.get("eg_slope"),
                             "vel": rec.get("vel_chnl"), "flow_area": rec.get("flow_area"),
                             "top_width": rec.get("top_width"),
                             "froude": rec.get("froude_chl"),
                             "max_depth": rec.get("max_depth")})
    return rows


def hydrograph(project, reach, rs):
    """(tiempos_h, caudales, niveles) del flujo no permanente en la sección más cercana."""
    U = (project.results or {}).get("unsteady")
    if not U:
        raise ValueError("No hay resultados de flujo no permanente.")
    r = _reach(project, reach)
    s = U["series"][r.key]
    i = int(np.argmin(np.abs(np.asarray(s["rs"]) - float(rs))))
    q = [row[i] for row in s["q"]]
    z = [row[i] for row in s["ws"]]
    return list(U["times_h"]), q, z


def export_csv(rows, path, sep=";", decimals=4):
    """Escribe filas (lista de dicts) en un CSV que Excel abre directo (UTF-8 con BOM)."""
    if not rows:
        raise ValueError("No hay filas para exportar.")
    keys = list(rows[0].keys())
    heads = dict(COLUMNS)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=sep)
        w.writerow([heads.get(k, k) for k in keys])
        for row in rows:
            w.writerow([("%.*f" % (decimals, v)).replace(".", ",") if sep == ";" and
                        isinstance(v, float) else
                        ("%.*f" % (decimals, v) if isinstance(v, float) else v)
                        for v in (row[k] for k in keys)])
    return path


# ------------------------------------------------------------------ escenarios
def _reach(project, reach):
    if reach is None:
        if len(project.reaches) != 1:
            raise ValueError("El proyecto tiene varios tramos: indique cuál.")
        return project.reaches[0]
    for r in project.reaches:
        if reach in (r.key, r.label, r.reach, r.river):
            return r
    raise ValueError("No existe el tramo %s." % reach)


def scale_flows(project, factor):
    """Multiplica todos los caudales (permanentes, hidrogramas y laterales)."""
    for lst in project.flows.values():
        for ch in lst:
            ch["q"] = [None if v is None else v * factor for v in ch["q"]]
    U = project.unsteady
    for bc in U.get("bcs", {}).values():
        for side in ("up", "dn"):
            b = bc.get(side)
            if b and b.get("type") == "flow_hydrograph":
                b["table"] = [[t, q * factor] for t, q in b.get("table") or []]
    for lt in U.get("lateral", []):
        lt["table"] = [[t, q * factor] for t, q in lt.get("table") or []]


def set_n_factor(project, channel=1.0, overbank=None, reach=None):
    """Multiplica el n del cauce (y de las planicies) en todo el modelo o en un tramo."""
    base = _cal._base_n(project)
    fo = channel if overbank is None else overbank
    if reach is None:
        fac = {"*": (channel, fo)}
    else:
        fac = {r.key: (1.0, 1.0) for r in project.reaches}
        fac[_reach(project, reach).key] = (channel, fo)
    _cal.set_factors(project, base, fac)
    project.results = None


def sweep(project, param, values, rs=None, reach=None, unsteady=False, log=None):
    """Corre el modelo para cada valor de ``param`` (sin tocar el proyecto original).

    param: "flow_factor" (multiplica los caudales), "n_factor" (multiplica todo el n),
           "n_channel" (solo el cauce), "n_overbank" (solo las planicies), o una función
           f(proyecto, valor) que modifica la copia.
    Devuelve filas de results_table con la columna "value"; con ``rs`` solo esa sección
    (en flujo no permanente, el perfil «Máximo»)."""
    out = []
    keep = project.results
    project.results = None
    try:
        base = copy.deepcopy(project)
    finally:
        project.results = keep
    for v in values:
        p = copy.deepcopy(base)
        if callable(param):
            param(p, v)
        elif param == "flow_factor":
            scale_flows(p, v)
        elif param == "n_factor":
            set_n_factor(p, v, v)
        elif param == "n_channel":
            set_n_factor(p, v, 1.0)
        elif param == "n_overbank":
            set_n_factor(p, 1.0, v)
        else:
            raise ValueError("Parámetro desconocido: %s" % param)
        ok = run_unsteady(p, log) if unsteady else run_steady(p, log)
        if not ok:
            out.append({"value": v, "ok": False})
            continue
        rows = results_table(p, profile=None, reach=reach)
        if unsteady:
            rows = [x for x in rows if x["profile"] == p.results["profiles"][0]]
        if rs is not None:
            r = _reach(p, reach)
            near = min((x.rs for x in r.xs), key=lambda a: abs(a - float(rs)))
            rows = [x for x in rows if abs(x["rs"] - near) < 1e-6 and x["reach"] == r.label]
        for x in rows:
            x["value"] = v
            out.append(x)
    return out


# ------------------------------------------------------------------ calibración
def read_observations_csv(path, project):
    """Lee observaciones de un CSV (separador ; o ,) con columnas:
    tramo (opcional si hay uno solo), rs, perfil, ws (o nivel) y peso (opcional)."""
    with open(path, encoding="utf-8-sig") as fh:
        txt = fh.read()
    sep = ";" if txt.count(";") >= txt.count(",") else ","
    rd = csv.DictReader(txt.splitlines(), delimiter=sep)
    obs = []

    def col(row, *names):
        for n in names:
            for k in row:
                if k and k.strip().lower() == n:
                    return (row[k] or "").strip()
        return ""

    def num(t):
        return float(t.replace(",", ".")) if sep == ";" else float(t)
    for row in rd:
        rs = col(row, "rs", "river station")
        ws = col(row, "ws", "w.s.", "nivel", "cota")
        if not rs or not ws:
            continue
        r = _reach(project, col(row, "tramo", "reach") or None)
        o = {"reach": r.key, "rs": num(rs), "profile": col(row, "perfil", "profile"),
             "ws": num(ws)}
        wt = col(row, "peso", "weight")
        if wt:
            o["weight"] = num(wt)
        obs.append(o)
    if not obs:
        raise ValueError("El CSV no tiene observaciones (columnas rs, perfil, ws).")
    return obs


def calibrate(project, observations, apply=False, log=None, **options):
    """Calibra el n contra observaciones. Opciones: mode ("steady"/"unsteady"),
    groups ("global"/"reach"), zones ("both"/"channel"/"overbank"/"single"),
    fmin, fmax, max_runs. Con apply=True deja los n calibrados en el proyecto."""
    cal = _cal.default_calibration()
    cal.update(options)
    cal["observations"] = observations
    res = _cal.calibrate(project, cal, log)
    if apply:
        _cal.apply_factors(project, res["factors"])
    return res
