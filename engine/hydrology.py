# -*- coding: utf-8 -*-
"""
Hidrología lluvia–caudal (equivalente simplificado a un modelo de cuenca de
HEC-HMS) para generar los hidrogramas del flujo no permanente.

Cada subcuenca transforma una tormenta en un hidrograma:

    lluvia → pérdidas (infiltración) → lluvia efectiva → hidrograma unitario
           → escorrentía directa  + caudal base  = caudal total

Tormenta (hietograma)
---------------------
* "table": tabla [[t_fin_h, lluvia_mm_del_intervalo], ...].
* "scs2":  distribución SCS tipo II de 24 h (TR-55) escalada a la lluvia total.
* "idf":   bloques alternos con una curva IDF  i = a / (d + b)^c  [mm/h, d en min],
           con el bloque mayor en la fracción ``peak`` de la duración.

Pérdidas
--------
* "scs":   número de curva:  S = 25400/CN − 254 [mm], Ia = λ·S,
           Pe = (P − Ia)² / (P − Ia + S)  (lluvia acumulada P).
* "ga":    Green-Ampt con encharcamiento (Chow, Maidment y Mays, 1988, §5.4):
           f = Ks·(1 + ψ·Δθ/F); en un paso con encharcamiento
           F₂ − F₁ − ψΔθ·ln((F₂ + ψΔθ)/(F₁ + ψΔθ)) = Ks·Δt.
* "ic":    pérdida inicial + tasa constante.
Una fracción impermeable aporta toda su lluvia.

Transformación: hidrograma unitario adimensional del SCS (NEH-630, cap. 16),
    t_lag = 0,6·Tc,  Tp = Δt/2 + t_lag,  qp = 0,208·A/Tp  (m³/s por mm, A en km²);
las ordenadas se ajustan para que el volumen sea exactamente A·1 mm.

Caudal base: ninguno, constante o recesión  Qb = Q0·k^(t/24 h).

Todo se calcula en SI (km², mm, m³/s); en unidades US se convierten mi², in y
pies³/s a la entrada y a la salida.
"""
import math

import numpy as np

KM2_PER_MI2 = 2.589988
MM_PER_IN = 25.4
CFS_PER_CMS = 35.314667

# SCS tipo II, 24 h (TR-55): hora -> fracción acumulada
SCS_TYPE2 = [(0, 0.000), (1, 0.011), (2, 0.022), (3, 0.034), (4, 0.048), (5, 0.063),
             (6, 0.080), (7, 0.098), (8, 0.120), (8.5, 0.133), (9, 0.147), (9.5, 0.163),
             (10, 0.181), (10.5, 0.204), (11, 0.235), (11.5, 0.283), (11.75, 0.357),
             (12, 0.663), (12.5, 0.735), (13, 0.772), (13.5, 0.799), (14, 0.820),
             (15, 0.854), (16, 0.880), (17, 0.903), (18, 0.922), (19, 0.938), (20, 0.952),
             (21, 0.964), (22, 0.976), (23, 0.988), (24, 1.000)]

# Hidrograma unitario adimensional del SCS: t/Tp -> q/qp
SCS_UH = [(0.0, 0.000), (0.1, 0.030), (0.2, 0.100), (0.3, 0.190), (0.4, 0.310), (0.5, 0.470),
          (0.6, 0.660), (0.7, 0.820), (0.8, 0.930), (0.9, 0.990), (1.0, 1.000), (1.1, 0.990),
          (1.2, 0.930), (1.3, 0.860), (1.4, 0.780), (1.5, 0.680), (1.6, 0.560), (1.7, 0.460),
          (1.8, 0.390), (1.9, 0.330), (2.0, 0.280), (2.2, 0.207), (2.4, 0.147), (2.6, 0.107),
          (2.8, 0.077), (3.0, 0.055), (3.2, 0.040), (3.4, 0.029), (3.6, 0.021), (3.8, 0.015),
          (4.0, 0.011), (4.5, 0.005), (5.0, 0.000)]

STORM_METHODS = {"table": "Tabla (lluvia por intervalo)",
                 "scs2": "SCS tipo II, 24 h (lluvia total)",
                 "idf": "Bloques alternos desde una curva IDF"}
LOSS_METHODS = {"scs": "Número de curva SCS (CN)",
                "ga": "Green-Ampt",
                "ic": "Inicial y constante"}
BASE_METHODS = {"none": "Sin caudal base",
                "constant": "Constante",
                "recession": "Recesión exponencial"}
# Green-Ampt (Rawls, Brakensiek y Miller, 1983): Ks mm/h, ψ mm, porosidad efectiva
GA_SOILS = {
    "Arena": (117.8, 49.5, 0.417), "Arena franca": (29.9, 61.3, 0.401),
    "Franco arenoso": (10.9, 110.1, 0.412), "Franco": (3.4, 88.9, 0.434),
    "Franco limoso": (6.5, 166.8, 0.486), "Franco arcillo arenoso": (1.5, 218.5, 0.330),
    "Franco arcilloso": (1.0, 208.8, 0.309), "Franco arcillo limoso": (1.0, 273.0, 0.432),
    "Arcilla arenosa": (0.6, 239.0, 0.321), "Arcilla limosa": (0.5, 292.2, 0.423),
    "Arcilla": (0.3, 316.3, 0.385),
}


def default_hydrology():
    return {"dt_min": 10.0, "duration_h": 24.0,
            "storm": {"method": "scs2", "total": 80.0, "duration_h": 24.0,
                      "a": 1000.0, "b": 10.0, "c": 0.75, "peak": 0.5, "table": []},
            "basins": []}


def default_basin(name="Subcuenca 1"):
    return {"name": name, "area": 10.0, "impervious": 0.0,
            "loss": {"method": "scs", "cn": 75.0, "lambda": 0.2,
                     "ks": 3.4, "psi": 88.9, "dtheta": 0.3, "ia": 10.0, "rate": 2.0},
            "tc_h": 2.0,
            "base": {"method": "constant", "q0": 0.0, "k": 0.9},
            "target": {"kind": "none", "reach": None, "rs": None}}


# =========================================================================
#  Tormenta
# =========================================================================
def _cum_from_table(table):
    """[[t_fin, mm]] (incrementos) -> (t, P acumulada) empezando en t = 0."""
    t, c = [0.0], [0.0]
    for row in sorted(table or [], key=lambda r: r[0]):
        if row[0] <= t[-1]:
            continue
        t.append(float(row[0]))
        c.append(c[-1] + max(float(row[1]), 0.0))
    return np.array(t), np.array(c)


def idf_intensity(d_min, a, b, c):
    return a / (d_min + b) ** c


def storm_cumulative(storm, units="SI"):
    """Curva de lluvia acumulada (t_h, P_mm) de la tormenta."""
    m = storm.get("method", "scs2")
    f = MM_PER_IN if units == "US" else 1.0
    if m == "table":
        t, c = _cum_from_table(storm.get("table"))
        return t, c * f
    if m == "scs2":
        D = float(storm.get("duration_h") or 24.0)
        P = float(storm.get("total") or 0.0) * f
        t = np.array([h for h, _ in SCS_TYPE2]) * D / 24.0
        return t, np.array([v for _, v in SCS_TYPE2]) * P
    if m == "idf":
        D = float(storm.get("duration_h") or 24.0)
        dt = float(storm.get("block_min") or 10.0)
        n = max(int(round(D * 60.0 / dt)), 1)
        a, b, c = float(storm["a"]), float(storm["b"]), float(storm["c"])
        depth = np.array([idf_intensity(k * dt, a, b, c) * k * dt / 60.0
                          for k in range(1, n + 1)]) * f
        inc = np.diff(np.concatenate([[0.0], depth]))          # de mayor a menor
        pk = min(max(float(storm.get("peak", 0.5)), 0.0), 1.0)
        ip = min(int(pk * n), n - 1)
        blocks = np.zeros(n)
        order = [ip]
        lo, hi = ip - 1, ip + 1
        while len(order) < n:          # alterna a la derecha y a la izquierda
            if hi < n:
                order.append(hi)
                hi += 1
            if lo >= 0 and len(order) < n:
                order.append(lo)
                lo -= 1
        for k, j in enumerate(order):
            blocks[j] = inc[k]
        t = np.arange(n + 1) * dt / 60.0
        return t, np.concatenate([[0.0], np.cumsum(blocks)])
    raise ValueError("Método de tormenta desconocido: %s" % m)


def hyetograph(storm, dt_h, n, units="SI"):
    """Lluvia (mm) en cada uno de los n pasos de dt_h horas."""
    t, c = storm_cumulative(storm, units)
    tt = np.arange(n + 1) * dt_h
    return np.diff(np.interp(tt, t, c, right=c[-1] if len(c) else 0.0))


# =========================================================================
#  Pérdidas
# =========================================================================
def losses_scs(rain, cn, lam=0.2):
    cn = min(max(float(cn), 1.0), 100.0)
    S = 25400.0 / cn - 254.0
    Ia = lam * S
    P = np.cumsum(rain)
    Pe = np.where(P > Ia, (P - Ia) ** 2 / np.maximum(P - Ia + S, 1e-12), 0.0)
    return np.diff(np.concatenate([[0.0], Pe]))


def losses_ga(rain, dt_h, ks, psi, dtheta):
    """Lluvia efectiva con Green-Ampt (paso a paso, con encharcamiento)."""
    sd = max(psi * dtheta, 1e-9)
    F = 1e-6
    out = np.zeros_like(rain)
    for k, p in enumerate(rain):
        if p <= 0:
            continue
        # capacidad al inicio del paso: si la lluvia no la supera, todo infiltra
        if p / dt_h <= ks * (1.0 + sd / F):
            # comprobar que al final del paso tampoco se encharca
            F2 = F + p
            if p / dt_h <= ks * (1.0 + sd / F2):
                F = F2
                continue
        # paso encharcado: F₂ de la ecuación implícita (Newton)
        F2 = F + ks * dt_h
        for _ in range(50):
            g = F2 - F - sd * math.log((F2 + sd) / (F + sd)) - ks * dt_h
            dg = 1.0 - sd / (F2 + sd)
            F2n = max(F2 - g / max(dg, 1e-12), F + 1e-12)
            if abs(F2n - F2) < 1e-10:
                F2 = F2n
                break
            F2 = F2n
        inf = min(F2 - F, p)
        F += inf
        out[k] = p - inf
    return out


def losses_ic(rain, dt_h, ia, rate):
    out = np.zeros_like(rain)
    left = float(ia)
    for k, p in enumerate(rain):
        a = min(p, left)
        left -= a
        out[k] = max(p - a - rate * dt_h, 0.0)
    return out


def effective_rain(rain, dt_h, loss, impervious=0.0, units="SI"):
    m = loss.get("method", "scs")
    f = MM_PER_IN if units == "US" else 1.0
    if m == "scs":
        pe = losses_scs(rain, loss.get("cn", 75.0), loss.get("lambda", 0.2))
    elif m == "ga":
        pe = losses_ga(rain, dt_h, float(loss.get("ks", 1.0)) * f,
                       float(loss.get("psi", 100.0)) * f, float(loss.get("dtheta", 0.3)))
    elif m == "ic":
        pe = losses_ic(rain, dt_h, float(loss.get("ia", 0.0)) * f,
                       float(loss.get("rate", 0.0)) * f)
    else:
        raise ValueError("Método de pérdidas desconocido: %s" % m)
    imp = min(max(float(impervious or 0.0), 0.0), 100.0) / 100.0
    return imp * rain + (1.0 - imp) * pe


# =========================================================================
#  Transformación y caudal base
# =========================================================================
def scs_unit_hydrograph(area_km2, tc_h, dt_h):
    """Ordenadas (m³/s por mm de lluvia efectiva en un paso dt_h)."""
    lag = 0.6 * max(tc_h, 1e-3)
    tp = dt_h / 2.0 + lag
    qp = 0.208 * area_km2 / tp
    tr = np.array([a for a, _ in SCS_UH])
    qr = np.array([b for _, b in SCS_UH])
    n = int(math.ceil(5.0 * tp / dt_h)) + 1
    t = np.arange(n + 1) * dt_h
    uh = qp * np.interp(t / tp, tr, qr, right=0.0)
    vol = uh.sum() * dt_h * 3600.0
    if vol > 0:
        uh *= area_km2 * 1e3 / vol            # volumen exacto = A·1 mm
    return uh


def baseflow(base, t_h, units="SI"):
    m = base.get("method", "none")
    f = 1.0 / CFS_PER_CMS if units == "US" else 1.0
    q0 = float(base.get("q0") or 0.0) * f
    if m == "constant":
        return np.full_like(t_h, q0)
    if m == "recession":
        k = min(max(float(base.get("k") or 1.0), 1e-6), 1.0)
        return q0 * k ** (t_h / 24.0)
    return np.zeros_like(t_h)


def kirpich_tc(length_m, slope):
    """Tc de Kirpich (h): 0,0195·L^0,77·S^−0,385 minutos (L en m, S en m/m)."""
    return 0.0195 * length_m ** 0.77 * max(slope, 1e-6) ** -0.385 / 60.0


def california_tc(length_km, drop_m):
    """Tc de California (h): 0,95·(L³/H)^0,385 (L en km, H desnivel en m)."""
    return 0.95 * (length_km ** 3 / max(drop_m, 1e-6)) ** 0.385


# =========================================================================
#  Subcuenca
# =========================================================================
def basin_hydrograph(basin, hydro_data, units="SI"):
    """Calcula el hidrograma de una subcuenca. Devuelve un dict con series y totales
    (caudales en las unidades del proyecto, láminas en mm o in)."""
    dt_h = max(float(hydro_data.get("dt_min") or 10.0), 0.1) / 60.0
    dur = max(float(hydro_data.get("duration_h") or 24.0), dt_h)
    n = int(math.ceil(dur / dt_h - 1e-9))
    area = float(basin.get("area") or 0.0) * (KM2_PER_MI2 if units == "US" else 1.0)
    if area <= 0:
        raise ValueError("El área de la subcuenca %s debe ser mayor que 0." % basin.get("name"))
    tc = float(basin.get("tc_h") or 0.0)
    if tc <= 0:
        raise ValueError("El tiempo de concentración de %s debe ser mayor que 0."
                         % basin.get("name"))
    rain = hyetograph(hydro_data.get("storm") or {}, dt_h, n, units)
    pe = effective_rain(rain, dt_h, basin.get("loss") or {}, basin.get("impervious", 0.0),
                        units)
    uh = scs_unit_hydrograph(area, tc, dt_h)
    # uh[j] = caudal j·Δt después del inicio del pulso (uh[0] = 0): conv[k] es Q(k·Δt)
    qd = np.convolve(pe, uh)[:n + 1]
    qd = np.concatenate([qd, np.zeros(n + 1 - len(qd))])
    t = np.arange(n + 1) * dt_h
    qb = baseflow(basin.get("base") or {}, t, units)
    fq = CFS_PER_CMS if units == "US" else 1.0
    fd = 1.0 / MM_PER_IN if units == "US" else 1.0
    qt = (qd + qb) * fq
    ipk = int(np.argmax(qt))
    lost_vol = (pe.sum() * area * 1e3) - qd.sum() * dt_h * 3600.0
    return {"t_h": t, "rain": rain * fd, "excess": pe * fd, "q_direct": qd * fq,
            "q_base": qb * fq, "q": qt, "dt_h": dt_h,
            "P": rain.sum() * fd, "Pe": pe.sum() * fd, "loss": (rain - pe).sum() * fd,
            "q_peak": float(qt[ipk]), "t_peak": float(t[ipk]),
            "volume": float(qd.sum() * dt_h * 3600.0 * (CFS_PER_CMS if units == "US" else 1)),
            "volume_beyond": float(max(lost_vol, 0.0)), "uh": uh * fq}


def basin_table(res, max_rows=2000):
    """Tabla [[t_h, Q]] del hidrograma (sin filas repetidas en la cola)."""
    t, q = res["t_h"], res["q"]
    step = max(int(math.ceil(len(t) / max_rows)), 1)
    return [[round(float(a), 4), round(float(b), 4)] for a, b in zip(t[::step], q[::step])]


def apply_to_unsteady(project):
    """Escribe los hidrogramas de las subcuencas conectadas en los datos de flujo no
    permanente. Varias subcuencas en un mismo punto se suman. Devuelve mensajes."""
    H = project.hydrology
    U = project.unsteady
    msgs = []
    sums = {}
    for b in H.get("basins", []):
        tg = b.get("target") or {}
        kind = tg.get("kind", "none")
        if kind == "none":
            continue
        r = project.reach_by_key(tg.get("reach"))
        if r is None:
            msgs.append("La subcuenca %s apunta a un tramo que no existe." % b["name"])
            continue
        res = basin_hydrograph(b, H, project.units)
        key = (kind, r.key, None if kind == "up" else float(tg.get("rs") or 0.0))
        if key in sums:
            sums[key][1] += res["q"]
            sums[key][2].append(b["name"])
        else:
            sums[key] = [res["t_h"], res["q"].copy(), [b["name"]]]
    for (kind, rk, rs), (t, q, names) in sums.items():
        table = basin_table({"t_h": t, "q": q})
        who = ", ".join(names)
        if kind == "up":
            bc = U["bcs"].setdefault(rk, {"up": None, "dn": None})
            bc["up"] = {"type": "flow_hydrograph", "table": table, "basins": names}
            msgs.append("Aguas arriba de %s: hidrograma de %s (Qmáx %.3g)."
                        % (project.reach_by_key(rk).label, who, float(q.max())))
        else:
            lat = U.setdefault("lateral", [])
            lat[:] = [lt for lt in lat
                      if not (lt.get("reach") == rk and abs(float(lt.get("rs", 0)) - rs) < 1e-6
                              and lt.get("basins"))]
            lat.append({"reach": rk, "rs": rs, "table": table, "basins": names})
            msgs.append("Caudal lateral en %s RS %g: %s (Qmáx %.3g)."
                        % (project.reach_by_key(rk).label, rs, who, float(q.max())))
    if sums:
        need = max(float(t[-1]) for t, _, _ in sums.values())
        if float(U.get("duration_h") or 0.0) < need - 1e-9:
            msgs.append("Aviso: la simulación dura %.3g h y los hidrogramas %.3g h; "
                        "alárguela en Datos de flujo no permanente si quiere ver toda la "
                        "crecida." % (float(U.get("duration_h") or 0.0), need))
    return msgs
