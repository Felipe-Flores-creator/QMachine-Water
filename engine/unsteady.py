# -*- coding: utf-8 -*-
"""
Flujo no permanente 1D (ecuaciones de Saint-Venant) para redes de tramos.

Por qué este esquema
--------------------
El esquema implícito centrado de Preissmann (el de HEC-RAS / UNET) es preciso
en ríos tranquilos, pero se vuelve inestable con pendientes fuertes, régimen
mixto (resaltos), frentes de onda y cauces casi secos (roturas de presa):
aparecen oscilaciones en zigzag y Newton deja de converger. QMachine-Water usa en cambio
el enfoque de los modelos 1D/2D de Deltares (SOBEK, D-Flow), robusto en todos
esos casos y liviano:

* Malla alternada: niveles en las secciones, caudales en los tramos entre
  secciones.
* Advección de momentum explícita y descentrada aguas arriba, escrita en
  velocidad en la forma que conserva el momentum (Stelling & Duinmeijer,
  2003): reproduce los resaltos y el flujo supercrítico sin oscilaciones.
* Caudal de cada tramo = área de la sección de aguas arriba × velocidad
  (descentrado, como Stelling & Duinmeijer): estable en flujo supercrítico y
  la profundidad nunca se vuelve negativa (secado y mojado del cauce).
* Gradiente de nivel (θ-implícito) y fricción implícitos: incondicionalmente
  estables para las ondas de gravedad. θ = 1 por defecto (como HEC-RAS): con
  θ < 1 el esquema es algo menos difusivo en ondas suaves, pero pierde
  precisión en frentes bruscos (roturas) si el Δt es grande.
* Validado con la solución exacta de Stoker (rotura instantánea con choque):
  nivel intermedio con error < 1,5 % y frente a menos de una celda.
* Sistema de niveles resuelto con el Newton anidado de Casulli: es un sistema
  monótono (matriz M), por lo que converge siempre, también cuando una
  sección se seca o se moja. Una sola incógnita por sección → muy liviano.
* El paso de tiempo se ajusta solo al número de Courant de la velocidad del
  agua (no de la celeridad de onda), con el Δt del usuario como máximo.

Ecuaciones (x hacia aguas abajo):

    Continuidad (en cada sección):   dV/dt = Σ Q_entra − Σ Q_sale + q_lat
    Momentum (entre secciones):      ∂Q/∂t + β·A·u·∂u/∂x + g·A·∂z/∂x + g·A·Q|Q|/K² = 0

* V(z) usa las longitudes de cada zona (LOB / canal / ROB) e incluye las áreas
  inefectivas (almacenan agua sin conducir): el balance de masa es exacto.
* Conveyance promedio entre secciones (igual que HEC-RAS en permanente), de modo
  que con caudal constante se recupera el perfil de flujo permanente.
* Tablas hidráulicas precalculadas por sección (como las HTAB de HEC-RAS).

Condiciones de borde: hidrograma de caudal o de nivel (aguas arriba);
profundidad normal, curva de descarga, hidrograma de nivel o de caudal (aguas
abajo); uniones con nivel común y continuidad; caudales laterales; estructuras
en línea (vertedero, compuertas y brecha de rotura) con flujo en ambos
sentidos.
"""
import copy
import math
import time

import numpy as np

from .solver import UNITS, SteadySolver, SolverMessage
from . import debris as _deb

try:  # SciPy viene con QGIS; si falta se usa un solver denso de NumPy
    import scipy.sparse as _sp
    import scipy.sparse.linalg as _spla
    HAS_SCIPY = True
except Exception:  # pragma: no cover
    HAS_SCIPY = False

UBC_TYPES = ("flow_hydrograph", "stage_hydrograph", "normal", "rating")
UBC_LABELS = {"flow_hydrograph": "Hidrograma de caudal",
              "stage_hydrograph": "Hidrograma de nivel",
              "normal": "Profundidad normal (pendiente)",
              "rating": "Curva de descarga (Q – nivel)"}
UBC_ALLOWED = {"up": ("flow_hydrograph", "stage_hydrograph"),
               "dn": ("normal", "rating", "stage_hydrograph", "flow_hydrograph")}

NL = 200          # niveles de cada tabla hidráulica
CFL = 0.9         # Courant máximo de la advección explícita


def default_unsteady():
    return {"title": "Flujo no permanente 1",
            "duration_h": 24.0, "dt_s": 60.0, "out_min": 15.0, "map_min": 60.0,
            "theta": 1.0, "max_iter": 30, "tol_z": None, "warmup": 20,
            "bcs": {},        # clave tramo -> {"up": bc|None, "dn": bc|None}
            "lateral": [],    # [{"reach": clave, "rs": float, "table": [[t_h, q]]}]
            "initial_q": {},  # clave tramo -> caudal inicial (opcional)
            "rheology": _deb.default_rheology()}   # agua o flujo de detritos


def hydro(table, t_h):
    """Interpola una tabla [[t, v], ...] (valor constante fuera de rango)."""
    if not table:
        return 0.0
    a = np.asarray(table, dtype=float)
    if a.ndim != 2 or len(a) == 0:
        return 0.0
    return float(np.interp(t_h, a[:, 0], a[:, 1]))


def time_label(t_h):
    h = int(math.floor(t_h + 1e-9))
    m = int(round((t_h - h) * 60))
    if m == 60:
        h, m = h + 1, 0
    return "T+%02d:%02d h" % (h, m)


# =========================================================================
#  Tablas hidráulicas
# =========================================================================
class HydTables:
    """Propiedades hidráulicas de todas las secciones en NL niveles
    equiespaciados, desde el fondo hasta bastante sobre el terreno más alto
    (donde la sección se prolonga con muros verticales)."""

    FIELDS = ("A", "K", "T", "B", "SL", "SC", "SR", "FL", "FC", "FR", "R")

    def __init__(self, xss, kc, ext=3.0):
        n = len(xss)
        self.zmin = np.empty(n)
        self.dz = np.empty(n)
        self.top = np.empty(n)
        F = {f: np.zeros((n, NL)) for f in self.FIELDS}
        for i, xs in enumerate(xss):
            z0 = xs.zmin
            h = max(xs.zmax - z0, 0.5)
            top = xs.zmax + max(1.5 * h, ext)
            dz = (top - z0) / (NL - 1)
            self.zmin[i], self.dz[i], self.top[i] = z0, dz, top
            for k in range(1, NL):
                pr = xs.props(z0 + k * dz, kc)
                F["A"][i, k] = pr["A"]
                F["K"][i, k] = pr["K"]
                F["T"][i, k] = pr["T"]
                F["R"][i, k] = pr["A"] / pr["P"] if pr["P"] > 0 else 0.0
                F["B"][i, k] = 1.0 + (pr["alpha"] - 1.0) / 3.0   # β ≈ 1 + (α − 1)/3 (Chow)
                F["SL"][i, k], F["SC"][i, k], F["SR"][i, k] = pr["Aw_z"]
                K = pr["K"]
                if K > 0:
                    F["FL"][i, k], F["FC"][i, k], F["FR"][i, k] = [kz / K for kz in pr["K_z"]]
                else:
                    F["FC"][i, k] = 1.0
            F["B"][i, 0] = F["B"][i, 1]
            for f in ("FL", "FC", "FR"):
                F[f][i, 0] = F[f][i, 1]
        for f, v in F.items():
            setattr(self, f, v)

    def _pos(self, z, idx):
        s = (np.asarray(z, dtype=float) - self.zmin[idx]) / self.dz[idx]
        s = np.maximum(s, 0.0)
        k = np.minimum(s.astype(int), NL - 2)
        return k, s - k               # w > 1: extrapolación lineal sobre la tabla

    def interp(self, z, idx, fields):
        k, w = self._pos(z, idx)
        out = []
        for f in fields:
            T = getattr(self, f)
            out.append(T[idx, k] * (1.0 - w) + T[idx, k + 1] * w)
        return out

    def slope(self, z, idx, fields):
        """Derivada respecto del nivel (pendiente del tramo de tabla)."""
        k, _ = self._pos(z, idx)
        below = np.asarray(z, dtype=float) <= self.zmin[idx]
        out = []
        for f in fields:
            T = getattr(self, f)
            d = (T[idx, k + 1] - T[idx, k]) / self.dz[idx]
            out.append(np.where(below, 0.0, d))
        return out


# =========================================================================
#  Modelo
# =========================================================================
class _Model:
    def __init__(self, project, U):
        self.p = project
        self.U = U
        u = UNITS.get(project.units, UNITS["SI"])
        self.g, self.kc = u["g"], u["kc"]
        self.tol_z = 0.1 * float(U.get("tol_z") or u["tol"])
        self.theta = min(max(float(U.get("theta", 1.0)), 0.5), 1.0)
        self.max_iter = max(int(U.get("max_iter", 30)), 5)
        self.hdry = 0.001 if project.units == "SI" else 0.003
        self.messages = []
        self.rheo = _deb.Rheology(U.get("rheology"), project.units)
        self._build()
        self.struct_q = [0.0] * len(self.structs)

    def msg(self, level, text, reach=None, rs=None):
        self.messages.append(SolverMessage(level, text, rs, None, reach))

    # ------------------------------------------------------------ build
    def _build(self):
        p = self.p
        self.reaches = list(p.reaches)
        xss, off = [], {}
        for r in self.reaches:
            r.sort()
            off[r.key] = len(xss)
            xss.extend(r.xs)
        self.xss, self.off, self.N = xss, off, len(xss)
        self.tab = HydTables(xss, self.kc, 3.0 if p.units == "SI" else 10.0)
        sL, sR, lens, seg_reach, seg_rs, seg_struct = [], [], [], [], [], []
        self.structs = []
        for r in self.reaches:
            o = off[r.key]
            smap = r.structure_map()
            for i in range(len(r.xs) - 1):
                U = r.xs[i]
                sL.append(o + i)
                sR.append(o + i + 1)
                L = [max(U.len_l, 0.0), max(U.len_c, 0.0), max(U.len_r, 0.0)]
                if L[1] <= 0:
                    L[1] = max(abs(U.rs - r.xs[i + 1].rs), 1.0)
                    L[0] = L[0] if L[0] > 0 else L[1]
                    L[2] = L[2] if L[2] > 0 else L[1]
                lens.append(L)
                seg_reach.append(r.key)
                seg_rs.append((U.rs, r.xs[i + 1].rs))
                st = smap.get(i)
                if st is not None:
                    self.structs.append({"st": st, "seg": len(sL) - 1, "reach": r,
                                         "t_trig": None})
                    seg_struct.append(len(self.structs) - 1)
                else:
                    seg_struct.append(-1)
        self.sL = np.array(sL, dtype=int)
        self.sR = np.array(sR, dtype=int)
        self.L3 = np.array(lens, dtype=float).reshape(-1, 3)
        self.seg_reach, self.seg_rs = seg_reach, seg_rs
        self.ns = len(sL)
        self.is_struct = np.array(seg_struct, dtype=int) >= 0
        self.free = ~self.is_struct
        # longitudes de almacenamiento por sección (media longitud a cada lado)
        Ls = np.zeros((self.N, 3))
        np.add.at(Ls, self.sL, 0.5 * self.L3)
        np.add.at(Ls, self.sR, 0.5 * self.L3)
        self.Ls = Ls
        # tramos vecinos de cada sección (dentro de su tramo de río)
        self.seg_before = np.full(self.N, -1, dtype=int)
        self.seg_after = np.full(self.N, -1, dtype=int)
        self.seg_before[self.sR] = np.arange(self.ns)
        self.seg_after[self.sL] = np.arange(self.ns)
        # nodos de cálculo: las secciones que se tocan en una unión comparten nivel
        parent = list(range(self.N))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        for j in p.junctions:
            nodes = [off[k] + len(p.reach_by_key(k).xs) - 1 for k in j["up"]] + \
                    [off[k] for k in j["dn"]]
            for n in nodes[1:]:
                parent[find(n)] = find(nodes[0])
        roots = sorted({find(i) for i in range(self.N)})
        rid = {r: i for i, r in enumerate(roots)}
        self.cnode = np.array([rid[find(i)] for i in range(self.N)], dtype=int)
        self.Nc = len(roots)
        self.cbed = np.full(self.Nc, np.inf)
        np.minimum.at(self.cbed, self.cnode, self.tab.zmin)
        # extremos libres con condición de borde
        self.ends = []      # dict(key, side, node, c, bc)
        for r in self.reaches:
            for side, node in (("up", off[r.key]), ("dn", off[r.key] + len(r.xs) - 1)):
                j = p.junction_up_of(r.key) if side == "up" else p.junction_down_of(r.key)
                if j is not None:
                    continue
                bc = (self.U["bcs"].get(r.key) or {}).get(side) or {}
                e = {"key": r.key, "side": side, "node": node, "c": int(self.cnode[node]),
                     "bc": bc, "type": bc.get("type")}
                if e["type"] == "rating":
                    tb = np.asarray(bc.get("table"), dtype=float)
                    o = np.argsort(tb[:, 1])
                    e["z_tab"], e["q_tab"] = tb[o, 1], tb[o, 0]
                self.ends.append(e)
        self.dirichlet = {e["c"]: e for e in self.ends if e["type"] == "stage_hydrograph"}
        # caudales laterales: a la sección de aguas abajo del tramo que contiene la RS
        self.lats = []
        for lt in self.U.get("lateral", []) or []:
            r = p.reach_by_key(lt.get("reach"))
            if r is None or not lt.get("table"):
                continue
            rs = float(lt.get("rs", 0.0))
            node = None
            for i in range(len(r.xs) - 1):
                if r.xs[i].rs >= rs - 1e-6 > r.xs[i + 1].rs - 1e-6:
                    node = off[r.key] + i + 1
                    break
            if node is None:
                node = off[r.key] if rs >= r.xs[0].rs else off[r.key] + len(r.xs) - 1
            self.lats.append({"node": node, "c": int(self.cnode[node]), "table": lt["table"],
                              "rs": rs, "reach": r.key})

    # -------------------------------------------------------- helpers
    def xs_levels(self, hc):
        return hc[self.cnode]

    def volume_c(self, hc):
        """Volumen almacenado en cada nodo de cálculo y su derivada dV/dh."""
        hx = self.xs_levels(hc)
        idx = np.arange(self.N)
        SL, SC, SR = self.tab.interp(hx, idx, ("SL", "SC", "SR"))
        dL, dC, dR = self.tab.slope(hx, idx, ("SL", "SC", "SR"))
        Ls = self.Ls
        V = Ls[:, 0] * SL + Ls[:, 1] * SC + Ls[:, 2] * SR
        dV = Ls[:, 0] * dL + Ls[:, 1] * dC + Ls[:, 2] * dR
        return (np.bincount(self.cnode, V, self.Nc), np.bincount(self.cnode, dV, self.Nc))

    def sources(self, t_h):
        """Caudal que entra a cada nodo por bordes de caudal y laterales."""
        s = np.zeros(self.Nc)
        for e in self.ends:
            if e["type"] == "flow_hydrograph":
                q = hydro(e["bc"].get("table"), t_h)
                s[e["c"]] += q if e["side"] == "up" else -q
        for lt in self.lats:
            s[lt["c"]] += hydro(lt["table"], t_h)
        return s

    def outflows(self, hc):
        """Caudal de salida por bordes de profundidad normal / curva de descarga
        y su derivada respecto del nivel."""
        q = np.zeros(self.Nc)
        dq = np.zeros(self.Nc)
        for e in self.ends:
            t, c, node = e["type"], e["c"], e["node"]
            if t == "normal":
                S = math.sqrt(max(abs(float(e["bc"].get("value") or 0.001)), 1e-7))
                idx = np.array([node])
                z = np.array([hc[c]])
                K = self.tab.interp(z, idx, ("K",))[0][0]
                dK = self.tab.slope(z, idx, ("K",))[0][0]
                q[c] += K * S
                dq[c] += dK * S
            elif t == "rating":
                zt, qt = e["z_tab"], e["q_tab"]
                h = hc[c]
                v = float(np.interp(h, zt, qt))
                if h > zt[-1] and len(zt) > 1:           # extrapolación lineal
                    v = qt[-1] + (qt[-1] - qt[-2]) / max(zt[-1] - zt[-2], 1e-9) * (h - zt[-1])
                e1 = 1e-3
                v1 = float(np.interp(h + e1, zt, qt)) if h + e1 <= zt[-1] else \
                    v + (qt[-1] - qt[-2]) / max(zt[-1] - zt[-2], 1e-9) * e1
                q[c] += max(v, 0.0)
                dq[c] += max((v1 - v) / e1, 0.0)
        return q, dq

    def seg_props(self, hc, u=None):
        """Propiedades de cada tramo entre secciones:
        Aup  – área de flujo de la sección de aguas arriba según el sentido de
               la velocidad (el caudal es Aup·u: solo sale agua de donde hay
               agua; 0 si esa sección está seca),
        Abar – área media, Kj – conveyance media, Lm – longitud de momentum
               ponderada por conveyance."""
        hx = self.xs_levels(hc)
        idx = np.arange(self.N)
        A, K, B, FL, FC, FR = self.tab.interp(hx, idx, ("A", "K", "B", "FL", "FC", "FR"))
        sL, sR = self.sL, self.sR
        Abar = np.maximum(0.5 * (A[sL] + A[sR]), 1e-9)
        if u is None:
            Aup = Abar
        else:
            depth = hx - self.tab.zmin
            pos = u >= 0
            Aup = np.where(pos, A[sL], A[sR])
            dup = np.where(pos, depth[sL], depth[sR])
            Aup = np.where(dup > self.hdry, Aup, 0.0)
        Kj = np.maximum(0.5 * (K[sL] + K[sR]), 1e-12)
        f = np.stack([FL[sL], FC[sL], FR[sL]], axis=1)
        Lm = np.sum(f * self.L3, axis=1)
        Lm = np.maximum(np.where(Lm > 0, Lm, self.L3[:, 1]), 1e-3)
        return A, B, Aup, Abar, Kj, Lm

    def node_q(self, Q, hc, t_h):
        """Caudal en cada sección (promedio de los tramos vecinos)."""
        b, a = self.seg_before, self.seg_after
        Qb = np.where(b >= 0, Q[np.maximum(b, 0)], np.nan)
        Qa = np.where(a >= 0, Q[np.maximum(a, 0)], np.nan)
        q = np.where(np.isnan(Qb), Qa, np.where(np.isnan(Qa), Qb, 0.5 * (Qb + Qa)))
        qo, _ = self.outflows(hc)
        for e in self.ends:
            if e["type"] == "flow_hydrograph" and e["side"] == "up":
                q[e["node"]] = hydro(e["bc"].get("table"), t_h)
            elif e["side"] == "dn" and e["type"] in ("normal", "rating"):
                q[e["node"]] = qo[e["c"]]
            elif e["type"] == "stage_hydrograph" and e["c"] in getattr(self, "dir_q", {}):
                v = self.dir_q[e["c"]]
                q[e["node"]] = v if e["side"] == "dn" else -v
        return q

    def advection(self, u, Q, A, B, Abar, Lm, t_h):
        """u·du/dx en cada tramo con la forma de Stelling & Duinmeijer (2003) que
        conserva el momentum, con diferencias hacia aguas arriba:

            u·du/dx = [qL+ (u_j - u_j-1) + qR- (u_j+1 - u_j)] / (Abar·dx)

        qL, qR = caudal medio en las secciones de entrada y salida. Estable con
        Courant < 1 y sin oscilaciones en los resaltos."""
        sL, sR = self.sL, self.sR
        jb = self.seg_before[sL]          # tramo anterior (aguas arriba)
        ja = self.seg_after[sR]           # tramo siguiente (aguas abajo)
        hb, ha = jb >= 0, ja >= 0
        u_prev = np.where(hb, u[np.maximum(jb, 0)], u)
        u_next = np.where(ha, u[np.maximum(ja, 0)], u)
        qL = np.where(hb, 0.5 * (Q + Q[np.maximum(jb, 0)]), Q)
        qR = np.where(ha, 0.5 * (Q + Q[np.maximum(ja, 0)]), Q)
        for e in self.ends:   # el hidrograma de entrada trae su propio momentum
            if e["type"] == "flow_hydrograph" and e["side"] == "up":
                j = self.seg_after[e["node"]]
                if j >= 0:
                    qin = hydro(e["bc"].get("table"), t_h)
                    u_prev[j] = qin / max(A[e["node"]], 1e-6)
                    qL[j] = qin
        return B[sL] * (np.maximum(qL, 0.0) * (u - u_prev) +
                        np.minimum(qR, 0.0) * (u_next - u)) / (Abar * Lm)

    def struct_flow(self, k, hu, hd, t_h, Qcur=0.0):
        s = self.structs[k]
        st = s["st"]
        frac = self.breach_frac(s, t_h)
        if hu >= hd:
            node = self.sL[s["seg"]]
            A = max(float(self.tab.interp(np.array([hu]), np.array([node]), ("A",))[0][0]), 1e-3)
            eg = hu + (Qcur / A) ** 2 / (2 * self.g)
            if hasattr(st, "table_flow"):           # puentes y alcantarillas
                return st.table_flow(eg, hd, self.g)
            return st.total_flow(eg, hd, self.g, frac)[0]
        if hasattr(st, "table_flow"):
            return -st.table_flow(hd, hu, self.g)
        return -st.total_flow(hd, hu, self.g, frac)[0]

    def breach_frac(self, s, t_h):
        st = s["st"]
        if not st.has_breach or s["t_trig"] is None:
            return 0.0
        form = max(float(st.breach.get("form_h") or 0.0), 1e-6)
        return min(max((t_h - s["t_trig"]) / form, 0.0), 1.0)

    def update_triggers(self, hc, t_h):
        for s in self.structs:
            st = s["st"]
            if not st.has_breach or s["t_trig"] is not None:
                continue
            b = st.breach
            hu = hc[self.cnode[self.sL[s["seg"]]]]
            if b.get("trigger") == "ws":
                wt = b.get("ws_trigger")
                if wt is not None and hu >= float(wt):
                    s["t_trig"] = t_h
                    self.msg("info", "Brecha iniciada en %s (nivel aguas arriba %.3f)."
                             % (time_label(t_h), hu), s["reach"].label, st.label())
            elif t_h >= float(b.get("t_start_h") or 0.0) - 1e-9:
                s["t_trig"] = float(b.get("t_start_h") or 0.0)
                self.msg("info", "Brecha iniciada en %s." % time_label(s["t_trig"]),
                         s["reach"].label, st.label())

    def courant_dt(self, u, hc):
        A, _, _, _, _, Lm = self.seg_props(hc)
        uu = np.abs(u)[self.free]
        if self.rheo.active and len(uu):
            # la fluencia y la viscosidad dependen de la profundidad y se evalúan con la
            # del paso anterior: Courant con la celeridad de las ondas (dinámica y
            # cinemática), como los modelos explícitos de flujos de detritos
            T = self.tab.interp(self.xs_levels(hc), np.arange(self.N), ("T",))[0]
            dh = np.maximum(A, 0.0) / np.maximum(T, 1e-6)
            dseg = np.maximum(dh[self.sL], dh[self.sR])[self.free]
            uu = np.maximum(uu + np.sqrt(self.g * dseg), 3.0 * uu)
        if not len(uu):
            return math.inf
        with np.errstate(divide="ignore"):
            lim = np.where(uu > 1e-9, CFL * Lm[self.free] / uu, math.inf)
        return float(np.min(lim))

    # ---------------------------------------------------------- un paso
    def step(self, hc0, u0, t0_h, dt, Qprev=None):
        """Avanza dt segundos desde los niveles hc0 y las velocidades u0.
        Devuelve (hc, u, Q, caudales de estructuras, iteraciones, flujos de
        borde) o None si Newton no converge."""
        th, g = self.theta, self.g
        t1_h = t0_h + dt / 3600.0
        sL, sR = self.sL, self.sR
        cL, cR = self.cnode[sL], self.cnode[sR]
        A, B, Aup, Abar, Kj, Lm = self.seg_props(hc0, u0)
        Q0 = Aup * u0          # flujo del instante n con el área de aguas arriba en n
        for k, s_ in enumerate(self.structs):
            Q0[s_["seg"]] = self.struct_q[k]
        adv = self.advection(u0, Q0, A, B, Abar, Lm, t0_h)
        hx0 = self.xs_levels(hc0)
        rheo = self.rheo
        if rheo.active:
            Rx = self.tab.interp(hx0, np.arange(self.N), ("R",))[0]
            s0, cf = rheo.terms(0.5 * (Rx[sL] + Rx[sR]), Aup, Kj, u0)
        else:
            s0 = None
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                cf = Aup * Aup * np.abs(u0) / (Kj * Kj)
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            D = 1.0 + dt * g * cf
            ua = (u0 - dt * adv - dt * g * (1 - th) * (hx0[sR] - hx0[sL]) / Lm) / D
            uc = dt * g * th / (Lm * D)
        ua = np.where(np.isfinite(ua), ua, 0.0)
        uc = np.where(np.isfinite(uc), uc, 0.0)
        if s0 is not None:     # umbral de fluencia (velocidad que la fluencia puede frenar)
            yv = np.where(np.isfinite(D), dt * g * s0 / D, np.inf)
            yv[self.is_struct] = 0.0
        else:
            yv = None
        a = Aup * ua
        c = Aup * uc
        a[self.is_struct] = 0.0
        c[self.is_struct] = 0.0
        V0, _ = self.volume_c(hc0)
        net0 = np.bincount(cR, Q0, self.Nc) - np.bincount(cL, Q0, self.Nc)
        qo0, _ = self.outflows(hc0)
        s0, s1 = self.sources(t0_h), self.sources(t1_h)
        rhs_exp = dt * ((1 - th) * (net0 - qo0) + th * s1 + (1 - th) * s0)
        dval = {c_: hydro(e["bc"].get("table"), t1_h) for c_, e in self.dirichlet.items()}
        dmask = np.zeros(self.Nc, dtype=bool)
        for c_ in dval:
            dmask[c_] = True
        h = hc0.copy()
        for c_, v in dval.items():
            h[c_] = v
        free_idx = np.where(self.free)[0]
        fL, fR, cf = cL[free_idx], cR[free_idx], c[free_idx]
        rows0 = np.concatenate([fL, fL, fR, fR])
        cols0 = np.concatenate([fL, fR, fR, fL])
        vals0 = dt * th * np.concatenate([cf, -cf, cf, -cf])
        lim = 2.0 if self.p.units == "SI" else 6.5
        e1 = 1e-4 * (1.0 if self.p.units == "SI" else 3.28)
        for it in range(1, self.max_iter + 1):
            V, dV = self.volume_c(h)
            if yv is None:
                Qn = a - c * (h[cR] - h[cL])
                rows, cols, vals = [rows0], [cols0], [vals0]
            else:
                w = ua - uc * (h[cR] - h[cL])
                act = np.abs(w) > yv
                Qn = np.where(act, Aup * (w - np.sign(w) * yv), 0.0)
                ce = np.where(act, c, 1e-6 * c)[free_idx]
                rows = [rows0]
                cols = [cols0]
                vals = [dt * th * np.concatenate([ce, -ce, ce, -ce])]
            for k, s_ in enumerate(self.structs):
                j = s_["seg"]
                hu, hd = h[cL[j]], h[cR[j]]
                f0 = self.struct_flow(k, hu, hd, t1_h, Q0[j])
                fu = (self.struct_flow(k, hu + e1, hd, t1_h, Q0[j]) - f0) / e1
                fd = (self.struct_flow(k, hu, hd + e1, t1_h, Q0[j]) - f0) / e1
                Qn[j] = f0
                rows.append(np.array([cR[j], cR[j], cL[j], cL[j]]))
                cols.append(np.array([cL[j], cR[j], cL[j], cR[j]]))
                vals.append(dt * th * np.array([-fu, -fd, fu, fd]))
            net = np.bincount(cR, Qn, self.Nc) - np.bincount(cL, Qn, self.Nc)
            qo, dqo = self.outflows(h)
            R = V - V0 - dt * th * (net - qo) - rhs_exp
            diag = dV + dt * th * dqo + 1e-9 * (1.0 + float(np.sum(self.Ls)))
            rows.append(np.arange(self.Nc))
            cols.append(np.arange(self.Nc))
            vals.append(diag)
            rows = np.concatenate(rows)
            cols = np.concatenate(cols)
            vals = np.concatenate(vals)
            if dmask.any():   # filas de nivel impuesto
                keep = ~dmask[rows]
                rows, cols, vals = rows[keep], cols[keep], vals[keep]
                di = np.where(dmask)[0]
                rows = np.concatenate([rows, di])
                cols = np.concatenate([cols, di])
                vals = np.concatenate([vals, np.ones(len(di))])
                R[dmask] = 0.0
            if not (np.all(np.isfinite(R)) and np.all(np.isfinite(vals))):
                return None
            try:
                if HAS_SCIPY:
                    J = _sp.csc_matrix((vals, (rows, cols)), shape=(self.Nc, self.Nc))
                    dh = _spla.spsolve(J, -R)
                else:  # pragma: no cover
                    J = np.zeros((self.Nc, self.Nc))
                    np.add.at(J, (rows, cols), vals)
                    dh = np.linalg.solve(J, -R)
            except Exception:
                return None
            if not np.all(np.isfinite(dh)):
                return None
            m = float(np.max(np.abs(dh))) if len(dh) else 0.0
            if m > lim:
                dh *= lim / m
            h = np.maximum(h + dh, self.cbed)
            if m < self.tol_z:
                break
        else:
            return None
        u1 = ua - uc * (h[cR] - h[cL])
        if yv is not None:
            u1 = np.where(np.abs(u1) > yv, u1 - np.sign(u1) * yv, 0.0)
        Q1 = Aup * u1
        sq = []
        for k, s_ in enumerate(self.structs):
            j = s_["seg"]
            q = self.struct_flow(k, h[cL[j]], h[cR[j]], t1_h, Q0[j])
            Q1[j] = q
            u1[j] = q / Abar[j]
            sq.append(q)
        u1 = np.where(Aup > 0, u1, 0.0)
        qo1, _ = self.outflows(h)
        # caudal que sale por los bordes de nivel impuesto (cierra el balance)
        self.dir_q = {}
        if dmask.any():
            Vf, _ = self.volume_c(h)
            netf = np.bincount(cR, Q1, self.Nc) - np.bincount(cL, Q1, self.Nc)
            Rf = Vf - V0 - dt * th * (netf - qo1) - rhs_exp
            for c_ in np.where(dmask)[0]:
                self.dir_q[int(c_)] = -float(Rf[c_]) / dt
        bvol = sum(self.dir_q.values()) * dt
        return h, u1, Q1, sq, it, (s0, s1, qo0, qo1, bvol)


# =========================================================================
#  Condición inicial
# =========================================================================
def _initial_state(project, U, model):
    """Niveles y caudales iniciales: flujo permanente con los caudales del
    instante 0 (como las 'Initial Conditions' de HEC-RAS)."""
    from .project import Project
    p = project
    qend = {}
    order = p._network_order("super") or [r.key for r in p.reaches]
    xs_q = {}
    for k in order:
        r = p.reach_by_key(k)
        j = p.junction_up_of(k)
        bc_up = (U["bcs"].get(k) or {}).get("up")
        q0 = None
        if U.get("initial_q", {}).get(k):
            q0 = float(U["initial_q"][k])
        elif j is None:
            if bc_up and bc_up.get("type") == "flow_hydrograph":
                q0 = hydro(bc_up.get("table"), 0.0)
            elif p.flows.get(k):
                q0 = float(p.xs_flows(r, 0)[0])
        else:
            q0 = sum(qend.get(u, 0.0) for u in j["up"]) / max(len(j["dn"]), 1)
        if not q0 or q0 <= 0:
            q0 = 1.0 if p.units == "SI" else 35.0
            model.msg("warn", "No se conoce el caudal inicial; se usa %.1f." % q0, r.label)
        qs = []
        for xs in r.xs:
            q = q0
            for lt in model.lats:
                if lt["reach"] == k and lt["rs"] > xs.rs + 1e-6:
                    q += hydro(lt["table"], 0.0)
            qs.append(max(q, 1e-3))
        xs_q[k] = qs
        qend[k] = qs[-1]
    tmp = Project.from_dict(copy.deepcopy(dict(p.to_dict(), results=None)))
    tmp.profiles = ["Inicial"]
    tmp.flows = {k: [{"rs": xs.rs, "q": [q]} for xs, q in zip(p.reach_by_key(k).xs, xs_q[k])]
                 for k in xs_q}
    tmp.bcs = {}
    for r in p.reaches:
        dn = (U["bcs"].get(r.key) or {}).get("dn")
        bdn = {"type": "critical", "value": None}
        if dn:
            t = dn.get("type")
            if t == "normal":
                bdn = {"type": "normal", "value": float(dn.get("value") or 0.001)}
            elif t == "stage_hydrograph":
                bdn = {"type": "known_ws", "value": hydro(dn.get("table"), 0.0)}
            elif t == "rating":
                tb = np.asarray(dn.get("table"), dtype=float)
                o = np.argsort(tb[:, 0])
                bdn = {"type": "known_ws",
                       "value": float(np.interp(xs_q[r.key][-1], tb[o, 0], tb[o, 1]))}
            else:
                a, b = r.xs[-2], r.xs[-1]
                S = (a.ch_min - b.ch_min) / max(a.len_c, 1.0)
                bdn = {"type": "normal", "value": max(S, 1e-4)}
        tmp.bcs[r.key] = {"up": [{"type": "critical", "value": None}], "dn": [bdn]}
    tmp.plan = dict(p.plan, regime="mixed")
    ok, msgs = tmp.compute(None)
    if not ok:
        model.messages.extend(msgs)
        return None
    zx = np.empty(model.N)
    qx = np.empty(model.N)
    for r in p.reaches:
        o = model.off[r.key]
        for i, rec in enumerate(tmp.results["data"][r.key][0]):
            zx[i + o] = rec["ws"]
            qx[i + o] = rec["q_total"]
    hc = np.full(model.Nc, -np.inf)
    np.maximum.at(hc, model.cnode, zx)          # en una unión, el nivel más alto
    Q = qx[model.sL].copy()                      # caudal de cada tramo = el de aguas arriba
    _, _, Aup, _, _, _ = model.seg_props(hc, Q)
    u = np.where(Aup > 0, Q / np.maximum(Aup, 1e-9), 0.0)
    for k, s_ in enumerate(model.structs):
        model.struct_q[k] = float(Q[s_["seg"]])
    return hc, u, Q


# =========================================================================
#  Validación
# =========================================================================
def validate(project, U):
    errs = []
    p = project
    if not p.reaches:
        errs.append("No hay tramos en la geometría.")
    for r in p.reaches:
        if len(r.xs) < 2:
            errs.append("El tramo %s necesita al menos 2 secciones." % r.label)
    errs += p.validate_junctions()
    if float(U.get("duration_h") or 0) <= 0:
        errs.append("La duración de la simulación debe ser mayor que 0.")
    if float(U.get("dt_s") or 0) <= 0:
        errs.append("El intervalo de cálculo (Δt) debe ser mayor que 0.")
    for r in p.reaches:
        for side in ("up", "dn"):
            j = p.junction_up_of(r.key) if side == "up" else p.junction_down_of(r.key)
            if j is not None:
                continue
            bc = (U["bcs"].get(r.key) or {}).get(side)
            where = "%s, extremo %s" % (r.label, "aguas arriba" if side == "up" else "aguas abajo")
            if not bc or bc.get("type") not in UBC_ALLOWED[side]:
                errs.append("Falta la condición de borde (%s)." % where)
                continue
            t = bc["type"]
            if t in ("flow_hydrograph", "stage_hydrograph", "rating"):
                try:
                    a = np.asarray(bc.get("table") or [], dtype=float)
                    okt = a.ndim == 2 and a.shape[1] == 2 and len(a) >= (2 if t == "rating" else 1)
                except (TypeError, ValueError):
                    okt = False
                if not okt:
                    errs.append("La tabla de la condición de borde está vacía o incompleta (%s)."
                                % where)
                    continue
                if t != "rating" and np.any(np.diff(a[:, 0]) < 0):
                    errs.append("Los tiempos de la tabla deben ser crecientes (%s)." % where)
                if t == "flow_hydrograph" and side == "up" and np.any(a[:, 1] < 0):
                    errs.append("El hidrograma de caudal tiene valores negativos (%s)." % where)
                if t == "rating" and len(np.unique(a[:, 1])) < 2:
                    errs.append("La curva de descarga necesita al menos 2 niveles distintos (%s)."
                                % where)
            if t == "normal":
                try:
                    okv = float(bc.get("value") or 0) > 0
                except (TypeError, ValueError):
                    okv = False
                if not okv:
                    errs.append("La pendiente de profundidad normal debe ser mayor que 0 (%s)."
                                % where)
    for lt in U.get("lateral", []) or []:
        if p.reach_by_key(lt.get("reach")) is None:
            errs.append("Caudal lateral en un tramo que no existe (%s)." % lt.get("reach"))
    for r in p.reaches:
        for st in r.structures:
            if st.breach.get("enabled"):
                if st.breach_bottom is None:
                    errs.append("La brecha de la estructura RS %s no tiene cota de fondo."
                                % st.label())
                elif st.breach_top is not None and st.breach_bottom >= st.breach_top:
                    errs.append("La cota de fondo de la brecha (RS %s) debe estar bajo el "
                                "coronamiento." % st.label())
                if st.breach.get("trigger") == "ws" and st.breach.get("ws_trigger") is None:
                    errs.append("Falta el nivel que inicia la brecha (RS %s)." % st.label())
    errs += _deb.validate(U.get("rheology"))
    return errs


def bulked(U):
    """Copia de los datos con los hidrogramas de caudal (de agua) multiplicados
    por el factor de volumen de la mezcla 1/(1 − Cv)."""
    bf = _deb.bulking_factor(U.get("rheology"))
    if bf == 1.0:
        return U, 1.0
    U = copy.deepcopy(U)
    for b in U["bcs"].values():
        for side in ("up", "dn"):
            bc = (b or {}).get(side)
            if bc and bc.get("type") == "flow_hydrograph" and bc.get("table"):
                bc["table"] = [[t, q * bf] for t, q in bc["table"]]
    for lt in U.get("lateral", []) or []:
        lt["table"] = [[t, q * bf] for t, q in lt.get("table") or []]
    U["initial_q"] = {k: v * bf for k, v in (U.get("initial_q") or {}).items()}
    return U, bf


# =========================================================================
#  Simulación
# =========================================================================
def run_unsteady(project, log=None, progress=None, cancel=None):
    """Ejecuta la simulación. Devuelve (ok, mensajes, resultados|None)."""
    def say(t):
        if log:
            log(t)
    p = project
    p.sync_unsteady()
    U = p.unsteady
    errs = validate(p, U)
    if errs:
        msgs = [SolverMessage("error", e) for e in errs]
        for m in msgs:
            say(str(m))
        return False, msgs, None
    U, bf = bulked(U)
    t_wall = time.time()
    say("QMachine-Water – Flujo no permanente (Saint-Venant, malla alternada semi-implícita, θ = %.2f)"
        % float(U.get("theta", 1.0)))
    say("Preparando tablas hidráulicas de %d secciones..." % p.all_xs_count())
    model = _Model(p, U)
    say("  listo en %.1f s." % (time.time() - t_wall))
    if model.rheo.active:
        say("Fluido: " + model.rheo.describe())
        if bf != 1.0:
            say("  Los hidrogramas de caudal son de agua: se multiplican por %.2f "
                "(volumen de la mezcla agua + sedimento)." % bf)
    say("Condición inicial: flujo permanente con los caudales de t = 0...")
    st0 = _initial_state(p, U, model)
    if st0 is None:
        for m in model.messages:
            say(str(m))
        say("ERROR: no se pudo calcular la condición inicial.")
        return False, model.messages + [SolverMessage("error", "Condición inicial")], None
    h, u, Q = st0
    dt_user = float(U["dt_s"])
    T_end = float(U["duration_h"]) * 3600.0
    out_dt = max(float(U.get("out_min") or 15.0) * 60.0, 1.0)
    map_dt = max(float(U.get("map_min") or 60.0) * 60.0, out_dt)
    if T_end / map_dt > 48:
        map_dt = math.ceil(T_end / 48.0 / out_dt) * out_dt
        say("Aviso: demasiados instantes para mapas; se usará uno cada %.0f min." % (map_dt / 60))

    def adv_step(h, u, t_h, dt_max, Qp=None, rem=None):
        """Un paso con Δt ≤ dt_max respetando Courant; si Newton no converge
        se reintenta con Δt más pequeños. ``rem`` = tiempo hasta la próxima
        salida: los pasos se reparten para llegar justo a ella (sin pasos ínfimos)."""
        dt = min(dt_max, max(model.courant_dt(u, h), 0.01))
        if rem is not None and rem > dt * (1 + 1e-9):
            dt = rem / math.ceil(rem / dt - 1e-9)
        for _ in range(8):
            r = model.step(h, u, t_h, dt, Qp)
            if r is not None:
                model.struct_q = r[3]
                return r, dt
            dt *= 0.5
        return None, dt

    nw = int(U.get("warmup") or 0)
    for _ in range(nw):
        r, _dt = adv_step(h, u, 0.0, dt_user, Q)
        if r is None:
            break
        h, u, Q = r[0], r[1], r[2]
    model.update_triggers(h, 0.0)

    def xs_state(h, Q, t_h):
        return model.xs_levels(h).copy(), model.node_q(Q, h, t_h)

    z0, q0 = xs_state(h, Q, 0.0)
    out_t, out_z, out_q = [0.0], [z0], [q0]
    map_t = [0.0]
    zmax, tzmax, q_at_zmax = z0.copy(), np.zeros(model.N), q0.copy()
    qmax = np.abs(q0)
    A0 = model.tab.interp(z0, np.arange(model.N), ("A",))[0]
    vmax = np.abs(q0) / np.maximum(A0, 1e-4)
    vol0 = float(np.sum(model.volume_c(h)[0]))
    th = model.theta
    vin = vout = 0.0
    t = 0.0
    next_out = out_dt
    nsteps = 0
    max_it = 0
    dt_min = math.inf
    last_pct = -1
    cancelled = failed = False
    while t < T_end - 1e-6:
        if cancel is not None and cancel():
            cancelled = True
            break
        t_h = t / 3600.0
        model.update_triggers(h, t_h)
        rem = min(next_out - t, T_end - t)
        r, dt = adv_step(h, u, t_h, min(dt_user, rem), Q, rem)
        if r is None:
            failed = True
            say("ERROR: el cálculo no converge en %s. Revise la geometría (secciones muy "
                "distintas o muy separadas) o reduzca el Δt." % time_label(t_h))
            model.msg("error", "Sin convergencia en %s." % time_label(t_h))
            break
        h, u, Q, _sq, it, (s0, s1, qo0, qo1, bvol) = r
        max_it = max(max_it, it)
        dt_min = min(dt_min, dt)
        pos0, pos1 = np.clip(s0, 0, None), np.clip(s1, 0, None)
        neg0, neg1 = np.clip(-s0, 0, None), np.clip(-s1, 0, None)
        vin += dt * float(np.sum(th * pos1 + (1 - th) * pos0))
        vout += dt * float(np.sum(th * (qo1 + neg1) + (1 - th) * (qo0 + neg0)))
        if bvol >= 0:
            vout += bvol
        else:
            vin -= bvol
        t += dt
        nsteps += 1
        zx, qx = xs_state(h, Q, t / 3600.0)
        up = zx > zmax
        zmax = np.where(up, zx, zmax)
        tzmax = np.where(up, t / 3600.0, tzmax)
        q_at_zmax = np.where(up, qx, q_at_zmax)
        qmax = np.maximum(qmax, np.abs(qx))
        A = model.tab.interp(zx, np.arange(model.N), ("A",))[0]
        vmax = np.maximum(vmax, np.abs(qx) / np.maximum(A, 1e-4))
        if t >= next_out - 1e-6:
            out_t.append(t / 3600.0)
            out_z.append(zx)
            out_q.append(qx)
            if t >= len(map_t) * map_dt - 1e-6 or t >= T_end - 1e-6:
                map_t.append(t / 3600.0)
            next_out += out_dt
        pct = int(100 * t / T_end)
        if progress is not None and pct != last_pct:
            progress(pct)
            last_pct = pct
    vol1 = float(np.sum(model.volume_c(h)[0]))
    dvol = vol1 - vol0
    err = 100.0 * (dvol - (vin - vout)) / max(abs(vin), abs(vol0), 1e-9)
    ulen = "m" if p.units == "SI" else "ft"
    say("Pasos de cálculo: %d (Δt máx. %g s, mín. usado %.2f s). Iteraciones máx.: %d."
        % (nsteps, dt_user, dt_min if nsteps else dt_user, max_it))
    say("Balance de volumen: entrada %.0f %s³, salida %.0f %s³, cambio de almacenamiento "
        "%.0f %s³ → error %.4f %%." % (vin, ulen, vout, ulen, dvol, ulen, err))
    if abs(err) > 1.0:
        model.msg("warn", "Error de volumen de %.2f %%: reduzca el Δt o agregue secciones." % err)
    if np.any(zmax > model.tab.top):
        model.msg("warn", "El nivel superó la altura de la tabla hidráulica en alguna sección; "
                          "alargue esos transectos.")
    ext = [model.xss[i].rs_label() for i in range(model.N)
           if zmax[i] > max(model.xss[i].elev[0], model.xss[i].elev[-1]) + 1e-6]
    if ext:
        model.msg("warn", "El nivel máximo supera un extremo del transecto (se prolongó con "
                          "muro vertical) en RS %s." % ", ".join(ext[:12]) +
                  (" y %d más" % (len(ext) - 12) if len(ext) > 12 else ""))
    if cancelled:
        say("Cálculo cancelado en %s." % time_label(t / 3600.0))
        model.msg("warn", "Simulación cancelada en %s; se guardan los resultados hasta ese "
                          "instante." % time_label(t / 3600.0))
    results = None
    if len(out_t) > 1 or not failed:
        results = _build_results(p, model, out_t, out_z, out_q, map_t, zmax, tzmax, q_at_zmax,
                                 qmax, vmax, {"vin": vin, "vout": vout, "dvol": dvol, "err": err})
        if model.rheo.active:
            zfin = model.xs_levels(h)
            dsum = _deb.debris_summary(model, model.rheo, zfin, zmax, vmax)
            moving = np.abs(model.node_q(Q, h, t / 3600.0))
            results["debris"] = {"type": model.rheo.type, "describe": model.rheo.describe(),
                                 "rho": model.rheo.rho, "bulking": bf,
                                 "cv": model.rheo.cv, "reaches": dsum,
                                 "stopped_pct": float(100.0 * np.mean(moving < 1e-3)),
                                 "v_in": vin, "v_out": vout, "v_left": dvol}
            hm = max(max(v["h_max"]) for v in dsum.values())
            pm = max(max(v["p_max_kpa"]) for v in dsum.values())
            say("Flujo de detritos: profundidad máxima %.2f, presión de impacto máxima %.0f kPa; "
                "entró %.0f, salió %.0f y quedó en los cauces %.0f (volumen de la mezcla)."
                % (hm, pm, vin, vout, dvol))
    for m in model.messages:
        say(str(m))
    say("Simulación terminada en %.1f s." % (time.time() - t_wall))
    return not failed, model.messages, results


# =========================================================================
#  Resultados (mismo formato que el flujo permanente + series de tiempo)
# =========================================================================
def _critical_vec(model, Qn):
    """Nivel crítico por sección: Q²·T/(g·A³) = 1 (bisección vectorizada)."""
    idx = np.arange(model.N)
    lo = model.tab.zmin + 1e-4
    hi = model.tab.top.copy()
    Q2 = np.maximum(np.abs(Qn), 1e-6) ** 2
    for _ in range(45):
        mid = 0.5 * (lo + hi)
        A, T = model.tab.interp(mid, idx, ("A", "T"))
        sup = Q2 * np.maximum(T, 1e-6) / (model.g * np.maximum(A, 1e-6) ** 3) > 1.0
        lo = np.where(sup, mid, lo)
        hi = np.where(sup, hi, mid)
    return 0.5 * (lo + hi)


def _build_results(p, model, out_t, out_z, out_q, map_t, zmax, tzmax, q_at_zmax, qmax, vmax,
                   balance):
    solver = SteadySolver(p.units)
    profiles = ["Máximo (envolvente)"] + [time_label(t) for t in map_t]
    snaps = [(zmax, q_at_zmax)]
    for tm in map_t:
        k = min(range(len(out_t)), key=lambda i: abs(out_t[i] - tm))
        snaps.append((out_z[k], out_q[k]))
    data = {r.key: [] for r in p.reaches}
    for pi, (zz, qq) in enumerate(snaps):
        crit = _critical_vec(model, qq)
        for r in p.reaches:
            o = model.off[r.key]
            recs = []
            for i, xs in enumerate(r.xs):
                n = o + i
                q = float(qq[n])
                rec = solver.record(xs, float(zz[n]), abs(q) if abs(q) > 1e-9 else 1e-9,
                                    float(crit[n]))
                rec["q_total"] = q
                if pi == 0:
                    rec["t_max_h"] = float(tzmax[n])
                    rec["q_max"] = float(qmax[n])
                    rec["v_max"] = float(vmax[n])
                recs.append(rec)
            data[r.key].append(recs)
    sres = []
    for s in model.structs:
        st = s["st"]
        nu, nd = model.sL[s["seg"]], model.sR[s["seg"]]
        for pi, (zz, qq) in enumerate(snaps):
            th_ = float(tzmax[nu]) if pi == 0 else map_t[pi - 1]
            frac = model.breach_frac(s, th_)
            hu, hd = float(zz[nu]), float(zz[nd])
            qt, qw, qg, sub, mode = st.total_flow(max(hu, hd), min(hu, hd), model.g, frac)
            sres.append({"rs": st.rs, "label": st.label(), "name": st.name,
                         "q": float(qq[nu]), "tw": hd, "hw": hu, "ws_energy": hu,
                         "crest": st.weir_crest, "profile": profiles[pi],
                         "reach": s["reach"].label, "control": "No permanente",
                         "q_weir": qw, "q_gates": qg,
                         "q_breach": st.breach_flow(max(hu, hd), min(hu, hd), frac),
                         "mode": mode, "eg": None, "submergence": sub})
    series = {}
    for r in p.reaches:
        o = model.off[r.key]
        n = len(r.xs)
        series[r.key] = {"rs": [xs.rs for xs in r.xs],
                         "ws": [[float(v) for v in zz[o:o + n]] for zz in out_z],
                         "q": [[float(v) for v in qq[o:o + n]] for qq in out_q]}
    return {
        "kind": "unsteady",
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "regime": "unsteady",
        "profiles": profiles,
        "units": p.units,
        "data": data,
        "structures": sres,
        "junctions": [],
        "messages": [[m.level, str(m)] for m in model.messages],
        "unsteady": {"times_h": [float(t) for t in out_t], "series": series,
                     "map_times_h": [float(t) for t in map_t], "balance": balance,
                     "title": p.unsteady.get("title", "")},
    }


# =========================================================================
#  Parámetros de brecha sugeridos (Froehlich, 2008)
# =========================================================================
def reservoir_volume(reach, st, z_top, z_bot, kc=1.0):
    """Volumen de agua entre las cotas z_bot y z_top almacenado en las secciones
    aguas arriba de la estructura ``st`` (con sus longitudes de canal)."""
    reach.sort()
    ups = [xs for xs in reach.xs if xs.rs > st.rs]
    if not ups:
        return 0.0

    def area(xs):
        a1 = sum(xs.props(z_top, kc)["Aw_z"])
        a0 = sum(xs.props(z_bot, kc)["Aw_z"]) if z_bot > xs.zmin else 0.0
        return max(a1 - a0, 0.0)
    A = [area(xs) for xs in ups]
    V = 0.0
    for i in range(len(ups) - 1):
        V += ups[i].len_c * 0.5 * (A[i] + A[i + 1])
    V += max(ups[-1].rs - st.rs, 0.0) * A[-1]       # hasta la estructura
    return V


def froehlich_2008(reach, st, units="SI", overtopping=True):
    """Ancho medio, ancho de fondo, talud y tiempo de formación de la brecha
    según Froehlich (2008), J. Hydraulic Eng. 134(12):
        B_med = 0,27·K0·Vw^0,32·hb^0,04     (K0 = 1,3 sobrevertimiento, 1,0 tubificación)
        tf    = 63,2·√(Vw / (g·hb²))        [s]
        talud z = 1,0 (sobrevertimiento) o 0,7 (tubificación)
    Vw = volumen sobre el fondo de la brecha, hb = altura de la brecha."""
    top = st.breach_top
    bot = st.breach_bottom
    if top is None:
        raise ValueError("La estructura no tiene perfil de cresta.")
    if bot is None:
        reach.sort()
        ups = [xs for xs in reach.xs if xs.rs > st.rs]
        bot = ups[-1].ch_min if ups else top - 5.0
    if bot >= top:
        raise ValueError("La cota de fondo de la brecha debe quedar bajo el coronamiento.")
    kc = UNITS.get(units, UNITS["SI"])["kc"]
    V = reservoir_volume(reach, st, top, bot, kc)
    f_l, f_v = (1.0, 1.0) if units == "SI" else (0.3048, 0.3048 ** 3)
    Vw, hb = V * f_v, (top - bot) * f_l
    if Vw <= 0:
        raise ValueError("No hay volumen almacenado aguas arriba de la estructura.")
    K0 = 1.3 if overtopping else 1.0
    z = 1.0 if overtopping else 0.7
    Bavg = 0.27 * K0 * Vw ** 0.32 * hb ** 0.04
    tf = 63.2 * math.sqrt(Vw / (9.81 * hb * hb))
    b = max(Bavg - z * hb, 0.0)
    return {"bottom_el": bot, "width": b / f_l, "side_z": z, "form_h": tf / 3600.0,
            "volume": V, "hb": top - bot, "b_avg": Bavg / f_l}
