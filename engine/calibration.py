# -*- coding: utf-8 -*-
"""
Calibración automática del n de Manning contra niveles observados.

Se buscan factores que multiplican el n de las secciones (cauce y planicies,
para todo el modelo o por tramo) de modo que el nivel calculado se acerque a
las observaciones:

* flujo permanente: marcas de crecida o niveles medidos  {tramo, RS, perfil, W.S.};
* flujo no permanente: hidrogramas de nivel medidos      {tramo, RS, [[t_h, W.S.]]}.

Se minimiza  Σ w·(WS_calc − WS_obs)²  con mínimos cuadrados acotados
(scipy.optimize.least_squares, región de confianza, factores en escala
logarítmica); sin SciPy se usa una búsqueda por coordenadas con sección áurea.
Los parámetros son pocos (2 por grupo), así que basta con unas decenas de
corridas: apto para un PC modesto.
"""
import copy
import math

import numpy as np

ZONES = {"both": "Cauce y planicies (2 factores por grupo)",
         "channel": "Solo el cauce",
         "overbank": "Solo las planicies",
         "single": "Un solo factor para todo el n"}
GROUPS = {"global": "Todo el modelo", "reach": "Por tramo"}


def default_calibration():
    return {"mode": "steady", "groups": "global", "zones": "both",
            "fmin": 0.5, "fmax": 2.0, "max_runs": 60, "observations": []}


# =========================================================================
#  Parámetros
# =========================================================================
def _base_n(project):
    """Copia de los n originales de cada sección."""
    out = {}
    for r in project.reaches:
        out[r.key] = [(x.n_l, x.n_c, x.n_r, copy.deepcopy(x.n_horiz)) for x in r.xs]
    return out


def param_layout(project, cal):
    """Lista de (grupo, zona) que corresponde a cada parámetro."""
    groups = ["*"] if cal.get("groups", "global") == "global" else \
        [r.key for r in project.reaches]
    z = cal.get("zones", "both")
    zones = {"both": ["ch", "ob"], "channel": ["ch"], "overbank": ["ob"],
             "single": ["all"]}[z]
    return [(g, zz) for g in groups for zz in zones]


def factors_dict(layout, x):
    """{grupo: (factor cauce, factor planicies)} a partir del vector x."""
    out = {}
    for (g, z), v in zip(layout, x):
        fc, fo = out.get(g, (1.0, 1.0))
        if z == "ch":
            fc = v
        elif z == "ob":
            fo = v
        else:
            fc = fo = v
        out[g] = (fc, fo)
    return out


def set_factors(project, base, factors):
    """Aplica los factores sobre los n originales ``base``."""
    for r in project.reaches:
        fc, fo = factors.get(r.key, factors.get("*", (1.0, 1.0)))
        for x, (nl, nc, nr, nh) in zip(r.xs, base[r.key]):
            x.n_l, x.n_c, x.n_r = nl * fo, nc * fc, nr * fo
            if nh:
                x.n_horiz = [[s, n * (fc if x.bank_l <= s < x.bank_r else fo)] for s, n in nh]
            else:
                x.n_horiz = nh
            x.prepare()


# =========================================================================
#  Niveles calculados en las observaciones
# =========================================================================
def _interp_rs(rs_list, values, rs):
    """Interpola linealmente en la RS (las RS decrecen hacia aguas abajo)."""
    a = np.asarray(rs_list, float)
    v = np.asarray(values, float)
    if rs > a[0] + 1e-6 or rs < a[-1] - 1e-6:
        return None
    return float(np.interp(-rs, -a, v))


def _check_obs(project, cal):
    errs = []
    obs = cal.get("observations") or []
    if not obs:
        errs.append("No hay observaciones.")
    for k, o in enumerate(obs):
        r = project.reach_by_key(o.get("reach"))
        if r is None or not r.xs:
            errs.append("Observación %d: el tramo no existe." % (k + 1))
            continue
        rs = float(o.get("rs", 0))
        if not (r.xs[-1].rs - 1e-6 <= rs <= r.xs[0].rs + 1e-6):
            errs.append("Observación %d: la RS %g está fuera del tramo %s."
                        % (k + 1, rs, r.label))
        if cal.get("mode", "steady") == "steady":
            if o.get("profile") not in project.profiles:
                errs.append("Observación %d: el perfil “%s” no existe."
                            % (k + 1, o.get("profile")))
            if o.get("ws") is None:
                errs.append("Observación %d: falta el nivel observado." % (k + 1))
        elif len(o.get("table") or []) < 2:
            errs.append("Observación %d: el hidrograma de nivel necesita al menos 2 filas."
                        % (k + 1))
    return errs


def simulate(project, cal):
    """Corre el modelo y devuelve (ok, lista de (obs, calc, peso, etiqueta))."""
    mode = cal.get("mode", "steady")
    if mode == "steady":
        ok, _ = project.compute()
    else:
        ok, _ = project.compute_unsteady()
    if not ok or not project.results:
        return False, []
    rows = []
    for o in cal["observations"]:
        r = project.reach_by_key(o["reach"])
        rs = float(o["rs"])
        w = float(o.get("weight", 1.0) or 1.0)
        rsl = [x.rs for x in r.xs]
        if mode == "steady":
            j = project.profiles.index(o["profile"])
            ws = [rec["ws"] for rec in project.results["data"][r.key][j]]
            rows.append((float(o["ws"]), _interp_rs(rsl, ws, rs), w,
                         "%s RS %g %s" % (r.label, rs, o["profile"])))
        else:
            U = project.results["unsteady"]
            t = np.asarray(U["times_h"], float)
            ser = np.asarray(U["series"][r.key]["ws"], float)       # [tiempo, sección]
            calc_t = np.array([_interp_rs(rsl, row, rs) for row in ser])
            tab = np.asarray(o["table"], float)
            inside = (tab[:, 0] >= t[0]) & (tab[:, 0] <= t[-1])
            wn = w / max(int(inside.sum()), 1)          # cada estación pesa lo mismo
            for th, zo in tab[inside]:
                rows.append((float(zo), float(np.interp(th, t, calc_t)), wn,
                             "%s RS %g t=%.2f h" % (r.label, rs, th)))
    return True, rows


def metrics(rows):
    if not rows:
        return {"rmse": None, "bias": None, "max_abs": None, "n": 0}
    e = np.array([c - o for o, c, _, _ in rows if c is not None])
    w = np.array([wt for o, c, wt, _ in rows if c is not None])
    if len(e) == 0:
        return {"rmse": None, "bias": None, "max_abs": None, "n": 0}
    return {"rmse": float(math.sqrt(np.sum(w * e * e) / np.sum(w))),
            "bias": float(np.sum(w * e) / np.sum(w)),
            "max_abs": float(np.max(np.abs(e))), "n": int(len(e))}


# =========================================================================
#  Calibración
# =========================================================================
class Cancelled(Exception):
    pass


class _Budget(Exception):
    pass


def calibrate(project, cal, log=None, cancel=None):
    """Calibra los factores de n. No modifica el proyecto (trabaja sobre una copia).
    Devuelve un dict con los factores, las métricas y la tabla observado/calculado."""
    say = log or (lambda s: None)
    errs = _check_obs(project, cal)
    if errs:
        raise ValueError("\n".join(errs))
    keep = project.results
    project.results = None
    try:
        work = copy.deepcopy(project)
    finally:
        project.results = keep
    if cal.get("mode", "steady") == "steady":
        work.plan["tol"] = min(float(work.plan.get("tol") or 0.003), 0.001)
    base = _base_n(work)
    layout = param_layout(work, cal)
    npar = len(layout)
    lo = math.log(max(float(cal.get("fmin", 0.5)), 0.05))
    hi = math.log(max(float(cal.get("fmax", 2.0)), math.exp(lo) * 1.01))
    max_runs = max(int(cal.get("max_runs", 60)), npar + 2)
    nobs = len(cal["observations"])
    if npar > nobs and cal.get("mode", "steady") == "steady":
        say("Aviso: hay %d parámetros y solo %d observaciones; el resultado no es único. "
            "Use “Un solo factor” o agregue observaciones." % (npar, nobs))
    state = {"runs": 0, "best": None, "history": []}
    PEN = 10.0 if work.units == "SI" else 33.0

    def residuals(y):
        if cancel and cancel():
            raise Cancelled()
        if state["runs"] >= max_runs + npar + 1:
            raise _Budget()
        x = np.exp(np.clip(np.asarray(y) - SHIFT, lo, hi))
        set_factors(work, base, factors_dict(layout, x))
        ok, rows = simulate(work, cal)
        state["runs"] += 1
        if not ok:
            say("  corrida %d: el modelo no convergió con estos factores" % state["runs"])
            return np.full(max(len(rows), 1) if rows else _nres(), PEN)
        res = np.array([(c - o) * math.sqrt(w) if c is not None else PEN
                        for o, c, w, _ in rows])
        m = metrics(rows)
        state["history"].append(m["rmse"])
        if state["best"] is None or m["rmse"] < state["best"][0]:
            state["best"] = (m["rmse"], x.copy(), rows)
        say("  corrida %d: RMSE %.4f  factores %s" % (
            state["runs"], m["rmse"], ", ".join("%.3f" % v for v in x)))
        return res

    def _nres():
        if cal.get("mode", "steady") == "steady":
            return nobs
        return sum(len(o["table"]) for o in cal["observations"])

    # situación inicial (factores = 1)
    say("Corrida inicial con los n actuales...")
    set_factors(work, base, factors_dict(layout, np.ones(npar)))
    ok, rows0 = simulate(work, cal)
    if not ok:
        raise ValueError("El modelo no se pudo calcular con los n actuales; revise el "
                         "proyecto antes de calibrar.")
    m0 = metrics(rows0)
    say("RMSE inicial: %.4f (sesgo %+.4f)" % (m0["rmse"], m0["bias"]))
    # variable u = 1 + ln(factor): SciPy usa un paso relativo a u, y en u = 0 sería nulo
    SHIFT = 1.0
    y0 = np.full(npar, SHIFT)
    method = "SciPy least_squares (región de confianza)"
    try:
        try:
            from scipy.optimize import least_squares
        except Exception:
            least_squares = None
        if least_squares is not None:
            least_squares(residuals, y0, bounds=(np.full(npar, lo + SHIFT),
                                                 np.full(npar, hi + SHIFT)),
                          diff_step=0.03, x_scale=0.3, method="trf",
                          ftol=1e-5, xtol=1e-4, gtol=1e-6, max_nfev=max_runs)
        else:
            method = "búsqueda por coordenadas (sección áurea)"
            _coordinate_search(residuals, y0, lo + SHIFT, hi + SHIFT, max_runs)
    except Cancelled:
        say("Calibración detenida por el usuario.")
    except _Budget:
        say("Se alcanzó el número máximo de corridas.")
    if state["best"] is None:
        raise ValueError("No se pudo evaluar ningún juego de factores.")
    rmse, xb, rowsb = state["best"]
    fac = factors_dict(layout, xb)
    mb = metrics(rowsb)
    table = [{"label": lab, "obs": o, "before": c0, "after": c1}
             for (o, c0, _, lab), (_, c1, _, _) in zip(rows0, rowsb)]
    # rango de n resultante por grupo
    set_factors(work, base, fac)
    nrange = {}
    for r in work.reaches:
        ch = [x.n_c for x in r.xs]
        ob = [v for x in r.xs for v in (x.n_l, x.n_r)]
        nrange[r.key] = (min(ch), max(ch), min(ob), max(ob))
    say("Mejor RMSE: %.4f (sesgo %+.4f, error máx. %.4f) en %d corridas."
        % (mb["rmse"], mb["bias"], mb["max_abs"], state["runs"]))
    hit = [g for g, (fc, fo) in fac.items()
           if min(fc, fo) <= math.exp(lo) * 1.01 or max(fc, fo) >= math.exp(hi) * 0.99]
    if hit:
        say("Aviso: algún factor quedó en el límite permitido; revise las observaciones, los "
            "caudales o amplíe los límites.")
    return {"factors": fac, "layout": layout, "before": m0, "after": mb, "table": table,
            "runs": state["runs"], "history": state["history"], "method": method,
            "n_range": nrange, "at_bounds": bool(hit), "mode": cal.get("mode", "steady")}


def _coordinate_search(fun, y, lo, hi, max_runs):
    """Búsqueda por coordenadas con sección áurea (sin SciPy)."""
    g = (math.sqrt(5) - 1) / 2
    y = np.array(y, float)

    def f(v):
        r = fun(v)
        return float(np.sum(r * r))
    for _ in range(3):
        for i in range(len(y)):
            a, b = lo, hi
            c, d = b - g * (b - a), a + g * (b - a)
            yc, yd = y.copy(), y.copy()
            yc[i], yd[i] = c, d
            fc, fd = f(yc), f(yd)
            for _ in range(10):
                if fc < fd:
                    b, d, fd = d, c, fc
                    c = b - g * (b - a)
                    yc = y.copy()
                    yc[i] = c
                    fc = f(yc)
                else:
                    a, c, fc = c, d, fd
                    d = a + g * (b - a)
                    yd = y.copy()
                    yd[i] = d
                    fd = f(yd)
            y[i] = c if fc < fd else d
    return y


def apply_factors(project, factors, decimals=4):
    """Aplica en forma definitiva los factores calibrados al proyecto."""
    base = _base_n(project)
    set_factors(project, base, factors)
    for r in project.reaches:
        for x in r.xs:
            x.n_l, x.n_c, x.n_r = (round(x.n_l, decimals), round(x.n_c, decimals),
                                   round(x.n_r, decimals))
            if x.n_horiz:
                x.n_horiz = [[s, round(n, decimals)] for s, n in x.n_horiz]
            x.prepare()
    project.results = None
    project.modified = True
