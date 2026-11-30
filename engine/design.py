# -*- coding: utf-8 -*-
"""
Funciones de diseño hidráulico (equivalentes al menú "Hydraulic Design
Functions" de HEC-RAS):

  * Socavación en puentes (HEC-18):
      - por contracción: Laursen lecho vivo / agua clara
      - en pilas: ecuación CSU (HEC-18)
      - en estribos: Froehlich y HIRE
  * Diseño de canal uniforme (Manning) para secciones trapeciales,
    rectangulares y triangulares.
  * Capacidad de transporte de sedimentos de fondo: Meyer-Peter & Müller y
    Engelund-Hansen (carga total, arenas).

Todas las funciones trabajan en SI (m, m³/s) o en sistema inglés (ft, cfs)
según el argumento ``units``. Son estimaciones de diseño: revise siempre los
rangos de validez de cada ecuación.
"""
import math

G = {"SI": 9.81, "US": 32.174}
KM = {"SI": 1.0, "US": 1.486}
FT = 0.3048


def _g(units):
    return G.get(units, 9.81)


# =====================================================================
#  Socavación por contracción
# =====================================================================
def critical_velocity(y, d50, units="SI"):
    """Velocidad crítica de inicio de movimiento (HEC-18): Vc = Ku·y^(1/6)·D50^(1/3)
    con Ku = 6.19 (SI) u 11.17 (US); D50 en m o ft."""
    ku = 6.19 if units == "SI" else 11.17
    return ku * y ** (1.0 / 6.0) * d50 ** (1.0 / 3.0)


def contraction_scour(q1, q2, w1, w2, y1, y0, v1, d50, s1=None, units="SI",
                      k1=None, temp_fall=None):
    """Socavación por contracción (HEC-18).

    q1, w1, y1, v1: caudal, ancho, profundidad media y velocidad en la sección
        de aproximación (aguas arriba) que transportan sedimento hacia el puente
    q2, w2: caudal y ancho efectivo en la sección contraída (puente)
    y0: profundidad existente en la sección contraída antes de socavar
    d50: diámetro medio del sedimento (m o ft)
    s1: pendiente de energía en la aproximación (para calcular k1)
    Devuelve dict con condición (lecho vivo / agua clara), y2 y ys."""
    g = _g(units)
    vc = critical_velocity(y1, d50, units)
    res = {"vc": vc, "v1": v1}
    if v1 > vc:
        # Laursen lecho vivo: y2/y1 = (Q2/Q1)^(6/7) · (W1/W2)^k1
        if k1 is None:
            if s1 and s1 > 0:
                ustar = math.sqrt(g * y1 * s1)
                w = fall_velocity(d50, units)
                r = ustar / w if w > 0 else 1.0
                k1 = 0.59 if r < 0.5 else (0.64 if r <= 2.0 else 0.69)
                res["ustar_w"] = r
            else:
                k1 = 0.64
        y2 = y1 * (q2 / q1) ** (6.0 / 7.0) * (w1 / w2) ** k1
        res.update({"condition": "Lecho vivo (Laursen)", "k1": k1})
    else:
        # Agua clara: y2 = [Ku·Q² / (Dm^(2/3)·W²)]^(3/7), Dm = 1.25·D50
        ku = 0.025 if units == "SI" else 0.0077
        dm = 1.25 * d50
        y2 = (ku * q2 ** 2 / (dm ** (2.0 / 3.0) * w2 ** 2)) ** (3.0 / 7.0)
        res.update({"condition": "Agua clara (Laursen)"})
    ys = max(y2 - y0, 0.0)
    res.update({"y2": y2, "ys": ys})
    return res


def fall_velocity(d, units="SI", s=2.65, nu=1.0e-6):
    """Velocidad de caída de una partícula (Dietrich simplificado/Rubey)."""
    dm = d if units == "SI" else d * FT
    g = 9.81
    term = (2.0 / 3.0 + 36 * nu ** 2 / (g * (s - 1) * dm ** 3)) ** 0.5 - \
        (36 * nu ** 2 / (g * (s - 1) * dm ** 3)) ** 0.5
    w = term * math.sqrt(g * (s - 1) * dm)
    return w if units == "SI" else w / FT


# =====================================================================
#  Socavación en pilas (CSU, HEC-18)
# =====================================================================
PIER_SHAPES = {"square": ("Nariz cuadrada", 1.1), "round": ("Nariz redondeada", 1.0),
               "circular": ("Cilindro circular", 1.0), "sharp": ("Nariz aguda", 0.9),
               "group": ("Grupo de cilindros", 1.0)}
BED_CONDITIONS = {"clear": ("Agua clara", 1.1), "plane": ("Lecho plano / antidunas", 1.1),
                  "small_dunes": ("Dunas pequeñas (3 < H < 9 m)", 1.1),
                  "medium_dunes": ("Dunas medianas (9 < H < 12 m)", 1.2),
                  "large_dunes": ("Dunas grandes (H > 12 m)", 1.3)}


def pier_scour(a, y1, v1, shape="round", length=None, angle=0.0, bed="clear",
               k4=1.0, units="SI"):
    """Socavación local en pilas, ecuación CSU (HEC-18):
        ys/y1 = 2.0·K1·K2·K3·K4·(a/y1)^0.65·Fr1^0.43
    a: ancho de la pila; y1, v1: profundidad y velocidad aguas arriba de la pila;
    length: largo de la pila (para K2); angle: ángulo de ataque en grados."""
    g = _g(units)
    fr = v1 / math.sqrt(g * y1) if y1 > 0 else 0.0
    k1 = PIER_SHAPES.get(shape, PIER_SHAPES["round"])[1]
    L = length if length else a
    th = math.radians(angle or 0.0)
    k2 = (math.cos(th) + (L / a) * math.sin(th)) ** 0.65
    if angle and angle > 5:
        k1 = 1.0        # HEC-18: con ángulo de ataque > 5° se usa K1 = 1.0
    k3 = BED_CONDITIONS.get(bed, BED_CONDITIONS["clear"])[1]
    ys = 2.0 * k1 * k2 * k3 * k4 * (a / y1) ** 0.65 * fr ** 0.43 * y1 if y1 > 0 else 0.0
    lim = (2.4 if fr <= 0.8 else 3.0) * a
    capped = False
    if shape in ("round", "circular") and not angle and ys > lim:
        ys, capped = lim, True
    return {"ys": ys, "fr": fr, "k1": k1, "k2": k2, "k3": k3, "k4": k4,
            "limit": lim, "capped": capped}


# =====================================================================
#  Socavación en estribos
# =====================================================================
ABUTMENT_TYPES = {"vertical": ("Muro vertical", 1.0),
                  "wingwall": ("Muro vertical con aletas", 0.82),
                  "spill": ("Talud (spill-through)", 0.55)}


def abutment_scour_froehlich(l_prime, ya, fr, abut="vertical", angle=90.0):
    """Froehlich (HEC-18): ys/ya = 2.27·K1·K2·(L'/ya)^0.43·Fr^0.61 + 1
    L': largo del estribo que obstruye el flujo activo; ya: profundidad media
    en la planicie obstruida; Fr: Froude del flujo de aproximación obstruido;
    angle: ángulo del terraplén respecto al flujo (90° = perpendicular)."""
    k1 = ABUTMENT_TYPES.get(abut, ABUTMENT_TYPES["vertical"])[1]
    k2 = (angle / 90.0) ** 0.13
    ys = ya * (2.27 * k1 * k2 * (l_prime / ya) ** 0.43 * fr ** 0.61 + 1.0) if ya > 0 else 0.0
    return {"ys": ys, "k1": k1, "k2": k2, "method": "Froehlich"}


def abutment_scour_hire(y1, fr, abut="vertical", angle=90.0):
    """HIRE (HEC-18), válida cuando L/y1 > 25:
        ys = 4·y1·(K1/0.55)·K2·Fr^0.33
    y1, fr: profundidad y Froude en la planicie al pie del estribo."""
    k1 = ABUTMENT_TYPES.get(abut, ABUTMENT_TYPES["vertical"])[1]
    k2 = (angle / 90.0) ** 0.13
    ys = 4.0 * y1 * (k1 / 0.55) * k2 * fr ** 0.33
    return {"ys": ys, "k1": k1, "k2": k2, "method": "HIRE"}


# =====================================================================
#  Canal uniforme (Manning)
# =====================================================================
def channel_props(y, b, z1, z2=None, n=0.03, S=0.001, units="SI"):
    """Propiedades de un canal trapecial (b = ancho de fondo, z = talud H:V).
    Rectangular: z = 0. Triangular: b = 0."""
    z2 = z1 if z2 is None else z2
    A = y * (b + 0.5 * (z1 + z2) * y)
    P = b + y * (math.sqrt(1 + z1 ** 2) + math.sqrt(1 + z2 ** 2))
    T = b + (z1 + z2) * y
    R = A / P if P > 0 else 0.0
    Q = KM.get(units, 1.0) / n * A * R ** (2.0 / 3.0) * math.sqrt(S) if A > 0 else 0.0
    V = Q / A if A > 0 else 0.0
    D = A / T if T > 0 else 0.0
    fr = V / math.sqrt(_g(units) * D) if D > 0 else 0.0
    tau = (1000.0 * 9.81 if units == "SI" else 62.4) * R * S
    return {"y": y, "A": A, "P": P, "T": T, "R": R, "Q": Q, "V": V, "D": D, "Fr": fr,
            "tau": tau}


def _solve(f, lo, hi, target):
    flo = f(lo) - target
    for _ in range(80):
        if (f(hi) - target) * flo <= 0:
            break
        hi *= 2.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        fm = f(mid) - target
        if fm * flo <= 0:
            hi = mid
        else:
            lo, flo = mid, fm
        if hi - lo < 1e-9 * max(1.0, hi):
            break
    return 0.5 * (lo + hi)


def uniform_channel(solve_for, Q=None, y=None, b=None, z1=1.5, z2=None, n=0.03, S=0.001,
                    units="SI"):
    """Resuelve el flujo uniforme en un canal trapecial.
    solve_for: "y" (profundidad normal), "b" (ancho de fondo), "S" (pendiente)
    o "Q" (caudal). Devuelve las propiedades y la profundidad crítica."""
    z2 = z1 if z2 is None else z2
    if solve_for == "y":
        y = _solve(lambda v: channel_props(v, b, z1, z2, n, S, units)["Q"], 1e-6, 1.0, Q)
    elif solve_for == "b":
        b = _solve(lambda v: channel_props(y, v, z1, z2, n, S, units)["Q"], 0.0, 1.0, Q)
    elif solve_for == "S":
        S = _solve(lambda v: channel_props(y, b, z1, z2, n, v, units)["Q"], 1e-9, 1e-3, Q)
    out = channel_props(y, b, z1, z2, n, S, units)
    out.update({"b": b, "S": S, "z1": z1, "z2": z2, "n": n})
    qq = out["Q"]
    g = _g(units)
    # profundidad crítica: Q²·T / (g·A³) = 1
    yc = _solve(lambda v: -(qq ** 2 * (b + (z1 + z2) * v) /
                            (g * (v * (b + 0.5 * (z1 + z2) * v)) ** 3)), 1e-6, 1.0, -1.0)
    out["yc"] = yc
    out["regime"] = "Subcrítico" if out["Fr"] < 1 else ("Crítico" if abs(out["Fr"] - 1) < 0.02
                                                        else "Supercrítico")
    return out


# =====================================================================
#  Transporte de sedimentos (capacidad)
# =====================================================================
def sediment_capacity(q, v, r, s, width, d50, method="mpm", units="SI", ss=2.65,
                      tau_c_star=0.047):
    """Capacidad de transporte de sedimentos por unidad de tiempo en el canal.
    q: caudal en el canal; v: velocidad media; r: radio hidráulico;
    s: pendiente de energía; width: ancho superficial del canal; d50 (m o ft).
    method "mpm": Meyer-Peter & Müller (carga de fondo, gravas)
    method "eh":  Engelund-Hansen (carga total, arenas)
    Devuelve dict con qs (m³/s/m y m³/s totales) y la masa (t/día)."""
    # se trabaja en SI
    if units == "US":
        v, r, width, d50 = v * FT, r * FT, width * FT, d50 * FT
    g = 9.81
    rho = 1000.0
    tau = rho * g * r * s
    tau_star = tau / ((ss - 1) * rho * g * d50) if d50 > 0 else 0.0
    if method == "eh":
        # f' = 2·g·S·r / V²;  qs = 0.05·V²·sqrt(d50/(g(s-1)))·tau*^1.5 / f'·...
        cf = 2 * g * r * s / v ** 2 if v > 0 else 0.0
        phi = 0.1 / cf * tau_star ** 2.5 if cf > 0 else 0.0
        name = "Engelund-Hansen"
    else:
        ex = max(tau_star - tau_c_star, 0.0)
        phi = 8.0 * ex ** 1.5
        name = "Meyer-Peter & Müller"
    qs_unit = phi * math.sqrt((ss - 1) * g * d50 ** 3)   # m³/s/m
    qs = qs_unit * width
    t_day = qs * ss * rho * 86400 / 1000.0                # toneladas por día
    out = {"method": name, "tau": tau, "tau_star": tau_star, "phi": phi,
           "qs_unit": qs_unit, "qs": qs, "t_day": t_day}
    if units == "US":
        out["qs_unit"] = qs_unit / FT ** 2
        out["qs"] = qs / FT ** 3
        out["tau"] = tau * 0.020885      # N/m² -> lb/ft²
    return out
