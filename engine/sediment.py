# -*- coding: utf-8 -*-
"""
Transporte de sedimentos 1D con lecho móvil (ecuación de Exner), al estilo del
módulo de sedimentos de HEC-RAS pero pensado para un PC modesto.

Esquema
-------
* Flujo cuasi no permanente: la crecida se describe como una serie de bloques
  de caudal constante (duración, Q, nivel aguas abajo opcional). En cada bloque
  la hidráulica se resuelve con el flujo permanente de Q-RAS (paso estándar,
  con estructuras, puentes y uniones) y se vuelve a calcular cada vez que el
  lecho cambia más que una fracción de la profundidad local.
* Volumen de control por sección (mitad de la distancia a cada vecina). El
  caudal sólido que sale de una sección es su capacidad de transporte
  (esquema contra la corriente); con "adaptación" se usa una longitud de
  ajuste no equilibrado L = h·U/ω (útil para arenas finas en suspensión).
* Varias fracciones granulométricas con capa activa de Hirano: la superficie
  se afina o se acoraza según lo que llega y lo que se va; la erosión toma
  material del sustrato (la granulometría inicial del lecho).
* Funciones de transporte (todas en SI internamente):
    - "mpm"  Meyer-Peter & Müller (1948), carga de fondo, gravas;
    - "wp"   Wong & Parker (2006), corrección de MPM;
    - "eh"   Engelund-Hansen (1967), carga total, arenas;
    - "wc"   Wilcock & Crowe (2003), mezclas grava-arena basadas en la superficie.
  En las fórmulas de un solo tamaño se aplica la corrección de ocultamiento
  (Egiazaroff en forma potencial) cuando hay más de una fracción.
* Cambio del lecho por "enchapado" (veneer, como HEC-RAS): todos los puntos
  mojados entre los límites móviles (las bancas, por defecto) suben o bajan lo
  mismo. Hay un límite de erosión (roca o profundidad máxima).
* Paso de tiempo adaptativo: el lecho no puede cambiar más que una fracción de
  la profundidad ni la capa activa más de un 10 % por paso.

La salida guarda el perfil del lecho en los tiempos pedidos, el caudal sólido,
los volúmenes acumulados (con balance de masa) y la geometría final, que se
puede aplicar al proyecto.
"""
import copy
import math

import numpy as np

from .solver import SteadySolver

FT = 0.3048
G = 9.81
RHO = 1000.0

METHODS = {"mpm": "Meyer-Peter & Müller (gravas, carga de fondo)",
           "wp": "Wong & Parker (MPM corregido)",
           "eh": "Engelund-Hansen (arenas, carga total)",
           "wc": "Wilcock & Crowe (mezcla grava-arena)"}
INFLOW_TYPES = {"equilibrium": "Equilibrio (capacidad × factor)",
                "rating": "Curva de aporte Qs = a·Q^b",
                "none": "Agua clara (sin aporte)"}
MOVABLE = {"banks": "Entre las bancas (puntos mojados)",
           "wetted": "Todo el ancho mojado"}


def default_sediment():
    return {
        "method": "mpm",
        "gradation": [[2.0, 0.0], [8.0, 30.0], [16.0, 50.0], [32.0, 80.0], [64.0, 100.0]],
        "ss": 2.65,
        "porosity": 0.4,
        "active_layer": None,          # m (o ft); None = 2·D90
        "max_erosion": 3.0,            # m (o ft) bajo el lecho inicial; None = sin límite
        "movable": "banks",
        "inflow": {"type": "equilibrium", "factor": 1.0, "a": 0.0, "b": 1.5},
        "adaptation": False,
        "series": [{"duration_h": 240.0, "q": None, "ws_dn": None}],
        "dt_max_h": 24.0,
        "dz_frac": 0.05,
        "output_every_h": None,        # None = unas 20 salidas
        "temperature": 20.0,
    }


# =========================================================================
#  Granulometría
# =========================================================================
def gradation_classes(curve):
    """Curva granulométrica acumulada [[d_mm, % que pasa], ...] -> (d_m, fracciones).
    Cada clase va entre dos puntos de la curva y se representa con la media
    geométrica. Una sola fila = un solo tamaño (d en mm)."""
    pts = sorted(([float(d), float(p)] for d, p in curve if d is not None and p is not None
                  and float(d) > 0), key=lambda r: r[0])
    if not pts:
        raise ValueError("La granulometría del lecho está vacía.")
    if len(pts) == 1:
        return np.array([pts[0][0] / 1000.0]), np.array([1.0])
    d, f = [], []
    for (d0, p0), (d1, p1) in zip(pts[:-1], pts[1:]):
        if p1 < p0 - 1e-9:
            raise ValueError("La curva granulométrica debe crecer (%% que pasa) con el "
                             "diámetro: %g mm tiene %g %% y %g mm tiene %g %%." % (d0, p0, d1, p1))
        if p1 - p0 > 1e-9:
            d.append(math.sqrt(d0 * d1) / 1000.0)
            f.append(p1 - p0)
    if not f:
        raise ValueError("La curva granulométrica no tiene clases con material.")
    f = np.array(f) / sum(f)
    return np.array(d), f


def d_percentile(d, F, p):
    """Diámetro (m) bajo el cual queda el p % de la mezcla (interp. logarítmica)."""
    F = np.asarray(F, float)
    if F.ndim == 2:
        return np.array([d_percentile(d, row, p) for row in F])
    if len(d) == 1:
        return float(d[0])
    cum = np.cumsum(F) * 100.0
    # límites de clase supuestos a medio camino (geométrico) entre representativos
    ld = np.log(d)
    edges = np.concatenate([[ld[0] - 0.5 * (ld[1] - ld[0])], 0.5 * (ld[1:] + ld[:-1]),
                            [ld[-1] + 0.5 * (ld[-1] - ld[-2])]])
    cum = np.concatenate([[0.0], cum])
    return float(np.exp(np.interp(p, cum, edges)))


def geo_mean(d, F):
    """Diámetro medio geométrico (m) por fila de F."""
    F = np.asarray(F, float)
    s = np.maximum(F.sum(axis=-1), 1e-12)
    return np.exp((F * np.log(d)).sum(axis=-1) / s)


def fall_velocity_vec(d, ss=2.65, nu=1.0e-6):
    """Velocidad de caída (m/s), Rubey."""
    d = np.asarray(d, float)
    a = 36.0 * nu ** 2 / (G * (ss - 1.0) * d ** 3)
    return (np.sqrt(2.0 / 3.0 + a) - np.sqrt(a)) * np.sqrt(G * (ss - 1.0) * d)


def water_viscosity(temp_c):
    """Viscosidad cinemática del agua (m²/s)."""
    t = float(temp_c if temp_c is not None else 20.0)
    return 1.792e-6 / (1.0 + 0.0337 * t + 0.000221 * t * t)


# =========================================================================
#  Capacidad de transporte por fracción (SI, por unidad de ancho)
# =========================================================================
def capacity(method, R, U, S, d, F, ss=2.65):
    """Capacidad volumétrica por unidad de ancho (m²/s) de cada fracción.
    R, U, S: arrays (n,) radio hidráulico, velocidad y pendiente de energía del
    cauce. d: (k,) diámetros (m). F: (n, k) fracciones de la superficie.
    Devuelve (n, k)."""
    R = np.maximum(np.asarray(R, float), 0.0)[:, None]
    U = np.maximum(np.asarray(U, float), 0.0)[:, None]
    S = np.maximum(np.asarray(S, float), 0.0)[:, None]
    F = np.asarray(F, float)
    dk = np.asarray(d, float)[None, :]
    delta = ss - 1.0
    tau_r = R * S                                   # τ/(ρg)
    ein = np.sqrt(delta * G * dk ** 3)              # escala de Einstein
    Dm = geo_mean(d, F)[:, None]
    multi = len(d) > 1
    if method in ("mpm", "wp"):
        ts = tau_r / (delta * dk)
        tc, a, e = (0.047, 8.0, 1.5) if method == "mpm" else (0.0495, 3.97, 1.5)
        tck = tc * (dk / Dm) ** (-0.9) if multi else tc
        q = a * np.maximum(ts - tck, 0.0) ** e * ein
    elif method == "eh":
        ts = tau_r / (delta * dk)
        cf = np.where(U > 0, 2.0 * G * tau_r / np.maximum(U, 1e-9) ** 2, 0.0)
        q = np.where(cf > 0, 0.1 / np.maximum(cf, 1e-12) * ts ** 2.5, 0.0) * ein
    elif method == "wc":
        Fs = (F * (dk < 0.002)).sum(axis=1)[:, None]
        trm_star = 0.021 + 0.015 * np.exp(-20.0 * Fs)
        trm = trm_star * delta * Dm                 # τrm/(ρg)
        b = 0.67 / (1.0 + np.exp(1.5 - dk / Dm))
        trk = trm * (dk / Dm) ** b
        phi = np.where(trk > 0, tau_r / np.maximum(trk, 1e-12), 0.0)
        W = np.where(phi < 1.35, 0.002 * phi ** 7.5,
                     14.0 * np.maximum(1.0 - 0.894 / np.sqrt(np.maximum(phi, 1e-9)), 0.0) ** 4.5)
        ustar3 = (G * tau_r) ** 1.5
        return W * F * ustar3 / (delta * G)
    else:
        raise ValueError("Función de transporte desconocida: %s" % method)
    return q * F


# =========================================================================
#  Validación
# =========================================================================
def _free_upstream(project):
    return [r for r in project.reaches if project.junction_up_of(r.key) is None]


def validate(project, S=None):
    S = S or project.sediment
    errs = []
    if not project.reaches:
        errs.append("No hay tramos en la geometría.")
    for r in project.reaches:
        if len(r.xs) < 3:
            errs.append("El tramo %s necesita al menos 3 secciones para el transporte de "
                        "sedimentos." % r.label)
        if not project.flows.get(r.key):
            errs.append("El tramo %s no tiene caudales en el flujo permanente (se usan para "
                        "repartir el caudal y como condición de borde)." % r.label)
    errs += project.validate_junctions()
    if S.get("method") not in METHODS:
        errs.append("Elija una función de transporte.")
    try:
        gradation_classes(S.get("gradation") or [])
    except ValueError as e:
        errs.append(str(e))
    for k, lo, hi, txt in (("porosity", 0.0, 0.8, "La porosidad"),
                           ("ss", 1.2, 5.0, "La densidad relativa del sedimento")):
        try:
            v = float(S.get(k))
            if not lo < v < hi:
                raise ValueError
        except (TypeError, ValueError):
            errs.append("%s debe estar entre %g y %g." % (txt, lo, hi))
    ser = S.get("series") or []
    if not ser:
        errs.append("Defina al menos un bloque de caudal en la serie cuasi no permanente.")
    for i, b in enumerate(ser):
        try:
            if float(b.get("duration_h")) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errs.append("El bloque %d tiene una duración nula o inválida." % (i + 1))
        q = b.get("q")
        vals = list(q.values()) if isinstance(q, dict) else [q]
        for v in vals:
            if v is not None and float(v) <= 0:
                errs.append("El bloque %d tiene un caudal nulo o negativo." % (i + 1))
    if (S.get("inflow") or {}).get("type") == "rating":
        if float((S["inflow"]).get("a") or 0) < 0:
            errs.append("El coeficiente a de la curva de aporte no puede ser negativo.")
    return errs


def total_hours(S):
    return sum(float(b.get("duration_h") or 0) for b in S.get("series") or [])


def series_from_hydrograph(table, block_h=None, nblocks=None):
    """Convierte un hidrograma [[t_h, Q], ...] en bloques de caudal constante
    (Q medio de cada bloque, que conserva el volumen)."""
    tab = np.asarray(table, float)
    if tab.ndim != 2 or len(tab) < 2:
        raise ValueError("El hidrograma necesita al menos dos filas.")
    t0, t1 = tab[0, 0], tab[-1, 0]
    if block_h is None:
        block_h = (t1 - t0) / float(nblocks or 24)
    edges = np.arange(t0, t1 + 1e-9, block_h)
    if edges[-1] < t1 - 1e-9:
        edges = np.append(edges, t1)
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        tt = np.linspace(a, b, 21)
        q = float(np.trapezoid(np.interp(tt, tab[:, 0], tab[:, 1]), tt) / (b - a)) \
            if hasattr(np, "trapezoid") else \
            float(np.trapz(np.interp(tt, tab[:, 0], tab[:, 1]), tt) / (b - a))
        out.append({"duration_h": float(b - a), "q": max(q, 1e-6), "ws_dn": None})
    return out


# =========================================================================
#  Motor
# =========================================================================
class _CachedSolver(SteadySolver):
    """Solver permanente que reutiliza la profundidad crítica entre corridas:
    con el mismo caudal, el nivel crítico se desplaza con el lecho; se vuelve a
    calcular si el fondo se movió más del 5 % del tirante crítico. Es lo que
    más cuesta en cada corrida hidráulica."""
    cache = None
    valid = ()

    def critical(self, xs, Q):
        if id(xs) not in self.valid:          # copias temporales (uniones)
            return SteadySolver.critical(self, xs, Q)
        c = self.cache.get(id(xs))
        crit = None
        if c is not None:
            yc0 = max(c[2] - c[1], 1e-4)
            shift = xs.ch_min - c[1]
            if abs(c[0] - Q) <= 1e-9 * max(abs(Q), 1.0):
                if abs(shift) <= 0.25 * yc0:
                    return c[2] + shift
                crit = self._golden(xs, Q, c[2] + shift)
            else:
                crit = self._golden(xs, Q, xs.ch_min + yc0 * (Q / max(c[0], 1e-12)) **
                                    (2.0 / 3.0))
        if crit is None:
            crit = SteadySolver.critical(self, xs, Q)
        self.cache[id(xs)] = (Q, xs.ch_min, crit)
        return crit

    def _golden(self, xs, Q, guess):
        """Mínimo de la energía específica cerca de ``guess`` (sección áurea);
        None si el mínimo cae en un borde (se usa el método completo)."""
        y = max(guess - xs.ch_min, 1e-4)
        a, b = xs.ch_min + 0.4 * y, xs.ch_min + 2.0 * y
        gr = 0.6180339887
        c1, c2 = b - gr * (b - a), a + gr * (b - a)
        f1, f2 = self.energy(xs, c1, Q), self.energy(xs, c2, Q)
        for _ in range(24):
            if f1 < f2:
                b, c2, f2 = c2, c1, f1
                c1 = b - gr * (b - a)
                f1 = self.energy(xs, c1, Q)
            else:
                a, c1, f1 = c1, c2, f2
                c2 = a + gr * (b - a)
                f2 = self.energy(xs, c2, Q)
            if b - a < 1e-3 * y:
                break
        x = 0.5 * (a + b)
        lo, hi = xs.ch_min + 0.4 * y, xs.ch_min + 2.0 * y
        if x - lo < 0.02 * y or hi - x < 0.02 * y:
            return None
        return x


class _ReachState:
    """Estado sedimentológico de un tramo (arrays por sección)."""

    def __init__(self, reach, d, sub, La, units, max_ero, movable):
        self.r = reach
        n = len(reach.xs)
        self.n = n
        f = 1.0 if units == "SI" else FT
        self.f = f
        lc = np.array([x.len_c for x in reach.xs], float) * f
        up = np.concatenate([[0.0], lc[:-1]])
        dn = np.concatenate([lc[:-1], [0.0]])
        self.Lcv = np.maximum(0.5 * (up + dn), 1e-3)          # m
        self.F = np.tile(sub, (n, 1))                          # fracciones de la capa activa
        self.sub = sub.copy()
        self.La = La                                           # m
        self.dz = np.zeros(n)                                  # cambio acumulado (m)
        self.max_ero = max_ero                                 # m o None
        self.movable = movable
        self.bed0 = np.array([x.ch_min for x in reach.xs], float)
        self.stored = 0.0     # m³ de sólidos (sin poros) depositados (- erosionados)
        self.mask = [None] * n
        self.B = np.zeros(n)
        self.mass_in_k = np.zeros(len(sub))
        self.mass_out_k = np.zeros(len(sub))

    def set_masks(self, ws):
        """Puntos móviles de cada sección para el nivel de agua ws (unidades del
        proyecto) y ancho efectivo B (m) tal que ΔA = dz·B."""
        for i, xs in enumerate(self.r.xs):
            x = np.asarray(xs.sta, float)
            z = np.asarray(xs.elev, float)
            wet = z < ws[i] - 1e-9
            if self.movable == "banks":
                m = wet & (x >= xs.bank_l - 1e-9) & (x <= xs.bank_r + 1e-9)
            else:
                m = wet
            mf = m.astype(float)
            B = float(np.sum(np.diff(x) * 0.5 * (mf[:-1] + mf[1:]))) * self.f
            self.mask[i] = m
            self.B[i] = B

    def apply(self, ddz):
        """Mueve los puntos móviles ddz (m) en cada sección."""
        for i, xs in enumerate(self.r.xs):
            if ddz[i] == 0.0 or self.mask[i] is None or not self.mask[i].any():
                continue
            z = np.asarray(xs.elev, float)
            z[self.mask[i]] += ddz[i] / self.f
            xs.elev = z.tolist()
            xs.prepare()
        self.dz += ddz


class SedimentModel:
    def __init__(self, project, log=None, progress=None, cancel=None):
        self.src = project
        self.S = copy.deepcopy(project.sediment)
        for k, v in default_sediment().items():
            self.S.setdefault(k, v)
        self.log = log
        self.progress = progress
        self.cancel = cancel
        self.warnings = []
        self.units = project.units
        self.f = 1.0 if self.units == "SI" else FT

    def say(self, t):
        if self.log:
            self.log(t)

    def warn(self, t):
        if t not in self.warnings:
            self.warnings.append(t)
            self.say("ADVERTENCIA: " + t)

    # ------------------------------------------------------------ setup
    def _setup(self):
        p = copy.deepcopy(self.src)
        p.results = None
        p.sync_flow_tables()
        for r in p.reaches:
            r.sort()
        self.p = p
        S = self.S
        self.d, self.sub = gradation_classes(S["gradation"])
        self.ss = float(S["ss"])
        self.lam = float(S["porosity"])
        self.method = S["method"]
        La = S.get("active_layer")
        d90 = d_percentile(self.d, self.sub, 90.0)
        self.La = float(La) * self.f if La not in (None, "", 0) else max(2.0 * d90, 0.01)
        me = S.get("max_erosion")
        me = float(me) * self.f if me not in (None, "") else None
        self.order = p._network_order("super")
        self.state = {r.key: _ReachState(r, self.d, self.sub, self.La, self.units, me,
                                         S.get("movable", "banks"))
                      for r in p.reaches}
        self.free_up = [r.key for r in _free_upstream(p)]
        self.base_q = {r.key: np.array(p.xs_flows(r, 0), float) for r in p.reaches}
        self.base_bcs = {r.key: copy.deepcopy(p.bcs[r.key]) for r in p.reaches}
        self.wsettle = fall_velocity_vec(self.d, self.ss, water_viscosity(S.get("temperature")))
        p.profiles = ["QS"]
        self.regime = p.plan.get("regime", "subcritical")

    # -------------------------------------------------------- hydraulics
    def _block_flows(self, blk):
        """Caudal en cada sección para el bloque (tramos ordenados aguas arriba)."""
        p = self.p
        q = blk.get("q")
        tot_base = sum(self.base_q[k][0] for k in self.free_up) or 1.0
        qin = {}
        for k in self.free_up:
            if isinstance(q, dict):
                v = q.get(k)
                qin[k] = float(v) if v not in (None, "") else None
            elif q not in (None, ""):
                qin[k] = float(q) * self.base_q[k][0] / tot_base
            else:
                qin[k] = None
        known = [qin[k] / self.base_q[k][0] for k in self.free_up
                 if qin[k] is not None and self.base_q[k][0] > 0]
        fac = float(np.mean(known)) if known else 1.0
        for k in self.free_up:
            if qin[k] is None:
                qin[k] = self.base_q[k][0] * fac
        out = {}
        for k in self.order:
            b = self.base_q[k]
            j = p.junction_up_of(k)
            if j is None:
                q0 = qin[k]
            else:
                qj = sum(out[u][-1] for u in j["up"])
                bsum = sum(self.base_q[d][0] for d in j["dn"]) or 1.0
                q0 = qj * (b[0] / bsum if len(j["dn"]) > 1 else 1.0)
            out[k] = np.maximum(q0 + (b - b[0]) * fac, 1e-6)
        return out

    def _hydraulics(self, Q, blk):
        p = self.p
        for r in p.reaches:
            p.flows[r.key] = [{"rs": x.rs, "q": [float(v)]} for x, v in zip(r.xs, Q[r.key])]
            bc = copy.deepcopy(self.base_bcs[r.key])
            up = [bc["up"][0]] if bc.get("up") else [{"type": "critical"}]
            dn = [bc["dn"][0]] if bc.get("dn") else [{"type": "normal", "value": 0.001}]
            if blk.get("ws_dn") not in (None, "") and p.junction_down_of(r.key) is None:
                dn = [{"type": "known_ws", "value": float(blk["ws_dn"])}]
            p.bcs[r.key] = {"up": up, "dn": dn}
        self._hold_bridges()
        solver = _CachedSolver(self.units, p.plan.get("tol"), p.plan.get("max_iter", 40))
        solver.cache = self.crit_cache
        solver.valid = self.xs_ids
        res, _ = p._compute_profile(solver, 0, "QS", self.regime)
        for m in solver.messages:
            if m.level == "error":
                self.warn(str(m))
        self.n_hyd += 1
        H = {}
        f = self.f
        for r in p.reaches:
            recs = res[r.key]
            ws = np.array([x["ws"] for x in recs], float)
            A = np.array([x["area_chnl"] for x in recs], float) * f * f
            P = np.array([x["wp_chnl"] for x in recs], float) * f
            T = np.array([x["tw_chnl"] for x in recs], float) * f
            U = np.array([x["vel_chnl"] for x in recs], float) * f
            Sf = np.array([x["eg_slope"] for x in recs], float)
            R = np.where(P > 0, A / np.maximum(P, 1e-9), 0.0)
            h = np.where(T > 0, A / np.maximum(T, 1e-9), 0.0)
            depth = np.maximum((ws - np.array([x.ch_min for x in r.xs])) * f, 1e-3)
            H[r.key] = {"ws": ws, "R": R, "U": U, "S": Sf, "T": T, "h": h, "depth": depth,
                        "Q": np.array([x["q_total"] for x in recs], float)}
            self.state[r.key].set_masks(ws)
        return H

    def _hold_bridges(self):
        """Los puentes preparan tablas de su abertura a partir de las secciones
        que los limitan (costoso). Se rehacen solo si el lecho de esas
        secciones cambió más que el umbral de recálculo hidráulico."""
        tol = float(self.S.get("dz_frac") or 0.05)
        for r in self.p.reaches:
            for st in r.structures:
                if not hasattr(st, "_hold"):
                    st._hold = False
                    st._zref = None
                if type(st).__name__ != "Bridge":
                    continue
                idx = [i for i in range(len(r.xs) - 1) if r.xs[i].rs > st.rs > r.xs[i + 1].rs]
                if not idx:
                    continue
                U, D = r.xs[idx[0]], r.xs[idx[0] + 1]
                z = (U.ch_min, D.ch_min)
                ref = st._zref
                if ref is None:
                    st._zref, st._hold = z, False
                    continue
                lim = max(tol * max(U.zmax - U.ch_min, 0.1), 0.01)
                if max(abs(z[0] - ref[0]), abs(z[1] - ref[1])) > lim:
                    st._zref, st._hold = z, False
                else:
                    st._hold = st._U is U

    # ------------------------------------------------------- transport
    def _equilibrium_rating(self):
        """Curva de capacidad de la primera sección de cada tramo libre, calculada
        con la geometría inicial y la granulometría del lecho. El aporte "en
        equilibrio" sale de esta curva: si dependiera del lecho que va cambiando,
        un factor distinto de 1 se realimentaría sin fin."""
        self.rating = {}
        if (self.S.get("inflow") or {}).get("type", "equilibrium") != "equilibrium":
            return
        series = self.S["series"]
        qs = sorted({round(float(np.sum([self._block_flows(b)[k][0] for k in self.free_up])),
                           6) for b in series})
        if len(qs) > 10:
            qs = list(np.geomspace(qs[0], qs[-1], 10))
        tot_base = sum(self.base_q[k][0] for k in self.free_up) or 1.0
        pts = {k: [] for k in self.free_up}
        for qt in qs:
            blk = {"q": {k: qt * self.base_q[k][0] / tot_base for k in self.free_up}}
            Q = self._block_flows(blk)
            H = self._hydraulics(Q, blk)
            for k in self.free_up:
                h = H[k]
                c = capacity(self.method, h["R"][:1], h["U"][:1], h["S"][:1], self.d,
                             self.sub[None, :], self.ss)[0] * h["T"][0]
                pts[k].append((h["Q"][0], c))
        for k, lst in pts.items():
            lst.sort(key=lambda t: t[0])
            self.rating[k] = (np.array([a for a, _ in lst]), np.array([b for _, b in lst]))

    def _inflow(self, k, Qup):
        """Aporte volumétrico (m³/s) por fracción en el extremo aguas arriba libre."""
        inf = self.S.get("inflow") or {}
        t = inf.get("type", "equilibrium")
        nk = len(self.d)
        if t == "none":
            return np.zeros(nk)
        if t == "rating":
            Qsi = Qup * (self.f ** 3)
            tot = float(inf.get("a") or 0.0) * Qsi ** float(inf.get("b") or 1.0)
            return tot * self.sub
        qq, cc = self.rating[k]
        if len(qq) == 1:
            cap0 = cc[0] * (Qup / qq[0]) ** 1.5
        else:
            lq = np.log(max(Qup, 1e-12))
            cap0 = np.array([np.exp(np.interp(lq, np.log(qq), np.log(np.maximum(cc[:, j],
                                                                                1e-30))))
                             for j in range(nk)])
            cap0 = np.where(cc.max(axis=0) > 0, cap0, 0.0)
        return cap0 * float(inf.get("factor", 1.0) or 0.0)

    def _fluxes(self, H):
        """Caudales sólidos (m³/s por fracción) que entran y salen de cada volumen
        de control; recorre la red de aguas arriba hacia aguas abajo."""
        p = self.p
        out = {}
        for k in self.order:
            st = self.state[k]
            h = H[k]
            cap = capacity(self.method, h["R"], h["U"], h["S"], self.d, st.F, self.ss) \
                * h["T"][:, None]
            j = p.junction_up_of(k)
            if j is None:
                qin0 = self._inflow(k, h["Q"][0])
            else:
                share = h["Q"][0] / max(sum(H[d]["Q"][0] for d in j["dn"]), 1e-12)
                qin0 = sum(out[u][1][-1] for u in j["up"]) * share
            n = st.n
            qin = np.zeros_like(cap)
            qout = np.zeros_like(cap)
            for i in range(n):
                qi = qin0 if i == 0 else qout[i - 1]
                qin[i] = qi
                qo = cap[i]
                if self.S.get("adaptation"):
                    Ls = np.maximum(h["h"][i] * h["U"][i] / np.maximum(self.wsettle, 1e-6),
                                    1e-3)
                    qo = cap[i] + (qi - cap[i]) * np.exp(-st.Lcv[i] / Ls)
                if st.B[i] <= 0:
                    qo = qi                       # sección seca: pasa lo que llega
                qout[i] = qo
            out[k] = (qin, qout)
        return out

    def _limit_erosion(self, st, qin, qout, dt):
        """Recorta la erosión donde se alcanzaría el límite (roca / máximo) y
        vuelve a encadenar los caudales de aguas arriba hacia aguas abajo."""
        if st.max_ero is None:
            return qin, qout
        room = (st.dz + st.max_ero) * (1.0 - self.lam) * np.maximum(st.B, 0) * st.Lcv
        for i in range(st.n):
            if i > 0:
                qin[i] = qout[i - 1]
            ero = qout[i] - qin[i]
            need = float(ero.sum()) * dt
            if need > 0 and need > room[i]:
                ratio = max(room[i], 0.0) / need
                qout[i] = qin[i] + np.where(ero > 0, ero * ratio, ero)
        return qin, qout

    # ------------------------------------------------------------ run
    def run(self):
        self._setup()
        S = self.S
        p = self.p
        lam = self.lam
        series = S["series"]
        t_end = total_hours(S)
        dt_max = max(float(S.get("dt_max_h") or 24.0), 1e-3) * 3600.0
        dz_frac = min(max(float(S.get("dz_frac") or 0.05), 1e-4), 0.2)
        oe = S.get("output_every_h")
        oe = float(oe) if oe not in (None, "", 0) else max(t_end / 20.0, 1e-3)
        self.n_hyd = 0
        self.crit_cache = {}
        self.xs_ids = {id(x) for r in p.reaches for x in r.xs}
        nsteps = 0
        nk = len(self.d)
        self.say("Transporte de sedimentos: %s, %d fracción(es), D50 = %.2f mm, capa activa "
                 "%.3f m, porosidad %.2f." % (METHODS[self.method].split(" (")[0], nk,
                                               d_percentile(self.d, self.sub, 50) * 1000,
                                               self.La, lam))
        self._equilibrium_rating()
        out = {"t": [], "snap": []}
        rec_cum = {k: {"in": 0.0, "out": 0.0} for k in self.state}
        t = 0.0                    # s
        next_out = 0.0
        last_qs = None
        for bi, blk in enumerate(series):
            if self.cancel and self.cancel():
                self.say("Cancelado por el usuario.")
                return None
            Q = self._block_flows(blk)
            H = self._hydraulics(Q, blk)
            ref = {k: self.state[k].dz.copy() for k in self.state}
            t_blk_end = t + float(blk["duration_h"]) * 3600.0
            if t == 0.0:
                fl = self._fluxes(H)
                self._snapshot(out, 0.0, H, fl, rec_cum)
                next_out = oe * 3600.0
            while t < t_blk_end - 1e-6:
                if self.cancel and self.cancel():
                    self.say("Cancelado por el usuario.")
                    return None
                # ¿hay que recalcular la hidráulica?
                need = any(np.any(np.abs(self.state[k].dz - ref[k]) >
                                  dz_frac * H[k]["depth"]) for k in self.state)
                if need:
                    H = self._hydraulics(Q, blk)
                    ref = {k: self.state[k].dz.copy() for k in self.state}
                fl = self._fluxes(H)
                # paso de tiempo: lecho y capa activa
                dt = min(dt_max, t_blk_end - t, next_out - t if next_out > t else dt_max)
                for k in self.order:
                    st = self.state[k]
                    qin, qout = fl[k]
                    vol = (1.0 - lam) * np.maximum(st.B, 1e-9) * st.Lcv
                    rate = (qin - qout).sum(axis=1) / vol          # m/s
                    lim = dz_frac * 0.5 * H[k]["depth"]
                    r = np.abs(rate)
                    ok = r > 1e-15
                    if st.max_ero is not None:
                        # donde el límite de erosión ya acota el cambio, el recorte de
                        # _limit_erosion lo controla: no debe achicar el paso
                        capped = (rate < 0) & (st.dz + st.max_ero <= lim)
                        ok &= ~capped
                    else:
                        capped = np.zeros(st.n, bool)
                    if ok.any():
                        dt = min(dt, float(np.min(lim[ok] / r[ok])))
                    if nk > 1:
                        rk = np.abs(qin - qout) / vol[:, None] / st.La
                        rk[capped] = 0.0
                        rmax = float(rk.max())
                        if rmax > 0:
                            dt = min(dt, 0.1 / rmax)
                dt = max(dt, 1.0)
                if t + dt > t_blk_end:
                    dt = t_blk_end - t
                # actualización de Exner + capa activa
                for k in self.order:
                    st = self.state[k]
                    qin, qout = fl[k]
                    j = p.junction_up_of(k)
                    if j is not None:       # el aporte de la unión pudo cambiar
                        share = H[k]["Q"][0] / max(sum(H[d]["Q"][0] for d in j["dn"]), 1e-12)
                        qin[0] = sum(fl[u][1][-1] for u in j["up"]) * share
                    qin, qout = self._limit_erosion(st, qin, qout, dt)
                    fl[k] = (qin, qout)
                    vol = (1.0 - lam) * np.maximum(st.B, 1e-9) * st.Lcv
                    net = (qin - qout) * dt                         # m³ por fracción
                    ddz = net.sum(axis=1) / vol
                    ddz[st.B <= 0] = 0.0
                    if nk > 1:
                        fI = np.where(ddz[:, None] > 0, st.F, self.sub[None, :])
                        dF = (net / vol[:, None] - fI * ddz[:, None]) / st.La
                        F = np.maximum(st.F + dF, 0.0)
                        s = F.sum(axis=1)
                        F = np.where(s[:, None] > 0, F / np.maximum(s, 1e-12)[:, None], st.F)
                        st.F = F
                    st.apply(ddz)
                    st.stored += float(net.sum())
                    if p.junction_up_of(k) is None:
                        rec_cum[k]["in"] += float(qin[0].sum() * dt)
                    rec_cum[k]["out"] += float(qout[-1].sum() * dt)
                t += dt
                nsteps += 1
                last_qs = fl
                if t >= next_out - 1e-6 or t >= t_end * 3600.0 - 1e-6:
                    self._snapshot(out, t / 3600.0, H, fl, rec_cum)
                    while next_out <= t + 1e-6:
                        next_out += oe * 3600.0
                if self.progress:
                    self.progress(int(100 * t / max(t_end * 3600.0, 1e-9)))
            self.say("  Bloque %d/%d (Q = %s) terminado: t = %.1f h, %d pasos, %d cálculos "
                     "hidráulicos." % (bi + 1, len(series),
                                        _fmt_q(Q, self.free_up), t / 3600.0, nsteps,
                                        self.n_hyd))
        if not out["t"] or abs(out["t"][-1] - t / 3600.0) > 1e-6:
            self._snapshot(out, t / 3600.0, H, last_qs or self._fluxes(H), rec_cum)
        return self._results(out, rec_cum, nsteps)

    # -------------------------------------------------------- outputs
    def _snapshot(self, out, t_h, H, fl, rec_cum):
        snap = {}
        for k, st in self.state.items():
            qout = fl[k][1].sum(axis=1)
            d50 = d_percentile(self.d, st.F, 50.0) * 1000.0 if len(self.d) > 1 else \
                np.full(st.n, self.d[0] * 1000.0)
            snap[k] = {"bed": [x.ch_min for x in st.r.xs],
                       "dz": (st.dz / self.f).tolist(),
                       "ws": H[k]["ws"].tolist(),
                       "q": H[k]["Q"].tolist(),
                       "qs": (qout / self.f ** 3).tolist(),
                       "d50_mm": np.asarray(d50, float).tolist(),
                       "vin": rec_cum[k]["in"] / self.f ** 3,
                       "vout": rec_cum[k]["out"] / self.f ** 3,
                       "stored": st.stored / self.f ** 3}
        out["t"].append(float(t_h))
        out["snap"].append(snap)

    def _results(self, out, rec_cum, nsteps):
        reaches = {}
        for k, st in self.state.items():
            reaches[k] = {
                "rs": [x.rs for x in st.r.xs],
                "bed0": (st.bed0 / 1.0).tolist(),
                "final_xs": [{"rs": x.rs, "elev": list(x.elev)} for x in st.r.xs],
                "series": {f: [s[k][f] for s in out["snap"]]
                           for f in ("bed", "dz", "ws", "q", "qs", "d50_mm")},
                "vin": [s[k]["vin"] for s in out["snap"]],
                "vout": [s[k]["vout"] for s in out["snap"]],
                "stored": [s[k]["stored"] for s in out["snap"]],
            }
        tot_in = sum(r["vin"][-1] for r in reaches.values())
        tot_out = sum(r["vout"][-1] for k, r in reaches.items()
                      if self.p.junction_down_of(k) is None)
        stored = sum(r["stored"][-1] for r in reaches.values())
        err = tot_in - tot_out - stored
        ref = max(abs(tot_in), abs(tot_out), abs(stored), 1e-12)
        vu = "m³" if self.units == "SI" else "ft³"
        self.say("Volumen de sedimento (sólidos): entra %.1f %s, sale %.1f %s, queda en el "
                 "lecho %.1f %s; error de balance %.2f %%." %
                 (tot_in, vu, tot_out, vu, stored, vu, 100.0 * err / ref))
        self.say("%d pasos de tiempo, %d cálculos hidráulicos." % (nsteps, self.n_hyd))
        import datetime
        return {"time": datetime.datetime.now().isoformat(), "units": self.units,
                "method": self.method, "times_h": out["t"],
                "d_mm": (self.d * 1000).tolist(), "sub": self.sub.tolist(),
                "La": self.La / self.f, "porosity": self.lam, "reaches": reaches,
                "balance": {"in": tot_in, "out": tot_out, "stored": stored,
                            "error_pct": 100.0 * err / ref},
                "steps": nsteps, "hydraulic_runs": self.n_hyd,
                "warnings": list(self.warnings)}


def _fmt_q(Q, keys):
    return ", ".join("%.3g" % Q[k][0] for k in keys)


def run_sediment(project, log=None, progress=None, cancel=None):
    """Ejecuta el transporte de sedimentos. Devuelve (ok, mensajes, resultados)."""
    errs = validate(project)
    if errs:
        for e in errs:
            if log:
                log("ERROR: " + e)
        return False, errs, None
    m = SedimentModel(project, log, progress, cancel)
    try:
        res = m.run()
    except ValueError as e:
        if log:
            log("ERROR: %s" % e)
        return False, [str(e)], None
    if res is None:
        return False, ["Cancelado"], None
    return True, m.warnings, res


def apply_final_bed(project, res):
    """Copia al proyecto la geometría del lecho al final de la simulación."""
    n = 0
    for k, rr in res["reaches"].items():
        r = project.reach_by_key(k)
        if r is None:
            continue
        for fx in rr["final_xs"]:
            xs = r.find(fx["rs"])
            if xs is not None and len(xs.elev) == len(fx["elev"]):
                xs.elev = list(fx["elev"])
                xs.prepare()
                n += 1
    project.modified = True
    return n


def results_rows(project, res, t_index=-1):
    """Filas (dict) para tabla/CSV: lecho inicial, final, cambio, Qs y D50."""
    rows = []
    vu = "m" if res["units"] == "SI" else "ft"
    for k, rr in res["reaches"].items():
        r = project.reach_by_key(k)
        lab = r.label if r else k
        ser = rr["series"]
        for i, rs in enumerate(rr["rs"]):
            rows.append({"reach": lab, "rs": rs, "t_h": res["times_h"][t_index],
                         "bed0": rr["bed0"][i], "bed": ser["bed"][t_index][i],
                         "dz": ser["dz"][t_index][i], "ws": ser["ws"][t_index][i],
                         "q": ser["q"][t_index][i], "qs": ser["qs"][t_index][i],
                         "d50_mm": ser["d50_mm"][t_index][i], "units": vu})
    return rows
