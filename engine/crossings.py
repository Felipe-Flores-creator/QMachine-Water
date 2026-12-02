# -*- coding: utf-8 -*-
"""
Puentes y alcantarillas como estructuras entre dos secciones de un tramo
(equivalentes simplificados de "Bridges" y "Culverts" de HEC-RAS).

Ambas estructuras ofrecen la misma interfaz que InlineStructure:
total_flow(eg, tw, g) → (Q total, Q por encima, Q por la abertura, sumergencia,
tipo de flujo) y headwater(U, Q, tw, solver), de modo que se calculan igual en
flujo permanente (paso estándar) y no permanente (Q = f(nivel aguas arriba,
nivel aguas abajo), en ambos sentidos).

Puente (sección de aguas arriba U = abertura del puente, D = salida)
--------------------------------------------------------------------
* Flujo bajo (el agua no toca el tablero):
    - Si aguas abajo queda bajo el nivel crítico de la abertura (clase B), el
      control es crítico en la abertura: E_U = WS_c + V_c²/2g + pérdidas.
    - Método de energía a través de la abertura (tablero y pilas descontados):
        E_U = E_D + C_e·(V_b²/2g − V_D²/2g)⁺ + C_c·(V_b²/2g − V_U²/2g)⁺
              + W·(Q/K_b)² + (L − W)·Q²/(K_U·K_D)
    - Yarnell (pérdida por pilas, HEC-RAS):
        Δy = 2K·(K + 10ω − 0,6)·(α + 15α⁴)·V₃²/2g,  ω = (V₃²/2g)/y₃,
        α = área obstruida por las pilas / área sin obstruir.
    - Como HEC-RAS: se usa la respuesta de mayor energía.
* Flujo a presión (la energía aguas arriba supera el borde inferior del
  tablero):
    - compuerta (salida libre):  Q = C_d·A_b·√(2g·(H − Z/2))
    - orificio (salida ahogada):  Q = C·A_b·√(2g·(E_U − WS_D))
    Se toma el menor (transición continua), y nunca más que el flujo bajo.
* Flujo sobre el tablero: vertedero Q = C·L·H^1,5 sobre la cota superior del
  tablero, con sumergencia de Villemonte; se suma al flujo por la abertura.

Alcantarilla (FHWA HDS-5, 3ª ed., 2012)
---------------------------------------
* Control de entrada (por barril, Ku = 1,811 SI / 1,0 US):
    no sumergida (x ≤ 3,5):  HW/D = Hc/D + K·x^M + Ks·S     (forma 1)
                             HW/D = K·x^M                    (forma 2)
    sumergida    (x ≥ 4,0):  HW/D = c·x² + Y + Ks·S
    con Ks = −0,5 (entradas biseladas según el talud: +0,7)
    con x = Ku·Q/(A·D^0,5); interpolación lineal entre 3,5 y 4,0.
* Control de salida (método aproximado de HDS-5):
    HW = z_salida + max(TW − z_salida, (dc + D)/2)
         + (1 + Ke + 2g·n²·L/(kc²·R^(4/3)))·V²/2g
* El nivel aguas arriba es el mayor de ambos controles.
* Sobrevertimiento del camino: vertedero sobre el perfil del camino.
"""
import math

import numpy as np

from .structures import InlineStructure, default_breach

WEIR_C_ROAD = {"SI": 1.44, "US": 2.60}

# Pilas: coeficiente K de Yarnell
PIER_SHAPES = {
    "semicircular": ("Nariz y cola semicirculares", 0.90),
    "twin_diaphragm": ("Cilindros gemelos con diafragma", 0.95),
    "twin": ("Cilindros gemelos sin diafragma", 1.05),
    "triangular": ("Nariz y cola triangulares 90°", 1.05),
    "square": ("Nariz y cola cuadradas", 1.25),
}
LOW_METHODS = {"max": "La de mayor energía (energía y Yarnell)",
               "energy": "Solo método de energía",
               "yarnell": "Solo Yarnell (pilas)"}

# Entradas de alcantarilla (HDS-5, tabla C.1 / HY-8): forma, K, M, c, Y
CULVERT_INLETS = {
    "circ_concrete_square": ("circular", "Hormigón, borde recto con muro de cabeza",
                             1, 0.0098, 2.0, 0.0398, 0.67, 0.5),
    "circ_concrete_groove": ("circular", "Hormigón, campana (groove) con muro de cabeza",
                             1, 0.0018, 2.0, 0.0292, 0.74, 0.2),
    "circ_concrete_projecting": ("circular", "Hormigón, campana proyectada",
                                 1, 0.0045, 2.0, 0.0317, 0.69, 0.2),
    "circ_cmp_headwall": ("circular", "Metal corrugado con muro de cabeza",
                          1, 0.0078, 2.0, 0.0379, 0.69, 0.5),
    "circ_cmp_mitered": ("circular", "Metal corrugado, biselado según el talud",
                         1, 0.0210, 1.33, 0.0463, 0.75, 0.7),
    "circ_cmp_projecting": ("circular", "Metal corrugado proyectado (pared delgada)",
                            1, 0.0340, 1.50, 0.0553, 0.54, 0.9),
    "box_wing_30_75": ("box", "Cajón, aleros a 30°–75°",
                       1, 0.026, 1.0, 0.0347, 0.81, 0.4),
    "box_wing_90_15": ("box", "Cajón, aleros a 90° y 15°",
                       1, 0.061, 0.75, 0.0400, 0.80, 0.5),
    "box_wing_0": ("box", "Cajón, aleros a 0° (prolongación de los muros)",
                   1, 0.061, 0.75, 0.0423, 0.82, 0.7),
}


def _villemonte(hu, hd):
    return InlineStructure._submergence(hu, hd)


class _Crossing:
    """Elementos comunes de puentes y alcantarillas."""
    kind = "crossing"
    gates = ()

    def __init__(self, rs, name, units):
        self.rs = float(rs)
        self.name = name or ""
        self.units = units
        self.breach = default_breach(units)     # sin brecha
        self._U = self._D = None
        self.kc = 1.0 if units == "SI" else 1.486

    has_breach = False

    def label(self):
        s = ("%.4f" % self.rs).rstrip("0").rstrip(".")
        return "%s%s" % (s, " (%s)" % self.name if self.name else "")

    def breach_flow(self, *a, **k):
        return 0.0

    # el vertedero superior y el cálculo del nivel aguas arriba son los de
    # InlineStructure (perfil de cresta + bisección)
    weir_flow = InlineStructure.weir_flow
    headwater = InlineStructure.headwater
    _submergence = staticmethod(InlineStructure._submergence)

    @property
    def crest_max(self):
        zs = [z for _, z in self.crest]
        return max(zs) if zs else None

    # ------------------------------------------- tabla para flujo no permanente
    def _table_key(self, g):
        U, D = self._U, self._D
        return (id(U), id(D), getattr(self, "_key", None), repr(self.to_dict()), g)

    def build_rating(self, g, n_up=70, n_sub=28):
        """Familia de curvas Q(E aguas arriba, nivel aguas abajo), como las tablas
        de puentes y alcantarillas de HEC-RAS en flujo no permanente: el Newton
        implícito necesita una función suave y barata."""
        U = self._U
        zlo = float(self.crest_min)
        top = max([U.zmax] + [z for _, z in self.crest]) + (3.0 if self.units == "SI" else 10.0)
        extra = [z for _, z in self.crest]
        if self.kind == "bridge" and self.low_chord_min is not None:
            extra.append(self.low_chord_min)
        if self.kind == "culvert":
            extra.append(self.inv_up + self.rise)
        lev = np.unique(np.concatenate([np.linspace(zlo, top, n_up),
                                        [z for z in extra if zlo < z < top]]))
        s_ = np.linspace(0.0, 1.0, n_sub)
        r = 1.0 - (1.0 - s_) ** 2                  # más puntos cerca de la sumergencia total
        Q = np.zeros((len(lev), len(r)))
        for i, e in enumerate(lev[1:], 1):
            for j, rr in enumerate(r[:-1]):
                Q[i, j] = self.total_flow(e, zlo + rr * (e - zlo), g)[0]
        self._rating = {"key": self._table_key(g), "lev": lev, "r": r, "Q": Q,
                        "zlo": zlo, "top": top}
        return self._rating

    def table_flow(self, eg, tw, g):
        """Caudal interpolado de la familia de curvas (solo flujo no permanente)."""
        T = getattr(self, "_rating", None)
        if T is None or T["key"] != self._table_key(g):
            T = self.build_rating(g)
        zlo = T["zlo"]
        if eg <= zlo:
            return 0.0
        if eg >= T["top"]:
            return self.total_flow(eg, tw, g)[0]
        lev, r, Q = T["lev"], T["r"], T["Q"]
        i = min(max(int(np.searchsorted(lev, eg)) - 1, 0), len(lev) - 2)
        fi = (eg - lev[i]) / (lev[i + 1] - lev[i])
        rr = min(max((tw - zlo) / (eg - zlo), 0.0), 1.0)
        j = min(max(int(np.searchsorted(r, rr)) - 1, 0), len(r) - 2)
        fj = (rr - r[j]) / (r[j + 1] - r[j])
        q0 = Q[i, j] + fj * (Q[i, j + 1] - Q[i, j])
        q1 = Q[i + 1, j] + fj * (Q[i + 1, j + 1] - Q[i + 1, j])
        return float(q0 + fi * (q1 - q0))

    @property
    def weir_crest(self):
        zs = [z for _, z in self.crest]
        return min(zs) if zs else None


# =========================================================================
#  Puente
# =========================================================================
class Bridge(_Crossing):
    kind = "bridge"

    def __init__(self, rs, name="", deck=None, piers=None, width=10.0, pier_shape="semicircular",
                 low_method="max", cc=0.3, ce=0.5, cd=0.5, c_orifice=0.8, weir_c=None,
                 units="SI"):
        super().__init__(rs, name, units)
        self.deck = sorted([[float(a), float(b), float(c)] for a, b, c in (deck or [])])
        self.piers = sorted([[float(a), float(b)] for a, b in (piers or [])])
        self.width = float(width or 0.0)
        self.pier_shape = pier_shape if pier_shape in PIER_SHAPES else "semicircular"
        self.low_method = low_method if low_method in LOW_METHODS else "max"
        self.cc, self.ce = float(cc), float(ce)
        self.cd, self.c_orifice = float(cd), float(c_orifice)
        self.weir_c = float(weir_c) if weir_c else WEIR_C_ROAD.get(units, 1.44)

    # ------------------------------------------------------------ I/O
    def to_dict(self):
        return {"type": "bridge", "rs": self.rs, "name": self.name, "deck": self.deck,
                "piers": self.piers, "width": self.width, "pier_shape": self.pier_shape,
                "low_method": self.low_method, "cc": self.cc, "ce": self.ce, "cd": self.cd,
                "c_orifice": self.c_orifice, "weir_c": self.weir_c}

    @classmethod
    def from_dict(cls, d, units="SI"):
        return cls(d["rs"], d.get("name", ""), d.get("deck"), d.get("piers"),
                   d.get("width", 10.0), d.get("pier_shape", "semicircular"),
                   d.get("low_method", "max"), d.get("cc", 0.3), d.get("ce", 0.5),
                   d.get("cd", 0.5), d.get("c_orifice", 0.8), d.get("weir_c"), units)

    @property
    def crest(self):
        """Cota superior del tablero (el agua vierte por encima)."""
        return [[s, hi] for s, hi, _ in self.deck]

    @property
    def low_chord_min(self):
        return min(lo for _, _, lo in self.deck) if self.deck else None

    @property
    def pier_k(self):
        return PIER_SHAPES[self.pier_shape][1]

    @property
    def crest_min(self):
        if self._U is not None:
            return self._U.zmin
        return self.low_chord_min

    def low_chord_at(self, s):
        """Cota inferior del tablero en las estaciones s (inf donde no hay tablero)."""
        s = np.asarray(s, dtype=float)
        if len(self.deck) < 2:
            return np.full(s.shape, np.inf)
        st = np.array([d[0] for d in self.deck])
        lo = np.array([d[2] for d in self.deck])
        out = np.interp(s, st, lo)
        return np.where((s < st[0]) | (s > st[-1]), np.inf, out)

    # ------------------------------------------------------- geometría
    def bind(self, U, D):
        """Prepara la abertura con la sección aguas arriba U y la salida D.
        Con ``_hold`` (lo usa el transporte de sedimentos mientras el lecho
        cambia poco) se conservan las tablas ya preparadas."""
        if getattr(self, "_hold", False) and self._U is U and self._D is D:
            return
        key = (id(U), id(D), repr(U.to_dict()), repr(D.to_dict()))
        if self._U is U and self._D is D and getattr(self, "_key", None) == key:
            return
        self._U, self._D, self._key = U, D, key
        x0, x1 = U.sta[0], U.sta[-1]
        xs = np.unique(np.concatenate([np.linspace(x0, x1, 400), np.asarray(U.sta, float)]))
        xm = 0.5 * (xs[:-1] + xs[1:])
        dx = np.diff(xs)
        zg = np.interp(xm, U._x, U._z)
        _, _, nn, _, _ = U.local_point_info(xm, U.zmax + 1.0)
        blocked = np.zeros_like(dx)
        for c, w in self.piers:
            a, b = c - w / 2.0, c + w / 2.0
            blocked += np.clip(np.minimum(xs[1:], b) - np.maximum(xs[:-1], a), 0, None)
        self._g = {"dx": dx, "zg": zg, "n": nn, "blocked": np.minimum(blocked, dx),
                   "low": self.low_chord_at(xm),
                   "dz": np.abs(np.diff(np.interp(xs, U._x, U._z)))}
        zlo = U.zmin
        ztop = max(U.zmax, self.crest_max or U.zmax) + 2.0
        self._lev = np.linspace(zlo, ztop, 160)
        tab = [self._opening(z) for z in self._lev]
        self._tabA = np.array([t[0] for t in tab])
        self._tabK = np.array([t[1] for t in tab])
        self._tabAp = np.array([t[2] for t in tab])
        # caudal crítico de la abertura por nivel: Qc = √(g·A³/T), T = dA/dz
        gg = 9.81 if self.units == "SI" else 32.174
        T = np.gradient(self._tabA, self._lev)
        with np.errstate(invalid="ignore", divide="ignore"):
            qc = np.where(T > 1e-9, np.sqrt(gg * self._tabA ** 3 / np.maximum(T, 1e-9)), np.inf)
        self._tabQc = np.maximum.accumulate(np.nan_to_num(qc, nan=0.0, posinf=1e30))
        self._tabUA, self._tabUK, self._tabUa = self._xs_table(U)
        self._tabDA, self._tabDK, self._tabDa = self._xs_table(D)

    def _xs_table(self, xs):
        A, K, al = [], [], []
        for z in self._lev:
            pr = xs.props(z, self.kc) if z > xs.zmin else None
            A.append(pr["A"] if pr else 0.0)
            K.append(pr["K"] if pr else 0.0)
            al.append(pr["alpha"] if pr else 1.0)
        return np.array(A), np.array(K), np.array(al)

    def _opening(self, ws):
        """Área neta, conveyance y área de pilas de la abertura con nivel ws."""
        g = self._g
        top = np.minimum(ws, g["low"])
        d = np.clip(top - g["zg"], 0, None)
        wnet = g["dx"] - g["blocked"]
        a = wnet * d
        A = float(a.sum())
        Ap = float((g["blocked"] * d).sum())
        if A <= 0:
            return 0.0, 0.0, 0.0
        lid = (ws > g["low"]) & (d > 0)
        p = np.where(d > 0, np.hypot(g["dx"], g["dz"]), 0.0) + np.where(lid, wnet, 0.0)
        with np.errstate(invalid="ignore", divide="ignore"):
            k = np.where(a > 0, self.kc / g["n"] * a * (a / np.maximum(p, 1e-9)) ** (2 / 3), 0.0)
        # pilas: dos caras mojadas por pila
        return A, float(k.sum()), Ap

    def _ix(self, tab, z):
        return float(np.interp(z, self._lev, tab))

    # --------------------------------------------------------- hidráulica
    def ws_critical(self, Q):
        """Nivel crítico en la abertura para el caudal Q."""
        return float(np.interp(Q, self._tabQc, self._lev))

    def _q_energy(self, eg, tw, g):
        U = self._U
        Ad, Kd, ad = (self._ix(self._tabDA, tw), self._ix(self._tabDK, tw),
                      self._ix(self._tabDa, tw))
        if Ad <= 0:
            return 0.0
        wsu = max(eg, tw)
        Au, Ku = self._ix(self._tabUA, wsu), self._ix(self._tabUK, wsu)
        L = max(U.len_c, self.width)

        def err(Q):
            hu = (Q / Au) ** 2 / (2 * g) if Au > 0 else 0.0
            zc = self.ws_critical(Q)
            if zc > tw:
                # clase B: control crítico en la abertura, aguas abajo no influye
                Ab, Kb = self._ix(self._tabA, zc), self._ix(self._tabK, zc)
                if Ab <= 0:
                    return -1.0
                hb = (Q / Ab) ** 2 / (2 * g)
                loss = self.cc * max(hb - hu, 0) + self.width * (Q / max(Kb, 1e-9)) ** 2
                return eg - (zc + hb + loss)
            Ab, Kb = self._ix(self._tabA, tw), self._ix(self._tabK, tw)
            if Ab <= 0:
                return -1.0
            hb = (Q / Ab) ** 2 / (2 * g)
            hd = ad * (Q / Ad) ** 2 / (2 * g)
            loss = self.ce * max(hb - hd, 0) + self.cc * max(hb - hu, 0)
            loss += self.width * (Q / max(Kb, 1e-9)) ** 2
            loss += (L - self.width) * Q * Q / max(Ku * Kd, 1e-9)
            return eg - (tw + hd + loss)
        return _bisect_q(err)

    def _q_yarnell(self, eg, tw, g):
        if not self.piers:
            return math.inf
        D = self._D
        Ad = self._ix(self._tabDA, tw)
        A0 = self._ix(self._tabA, tw) + self._ix(self._tabAp, tw)
        Ap = self._ix(self._tabAp, tw)
        y3 = tw - D.zmin
        if Ad <= 0 or y3 <= 0 or A0 <= 0:
            return math.inf
        al = Ap / A0
        K = self.pier_k
        wsu = max(eg, tw)
        Au, Ku = self._ix(self._tabUA, wsu), self._ix(self._tabUK, wsu)
        Kd = self._ix(self._tabDK, tw)
        # Yarnell da solo la sobreelevación en las pilas; la fricción entre las
        # dos secciones se suma aparte (en HEC-RAS la aportan los tramos 4→3 y 2→1)
        L = max(self._U.len_c, self.width)

        def err(Q):
            hv = (Q / Ad) ** 2 / (2 * g)
            w = hv / y3
            dy = 2 * K * (K + 10 * w - 0.6) * (al + 15 * al ** 4) * hv
            hu = (Q / Au) ** 2 / (2 * g) if Au > 0 else 0.0
            hf = L * Q * Q / max(Ku * Kd, 1e-9)
            return eg - (tw + max(dy, 0.0) + hu + hf)
        return _bisect_q(err)

    def _q_pressure(self, eg, tw, g):
        zlow = self.low_chord_min
        if zlow is None or eg <= zlow:
            return math.inf, ""
        U = self._U
        Ab = self._ix(self._tabA, zlow + 50.0)
        Z = zlow - U.zmin
        H = eg - U.zmin
        qs = self.cd * Ab * math.sqrt(2 * g * max(H - Z / 2.0, 0.0))
        qo = self.c_orifice * Ab * math.sqrt(2 * g * max(eg - tw, 0.0))
        return (qs, "presión (compuerta)") if qs <= qo else (qo, "presión (orificio)")

    def total_flow(self, eg, tw, g, breach_frac=None):
        if self._U is None:
            return 0.0, 0.0, 0.0, 0.0, ""
        if eg <= self._U.zmin:
            return 0.0, 0.0, 0.0, 0.0, "seca"
        qe = self._q_energy(eg, tw, g) if self.low_method in ("max", "energy") else math.inf
        qy = self._q_yarnell(eg, tw, g) if self.low_method in ("max", "yarnell") else math.inf
        if not math.isfinite(qe) and not math.isfinite(qy):
            qe = self._q_energy(eg, tw, g)
        ql = min(qe, qy)
        mode = "flujo bajo (%s)" % ("Yarnell" if qy < qe else "energía")
        qp, pmode = self._q_pressure(eg, tw, g)
        if qp < ql:
            ql, mode = qp, pmode
        qw, sub = self.weir_flow(eg, tw) if len(self.deck) >= 2 else (0.0, 0.0)
        return ql + qw, qw, ql, sub, mode


# =========================================================================
#  Alcantarilla
# =========================================================================
class Culvert(_Crossing):
    kind = "culvert"

    def __init__(self, rs, name="", shape="circular", rise=1.0, span=1.0, barrels=1,
                 length=20.0, n=0.013, ke=None, inlet=None, inv_up=0.0, inv_dn=0.0,
                 center=None, gap=0.5, road=None, weir_c=None, units="SI"):
        super().__init__(rs, name, units)
        self.shape = shape if shape in ("circular", "box") else "circular"
        self.rise = float(rise)
        self.span = float(span) if self.shape == "box" else float(rise)
        self.barrels = max(int(barrels or 1), 1)
        self.length = max(float(length), 0.1)
        self.n = float(n)
        if inlet not in CULVERT_INLETS or CULVERT_INLETS[inlet][0] != self.shape:
            inlet = "circ_concrete_square" if self.shape == "circular" else "box_wing_30_75"
        self.inlet = inlet
        self.ke = float(ke) if ke is not None else CULVERT_INLETS[inlet][7]
        self.inv_up, self.inv_dn = float(inv_up), float(inv_dn)
        self.center = None if center is None else float(center)
        self.gap = float(gap)
        self.road = sorted([[float(a), float(b)] for a, b in (road or [])])
        self.weir_c = float(weir_c) if weir_c else WEIR_C_ROAD.get(units, 1.44)
        self.width = self.length
        self._prep()

    def to_dict(self):
        return {"type": "culvert", "rs": self.rs, "name": self.name, "shape": self.shape,
                "rise": self.rise, "span": self.span, "barrels": self.barrels,
                "length": self.length, "n": self.n, "ke": self.ke, "inlet": self.inlet,
                "inv_up": self.inv_up, "inv_dn": self.inv_dn, "center": self.center,
                "gap": self.gap, "road": self.road, "weir_c": self.weir_c}

    @classmethod
    def from_dict(cls, d, units="SI"):
        return cls(d["rs"], d.get("name", ""), d.get("shape", "circular"), d.get("rise", 1.0),
                   d.get("span", 1.0), d.get("barrels", 1), d.get("length", 20.0),
                   d.get("n", 0.013), d.get("ke"), d.get("inlet"), d.get("inv_up", 0.0),
                   d.get("inv_dn", 0.0), d.get("center"), d.get("gap", 0.5), d.get("road"),
                   d.get("weir_c"), units)

    def bind(self, U, D):
        self._U, self._D = U, D

    @property
    def crest(self):
        return self.road

    @property
    def crest_min(self):
        return self.inv_up

    @property
    def slope(self):
        return (self.inv_up - self.inv_dn) / self.length

    # -------------------------------------------------- geometría del barril
    def _part(self, y):
        """Área y ancho superficial de un barril con tirante y."""
        D = self.rise
        y = min(max(y, 1e-6), D)
        if self.shape == "box":
            return self.span * y, self.span
        r = D / 2.0
        th = 2 * math.acos(max(min(1 - y / r, 1.0), -1.0))
        return r * r * (th - math.sin(th)) / 2.0, max(2 * r * math.sin(th / 2), 1e-6)

    def _prep(self):
        D = self.rise
        if self.shape == "box":
            self.A_full = self.span * D
            self.R_full = self.A_full / (2 * (self.span + D))
        else:
            self.A_full = math.pi * D * D / 4.0
            self.R_full = D / 4.0
        # tabla de profundidad crítica por barril: Q²·T/(g·A³) = 1
        g = 9.81 if self.units == "SI" else 32.174
        ys = np.linspace(D * 1e-3, D * 0.999, 300)
        qc = []
        for y in ys:
            A, T = self._part(y)
            qc.append(math.sqrt(g * A ** 3 / T))
        self._ycr, self._qcr = ys, np.array(qc)

    def critical_depth(self, qb):
        if qb >= self._qcr[-1]:
            return self.rise
        return float(np.interp(qb, self._qcr, self._ycr))

    # ---------------------------------------------------------- HDS-5
    def hw_inlet(self, Q, g):
        _, _, form, K, M, c, Y, _ = CULVERT_INLETS[self.inlet]
        D = self.rise
        qb = Q / self.barrels
        ku = 1.811 if self.units == "SI" else 1.0
        x = ku * qb / (self.A_full * math.sqrt(D))
        # corrección por pendiente: -0,5·S (entradas biseladas: +0,7·S)
        ks = 0.7 if "mitered" in self.inlet else -0.5
        S = self.slope

        def unsub():
            if form == 1:
                dc = self.critical_depth(qb)
                A, _ = self._part(dc)
                hc = dc + (qb / A) ** 2 / (2 * g)
                return hc / D + K * x ** M + ks * S
            return K * x ** M

        def sub():
            return c * x * x + Y + ks * S
        if x <= 3.5:
            r = unsub()
        elif x >= 4.0:
            r = sub()
        else:
            f = (x - 3.5) / 0.5
            r = (1 - f) * unsub() + f * sub()
        return self.inv_up + max(r, 0.0) * D

    def hw_outlet(self, Q, tw, g):
        qb = Q / self.barrels
        V = qb / self.A_full
        dc = self.critical_depth(qb)
        ho = max(tw - self.inv_dn, (dc + self.rise) / 2.0)
        kf = 2 * g * self.n ** 2 * self.length / (self.kc ** 2 * self.R_full ** (4.0 / 3.0))
        return self.inv_dn + ho + (1.0 + self.ke + kf) * V * V / (2 * g)

    def headwater_q(self, Q, tw, g):
        """Nivel de energía aguas arriba necesario para pasar Q (mayor control)."""
        hi = self.hw_inlet(Q, g)
        ho = self.hw_outlet(Q, tw, g)
        return (hi, "control de entrada") if hi >= ho else (ho, "control de salida")

    def total_flow(self, eg, tw, g, breach_frac=None):
        if eg <= self.inv_up + 1e-6:
            qc, mode = 0.0, "seca"
        else:
            qc = _bisect_q(lambda Q: eg - self.headwater_q(Q, tw, g)[0])
            mode = self.headwater_q(qc, tw, g)[1] if qc > 0 else "seca"
        qw, sub = self.weir_flow(eg, tw) if len(self.road) >= 2 else (0.0, 0.0)
        return qc + qw, qw, qc, sub, mode


# =========================================================================
def _bisect_q(err, q0=1.0):
    """Mayor Q ≥ 0 con err(Q) ≥ 0, para err decreciente en Q."""
    if err(0.0) <= 0:
        return 0.0
    hi = q0
    for _ in range(80):
        if err(hi) < 0:
            break
        hi *= 2.0
    else:
        return hi
    lo = 0.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if err(mid) >= 0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-6 * max(hi, 1e-3):
            break
    return 0.5 * (lo + hi)


def structure_from_dict(d, units="SI"):
    t = d.get("type", "inline")
    if t == "bridge":
        return Bridge.from_dict(d, units)
    if t == "culvert":
        return Culvert.from_dict(d, units)
    return InlineStructure.from_dict(d, units)
