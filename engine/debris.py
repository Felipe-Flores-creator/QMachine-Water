# -*- coding: utf-8 -*-
"""
Flujos de detritos y de barro (fluidos no newtonianos) en el flujo no permanente.

El agua se describe con la fricción de Manning. Un flujo de barro o de
detritos tiene además una tensión de fluencia (si la pendiente no alcanza a
vencerla, la masa se detiene y deja un depósito) y una viscosidad mucho mayor.
QMachine-Water reemplaza la pendiente de fricción Sf de la ecuación de momentum por la
de la reología elegida (como FLO-2D, RAMMS o HEC-RAS 6.x):

* Agua (Manning):          Sf = n²·u²/R^(4/3)
* Bingham cuadrático (O'Brien & Julien, 1988; FLO-2D), barros y flujos
  hiperconcentrados:
                           Sf = τy/(γm·R) + K·η·u/(8·γm·R²) + n²·u²/R^(4/3)
  τy = α1·e^(β1·Cv)  y  η = α2·e^(β2·Cv), con Cv la concentración volumétrica
  de sedimento (0,20 a 0,55).
* Voellmy (RAMMS, flujos de detritos granulares y avalanchas):
                           Sf = μ + u²/(ξ·R)

En el esquema semi-implícito el término de fluencia (τy o μ) se trata como un
umbral: la velocidad de cada tramo entre secciones se calcula sin él y luego se
reduce en g·Δt·S0/D sin cambiar de sentido (si no alcanza, el tramo queda
detenido). Dentro del Newton de niveles eso hace que el caudal sea una función
monótona y lineal por partes del desnivel: el sistema sigue siendo de matriz M.

Limitaciones: la concentración es constante en el tiempo y en el espacio (no se
transporta ni se deposita sedimento por separado del fluido), el flujo es 1D
por los transectos y las estructuras (vertederos, puentes, alcantarillas) usan
las fórmulas del agua.
"""
import math

import numpy as np

RHEOLOGIES = {"water": "Agua (Manning)",
              "bingham": "Barro / hiperconcentrado (Bingham cuadrático, FLO-2D)",
              "voellmy": "Detritos granulares (Voellmy, RAMMS)"}

# O'Brien & Julien (1988), tabla del manual de FLO-2D:
#   η = a_eta·e^(b_eta·Cv) [poise],  τy = a_tau·e^(b_tau·Cv) [dina/cm²]
MATERIALS = {
    "aspen1": ("Aspen Pit 1 (Colorado)", 0.0360, 22.1, 0.181, 25.7),
    "aspen2": ("Aspen Pit 2 (Colorado)", 0.0538, 14.5, 2.72, 10.4),
    "aspen_soil": ("Aspen suelo natural", 0.00136, 28.4, 0.152, 18.7),
    "aspen_fill": ("Aspen relleno de mina", 0.128, 12.0, 0.0473, 21.1),
    "glenwood1": ("Glenwood 1", 0.0283, 23.0, 0.0345, 20.1),
    "glenwood2": ("Glenwood 2", 0.0648, 6.20, 0.0765, 16.9),
    "glenwood3": ("Glenwood 3", 0.00632, 19.9, 0.000707, 29.8),
    "glenwood4": ("Glenwood 4", 0.000602, 33.1, 0.00172, 29.5),
    "manual": ("Valores propios (τy y η)", None, None, None, None),
}

PA_TO_PSF = 0.0208854          # Pa → lbf/ft²


def default_rheology():
    return {"type": "water", "cv": 0.45, "material": "aspen1",
            "tau_y": 500.0, "eta": 50.0,        # Pa y Pa·s (solo con material "manual")
            "K": 24.0, "ss": 2.65,
            "mu": 0.10, "xi": 500.0,            # Voellmy (ξ en m/s²)
            "bulk": True}


def material_props(mat, cv):
    """(τy en Pa, η en Pa·s) de un material de la tabla para la concentración cv."""
    m = MATERIALS.get(mat)
    if not m or m[1] is None:
        return None
    _, a_eta, b_eta, a_tau, b_tau = m
    return 0.1 * a_tau * math.exp(b_tau * cv), 0.1 * a_eta * math.exp(b_eta * cv)


def bulking_factor(rh):
    """Caudal de la mezcla / caudal de agua = 1/(1 − Cv)."""
    if not rh or rh.get("type", "water") == "water":
        return 1.0
    if rh.get("type") == "bingham" and rh.get("bulk", True):
        return 1.0 / (1.0 - min(max(float(rh.get("cv") or 0.0), 0.0), 0.65))
    if rh.get("type") == "voellmy" and rh.get("bulk", False):
        return 1.0 / (1.0 - min(max(float(rh.get("cv") or 0.0), 0.0), 0.65))
    return 1.0


def mixture_density(rh, rho_w=1000.0):
    if not rh or rh.get("type", "water") == "water":
        return rho_w
    cv = float(rh.get("cv") or 0.0)
    return rho_w * (1.0 + cv * (float(rh.get("ss") or 2.65) - 1.0))


def validate(rh):
    errs = []
    if not rh or rh.get("type", "water") == "water":
        return errs
    t = rh.get("type")
    if t not in RHEOLOGIES:
        errs.append("Tipo de fluido desconocido: %s." % t)
        return errs
    cv = float(rh.get("cv") or 0.0)
    if t == "bingham":
        if not 0.0 < cv <= 0.65:
            errs.append("La concentración volumétrica Cv debe estar entre 0 y 0,65.")
        if rh.get("material") == "manual":
            if float(rh.get("tau_y") or 0) < 0 or float(rh.get("eta") or 0) < 0:
                errs.append("La tensión de fluencia y la viscosidad no pueden ser negativas.")
        elif rh.get("material") not in MATERIALS:
            errs.append("Material de la reología desconocido.")
        if float(rh.get("K") or 0) <= 0:
            errs.append("El parámetro de resistencia laminar K debe ser mayor que 0.")
    if t == "voellmy":
        if float(rh.get("mu") or 0) < 0:
            errs.append("El coeficiente de fricción μ no puede ser negativo.")
        if float(rh.get("xi") or 0) <= 0:
            errs.append("El coeficiente turbulento ξ debe ser mayor que 0.")
    return errs


class Rheology:
    """Términos de la pendiente de fricción, en las unidades del proyecto:
    Sf = s0·signo(u) + s1(R)·u + s2·u·|u|.  s2 lo da la conveyance (Manning) en
    Bingham y 1/(ξ·R) en Voellmy."""

    def __init__(self, rh, units="SI"):
        rh = dict(default_rheology(), **(rh or {}))
        self.rh = rh
        self.type = rh["type"]
        si = units == "SI"
        self.g = 9.81 if si else 32.174
        self.rho = mixture_density(rh)                       # kg/m³
        self.gamma_si = self.rho * 9.81                       # N/m³
        self.cv = float(rh.get("cv") or 0.0)
        if self.type == "bingham":
            if rh.get("material") == "manual":
                tau, eta = float(rh.get("tau_y") or 0.0), float(rh.get("eta") or 0.0)
            else:
                tau, eta = material_props(rh.get("material"), self.cv)
            self.tau_y, self.eta = tau, eta                   # Pa, Pa·s
            self.K = float(rh.get("K") or 24.0)
            # S0 = τy/(γm R) y S1 = K η/(8 γm R²): τ/γ es una longitud, igual en SI y US
            self.ty_len = tau / self.gamma_si                 # m
            self.nu_len = self.K * eta / (8.0 * self.gamma_si)   # m·s
            if not si:
                self.ty_len /= 0.3048
                self.nu_len /= 0.3048
        elif self.type == "voellmy":
            self.mu = float(rh.get("mu") or 0.0)
            self.xi = float(rh.get("xi") or 500.0) * (1.0 if si else 1.0 / 0.3048)
        self.bf = bulking_factor(rh)

    @property
    def active(self):
        return self.type in ("bingham", "voellmy")

    def terms(self, R, Aup, Kj, u0):
        """(s0, coeficiente implícito de fricción c_f con Sf ≈ c_f·u) por tramo.
        La parte lineal y cuadrática se tratan implícitas linealizando |u|."""
        R = np.maximum(R, 1e-3)
        au = np.abs(u0)
        if self.type == "bingham":
            with np.errstate(divide="ignore", invalid="ignore"):
                cf = Aup * Aup * au / (Kj * Kj) + self.nu_len / (R * R)
            return self.ty_len / R, cf
        if self.type == "voellmy":
            return np.full_like(R, self.mu), au / (self.xi * R)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.zeros_like(R), Aup * Aup * au / (Kj * Kj)

    def describe(self):
        if self.type == "bingham":
            name = MATERIALS.get(self.rh.get("material"), ("",))[0]
            return ("Bingham cuadrático (%s): Cv = %.2f, densidad %.0f kg/m³, τy = %.0f Pa, "
                    "η = %.1f Pa·s, K = %.0f, factor de volumen %.2f."
                    % (name, self.cv, self.rho, self.tau_y, self.eta, self.K, self.bf))
        if self.type == "voellmy":
            return ("Voellmy: μ = %.3f, ξ = %.0f m/s², densidad %.0f kg/m³%s."
                    % (self.mu, float(self.rh.get("xi")), self.rho,
                       ", factor de volumen %.2f" % self.bf if self.bf != 1 else ""))
        return "Agua (Manning)."


def normal_depth_wide(rh, q, S, n=0.0, units="SI"):
    """Profundidad normal por unidad de ancho (canal muy ancho, R = h) con la
    reología rh; None si el flujo no avanza (S ≤ fluencia). Sirve para revisar
    resultados y en las pruebas."""
    r = Rheology(rh, units)

    def sf(h):
        u = q / h
        if r.type == "bingham":
            return r.ty_len / h + r.nu_len * u / (h * h) + n * n * u * u / h ** (4.0 / 3.0)
        if r.type == "voellmy":
            return r.mu + u * u / (r.xi * h)
        return n * n * u * u / h ** (4.0 / 3.0)
    lo, hi = 1e-4, 1.0
    while sf(hi) > S:
        hi *= 2
        if hi > 1e4:
            return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if sf(mid) > S:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def debris_summary(model, rheo, zfin, zmax, vmax):
    """Resultados propios del flujo de detritos por tramo: profundidad máxima,
    velocidad máxima, presión de impacto ρ·v², intensidad h·v y espesor final
    (depósito)."""
    out = {}
    zmin = model.tab.zmin
    hmax = np.maximum(zmax - zmin, 0.0)
    hend = np.maximum(zfin - zmin, 0.0)
    rho = rheo.rho if rheo.active else 1000.0
    vs = vmax if model.p.units == "SI" else vmax * 0.3048
    p_kpa = rho * vs * vs / 1000.0
    for r in model.reaches:
        o = model.off[r.key]
        n = len(r.xs)
        sl = slice(o, o + n)
        out[r.key] = {"rs": [xs.rs for xs in r.xs],
                      "h_max": [float(v) for v in hmax[sl]],
                      "v_max": [float(v) for v in vmax[sl]],
                      "hv_max": [float(a * b) for a, b in zip(hmax[sl], vmax[sl])],
                      "p_max_kpa": [float(v) for v in p_kpa[sl]],
                      "h_end": [float(v) for v in hend[sl]]}
    return out
