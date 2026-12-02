# -*- coding: utf-8 -*-
"""
Solver de flujo permanente gradualmente variado 1D (método del paso estándar),
siguiendo el Manual de Referencia Técnica de HEC-RAS:

    WS2 + a2·V2²/2g = WS1 + a1·V1²/2g + he
    he = L·Sf + C·|a2·V2²/2g − a1·V1²/2g|

  * L   : longitud ponderada por caudal (LOB, canal, ROB).
  * Sf  : pendiente de fricción por el método de conveyance promedio
          Sf = ((Q1+Q2)/(K1+K2))²   (por defecto en HEC-RAS).
  * C   : coeficiente de contracción o expansión.
  * Iteración por el método de la secante con 70 % en el segundo tanteo.
  * Profundidad crítica: mínimo de la energía específica (búsqueda
    múltiple + sección dorada).
  * Régimen mixto: se comparan las fuerzas específicas (momentum) de los
    perfiles subcrítico y supercrítico en cada sección.
"""
import math
import numpy as np

UNITS = {
    "SI": {"g": 9.81, "kc": 1.0, "tol": 0.003, "len": "m", "q": "m³/s",
           "v": "m/s", "a": "m²"},
    "US": {"g": 32.174, "kc": 1.486, "tol": 0.01, "len": "ft", "q": "cfs",
           "v": "ft/s", "a": "ft²"},
}

BC_TYPES = ("known_ws", "normal", "critical")
BC_LABELS = {"known_ws": "Nivel conocido (W.S.)",
             "normal": "Profundidad normal (pendiente)",
             "critical": "Profundidad crítica",
             "": "(ninguna)"}


class SolverMessage:
    def __init__(self, level, text, rs=None, profile=None, reach=None):
        self.level, self.text, self.rs, self.profile, self.reach = level, text, rs, profile, reach

    def __str__(self):
        where = []
        if self.reach:
            where.append(self.reach)
        if self.profile:
            where.append(self.profile)
        if self.rs is not None:
            where.append("RS %s" % self.rs)
        pre = {"info": "", "warn": "ADVERTENCIA: ", "error": "ERROR: "}[self.level]
        return "%s%s%s" % ("[" + " | ".join(where) + "] " if where else "", pre, self.text)


class SteadySolver:
    def __init__(self, units="SI", tol=None, max_iter=40):
        u = UNITS.get(units, UNITS["SI"])
        self.g = u["g"]
        self.kc = u["kc"]
        self.tol = tol if tol else u["tol"]
        self.max_iter = int(max_iter) if max_iter else 40
        self.messages = []
        self.structure_results = []
        self._ctx = {}

    # ------------------------------------------------------------- utils
    def msg(self, level, text, rs=None):
        self.messages.append(SolverMessage(level, text, rs,
                                           self._ctx.get("profile"),
                                           self._ctx.get("reach")))

    def props(self, xs, ws):
        return xs.props(ws, self.kc)

    def vhead(self, pr, Q):
        if pr["A"] <= 0:
            return math.inf
        v = Q / pr["A"]
        return pr["alpha"] * v * v / (2.0 * self.g)

    def energy(self, xs, ws, Q):
        return ws + self.vhead(self.props(xs, ws), Q)

    # ---------------------------------------------------------- critical
    def critical(self, xs, Q):
        z0 = xs.zmin
        span = max(xs.zmax - z0, 0.5)
        hi = z0 + span
        for _ in range(10):
            dh = (hi - z0) * 0.01
            if self.energy(xs, hi, Q) > self.energy(xs, hi - dh, Q):
                break
            hi = z0 + (hi - z0) * 2.0
        ws = np.linspace(z0 + (hi - z0) * 1e-3, hi, 90)
        E = np.array([self.energy(xs, w, Q) for w in ws])
        cands = []
        for i in range(1, len(ws) - 1):
            if np.isfinite(E[i]) and E[i] <= E[i - 1] and E[i] <= E[i + 1]:
                cands.append(i)
        if not cands:
            i = int(np.nanargmin(np.where(np.isfinite(E), E, np.nan)))
            cands = [min(max(i, 1), len(ws) - 2)]
        best = None
        gr = (math.sqrt(5) - 1) / 2
        for i in cands:
            a, b = ws[i - 1], ws[i + 1]
            c = b - gr * (b - a)
            d = a + gr * (b - a)
            fc, fd = self.energy(xs, c, Q), self.energy(xs, d, Q)
            for _ in range(60):
                if abs(b - a) < 1e-5:
                    break
                if fc < fd:
                    b, d, fd = d, c, fc
                    c = b - gr * (b - a)
                    fc = self.energy(xs, c, Q)
                else:
                    a, c, fc = c, d, fd
                    d = a + gr * (b - a)
                    fd = self.energy(xs, d, Q)
            w = 0.5 * (a + b)
            e = self.energy(xs, w, Q)
            if best is None or e < best[1]:
                best = (w, e)
        return best[0]

    # ------------------------------------------------------------ normal
    def normal(self, xs, Q, S):
        S = max(abs(float(S)), 1e-8)
        target = Q / math.sqrt(S)
        z0 = xs.zmin
        hi = z0 + max(xs.zmax - z0, 1.0)
        for _ in range(40):
            if self.props(xs, hi)["K"] >= target:
                break
            hi = z0 + (hi - z0) * 2.0
        lo = z0
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if self.props(xs, mid)["K"] < target:
                lo = mid
            else:
                hi = mid
            if hi - lo < 1e-6:
                break
        return 0.5 * (lo + hi)

    # ------------------------------------------------------ energy step
    def _step_terms(self, U, D, QU, QD, pU, pD):
        hU, hD = self.vhead(pU, QU), self.vhead(pD, QD)
        qU = [QU * k / pU["K"] for k in pU["K_z"]] if pU["K"] > 0 else [0, QU, 0]
        qD = [QD * k / pD["K"] for k in pD["K_z"]] if pD["K"] > 0 else [0, QD, 0]
        qa = [(a + b) / 2.0 for a, b in zip(qU, qD)]
        sq = sum(qa)
        lens = (U.len_l, U.len_c, U.len_r)
        L = sum(l * q for l, q in zip(lens, qa)) / sq if sq > 0 else U.len_c
        Sf = ((QU + QD) / (pU["K"] + pD["K"])) ** 2
        C = U.cc if hD > hU else U.ce
        hf = L * Sf
        ho = C * abs(hU - hD)
        return hU, hD, L, Sf, hf, ho

    def balance(self, U, D, QU, QD, known_ws, known_is_dn, crit_ws):
        """Balancea la ecuación de energía entre U (aguas arriba) y D (aguas
        abajo). Devuelve (ws, info, converged)."""
        unknown = U if known_is_dn else D
        known = D if known_is_dn else U
        pk = self.props(known, known_ws)

        def err(ws):
            pu = self.props(unknown, ws)
            if pu["A"] <= 0 or pu["K"] <= 0:
                return None, None
            pU, pD = (pu, pk) if known_is_dn else (pk, pu)
            hU, hD, L, Sf, hf, ho = self._step_terms(U, D, QU, QD, pU, pD)
            if known_is_dn:
                calc = known_ws + hD + hf + ho - hU
            else:
                calc = known_ws + hU - hf - ho - hD
            return ws - calc, {"L": L, "Sf": Sf, "hf": hf, "ho": ho}

        zfloor = unknown.zmin + 1e-3
        tol_i = self.tol * 0.05
        ws_a = unknown.zmin + max(known_ws - known.zmin, 0.05)
        ws_a = max(ws_a, zfloor)
        e_a, inf_a = err(ws_a)
        if e_a is None:
            ws_a = max(crit_ws, zfloor) + 0.1
            e_a, inf_a = err(ws_a)
        best = (abs(e_a), ws_a, inf_a) if e_a is not None else (math.inf, None, None)
        if e_a is not None:
            if abs(e_a) < tol_i:
                return ws_a, inf_a, True
            ws_b = max(ws_a - 0.7 * e_a, zfloor)
            for _ in range(self.max_iter):
                e_b, inf_b = err(ws_b)
                if e_b is None:
                    ws_b = 0.5 * (ws_b + ws_a) + 0.05
                    continue
                if abs(e_b) < best[0]:
                    best = (abs(e_b), ws_b, inf_b)
                if abs(e_b) < tol_i:
                    return ws_b, inf_b, True
                den = e_b - e_a
                if abs(den) < 1e-14:
                    break
                ws_n = ws_b - e_b * (ws_b - ws_a) / den
                if not math.isfinite(ws_n):
                    break
                # limitar cambios bruscos
                step = ws_n - ws_b
                lim = max(abs(known_ws - known.zmin), 1.0)
                if abs(step) > lim:
                    ws_n = ws_b + math.copysign(lim, step)
                ws_n = max(ws_n, zfloor)
                ws_a, e_a = ws_b, e_b
                ws_b = ws_n

        # Respaldo: búsqueda de cambio de signo + bisección en el régimen
        # correspondiente
        if known_is_dn:
            lo, hi = crit_ws, crit_ws + max(unknown.zmax - unknown.zmin, 1.0) * 3
        else:
            lo, hi = zfloor, crit_ws
        grid = np.linspace(lo, hi, 60)
        prev = None
        for w in grid:
            e, inf = err(w)
            if e is None:
                prev = None
                continue
            if abs(e) < best[0]:
                best = (abs(e), w, inf)
            if prev is not None and (prev[1] <= 0 <= e or prev[1] >= 0 >= e):
                a, ea = prev
                b, eb = w, e
                for _ in range(80):
                    m = 0.5 * (a + b)
                    em, infm = err(m)
                    if em is None:
                        break
                    if abs(em) < tol_i:
                        return m, infm, True
                    if (ea <= 0 <= em) or (ea >= 0 >= em):
                        b, eb = m, em
                    else:
                        a, ea = m, em
                break
            prev = (w, e)
        return best[1], best[2], best[0] < self.tol

    # -------------------------------------------------------- boundaries
    def boundary_ws(self, bc, xs, Q, crit, regime):
        t = (bc or {}).get("type", "")
        v = (bc or {}).get("value")
        if t == "known_ws" and v is not None:
            ws = float(v)
            if ws <= xs.zmin:
                self.msg("warn", "El nivel conocido (%.3f) está bajo el fondo; "
                                 "se usa profundidad crítica." % ws, xs.rs_label())
                return crit, True
        elif t == "normal" and v:
            ws = self.normal(xs, Q, float(v))
        elif t == "critical":
            return crit, False
        else:
            self.msg("warn", "Condición de borde no definida; se asume "
                             "profundidad crítica.", xs.rs_label())
            return crit, True
        if regime == "sub" and ws < crit:
            self.msg("warn", "La condición de borde aguas abajo da un nivel "
                             "bajo el crítico; se usa profundidad crítica.",
                     xs.rs_label())
            return crit, True
        if regime == "super" and ws > crit:
            self.msg("warn", "La condición de borde aguas arriba da un nivel "
                             "sobre el crítico; se usa profundidad crítica.",
                     xs.rs_label())
            return crit, True
        return ws, False

    # ------------------------------------------------------------ record
    def record(self, xs, ws, Q, crit, info=None, crit_assumed=False, regime="sub"):
        pr = self.props(xs, ws)
        g = self.g
        A, K, T = pr["A"], pr["K"], pr["T"]
        Az, Kz, Tz, Pz = pr["A_z"], pr["K_z"], pr["T_z"], pr["P_z"]
        qz = [Q * k / K for k in Kz] if K > 1e-12 else [0.0, Q, 0.0]
        vz = [q / a if a > 0 else 0.0 for q, a in zip(qz, Az)]
        V = Q / A if A > 0 else 0.0
        hv = self.vhead(pr, Q)
        fr_ch = vz[1] / math.sqrt(g * Az[1] / Tz[1]) if Az[1] > 0 and Tz[1] > 0 else 0.0
        fr_xs = V / math.sqrt(g * A / T) if A > 0 and T > 0 else 0.0
        info = info or {}
        return {
            "rs": xs.rs, "rs_label": xs.rs_label(),
            "q_total": Q, "min_ch_el": xs.ch_min,
            "ws": ws, "crit_ws": crit, "eg": ws + hv, "vel_head": hv,
            "eg_slope": (Q / K) ** 2 if K > 1e-12 else 0.0,
            "vel_chnl": vz[1], "vel_left": vz[0], "vel_right": vz[2],
            "vel_total": V, "flow_area": A, "top_width": T,
            "area_left": Az[0], "area_chnl": Az[1], "area_right": Az[2],
            "q_left": qz[0], "q_chnl": qz[1], "q_right": qz[2],
            "tw_left": Tz[0], "tw_chnl": Tz[1], "tw_right": Tz[2],
            "wp_total": sum(Pz), "wp_chnl": Pz[1],
            "conv_total": K, "conv_left": Kz[0], "conv_chnl": Kz[1], "conv_right": Kz[2],
            "alpha": pr["alpha"],
            "hydr_depth": A / T if T > 0 else 0.0,
            "max_depth": ws - xs.zmin,
            "froude_chl": fr_ch, "froude_xs": fr_xs,
            "frctn_loss": info.get("hf", 0.0), "ce_loss": info.get("ho", 0.0),
            "reach_len": info.get("L", 0.0),
            "lob_elev": xs.lob_elev, "rob_elev": xs.rob_elev,
            "wet_l": pr["wet_l"], "wet_r": pr["wet_r"],
            "spec_force": (Q * Q / (g * A) + pr["mom"]) if A > 0 else 0.0,
            "crit_assumed": crit_assumed, "extended": pr["extended"],
            "regime": regime,
        }

    # ------------------------------------------------------------- sweep
    def _sweep(self, xss, Qs, crits, bc, regime, start_ws=None, structures=None):
        """Barrido de la ecuación de energía. ``start_ws`` impone el nivel en la
        sección inicial (unión entre tramos); ``structures`` = {i: estructura}
        ubicada entre xss[i] y xss[i+1]."""
        n = len(xss)
        out = [None] * n
        structures = structures or {}
        if regime == "sub":
            i0 = n - 1
            if start_ws is not None:
                ws, ca = start_ws, False
                if ws < crits[i0] - self.tol:
                    self.msg("warn", "El nivel transferido desde la unión quedó bajo el "
                                     "crítico; se usa profundidad crítica.", xss[i0].rs_label())
                    ws, ca = crits[i0], True
            else:
                ws, ca = self.boundary_ws(bc, xss[i0], Qs[i0], crits[i0], "sub")
            out[i0] = self.record(xss[i0], ws, Qs[i0], crits[i0], None, ca, "sub")
            for i in range(n - 2, -1, -1):
                U, D = xss[i], xss[i + 1]
                ws, info, ok = self.balance(U, D, Qs[i], Qs[i + 1],
                                            out[i + 1]["ws"], True, crits[i])
                ca = False
                st = structures.get(i)
                if ws is None or not ok:
                    if st is None:
                        self.msg("warn", "No se pudo balancear la ecuación de energía; "
                                         "se asume profundidad crítica.", U.rs_label())
                    ws, ca = crits[i], True
                    info = None
                elif ws < crits[i] - self.tol:
                    if st is None:
                        self.msg("warn", "El nivel calculado quedó bajo el crítico; "
                                         "se asume profundidad crítica.", U.rs_label())
                    ws, ca = crits[i], True
                if st is not None:
                    ws_s, det = st.headwater(U, Qs[i], out[i + 1]["ws"], self)
                    rec = {"rs": st.rs, "label": st.label(), "name": st.name,
                           "q": Qs[i], "tw": out[i + 1]["ws"], "ws_energy": ws,
                           "crest": st.weir_crest, "profile": self._ctx.get("profile"),
                           "reach": self._ctx.get("reach")}
                    if ws_s is not None and ws_s > ws:
                        rec.update(det)
                        rec.update({"hw": ws_s, "control": "Estructura"})
                        ws, ca, info = ws_s, False, None
                    else:
                        if ca:
                            self.msg("warn", "No se pudo balancear la ecuación de energía "
                                             "en la estructura; se asume profundidad "
                                             "crítica.", U.rs_label())
                        rec.update({"hw": ws, "control": "Energía (estructura ahogada "
                                                         "o sin control)",
                                    "q_weir": 0.0, "q_gates": 0.0, "mode": "",
                                    "eg": None, "submergence": None})
                    self.structure_results.append(rec)
                if info is None:
                    pU, pD = self.props(U, ws), self.props(D, out[i + 1]["ws"])
                    _, _, L, Sf, hf, ho = self._step_terms(U, D, Qs[i], Qs[i + 1], pU, pD)
                    info = {"L": L, "Sf": Sf, "hf": hf, "ho": ho}
                out[i] = self.record(U, ws, Qs[i], crits[i], info, ca, "sub")
                if out[i]["extended"]:
                    self.msg("warn", "El nivel de agua supera un extremo de la "
                                     "sección; se extendió con muro vertical.", U.rs_label())
        else:
            if start_ws is not None:
                ws, ca = start_ws, False
                if ws > crits[0] + self.tol:
                    ws, ca = crits[0], True
            else:
                ws, ca = self.boundary_ws(bc, xss[0], Qs[0], crits[0], "super")
            out[0] = self.record(xss[0], ws, Qs[0], crits[0], None, ca, "super")
            for i in range(1, n):
                U, D = xss[i - 1], xss[i]
                ws, info, ok = self.balance(U, D, Qs[i - 1], Qs[i],
                                            out[i - 1]["ws"], False, crits[i])
                ca = False
                if ws is None or not ok:
                    self.msg("warn", "No se pudo balancear la ecuación de energía "
                                     "(supercrítico); se asume profundidad crítica.",
                             D.rs_label())
                    ws, ca, info = crits[i], True, None
                elif ws > crits[i] + self.tol:
                    self.msg("warn", "El nivel supercrítico calculado quedó sobre "
                                     "el crítico; se asume profundidad crítica.",
                             D.rs_label())
                    ws, ca = crits[i], True
                if info is None:
                    pU, pD = self.props(U, out[i - 1]["ws"]), self.props(D, ws)
                    _, _, L, Sf, hf, ho = self._step_terms(U, D, Qs[i - 1], Qs[i], pU, pD)
                    info = {"L": L, "Sf": Sf, "hf": hf, "ho": ho}
                out[i] = self.record(D, ws, Qs[i], crits[i], info, ca, "super")
        return out

    def criticals(self, xss, Qs):
        return [self.critical(xs, Q) for xs, Q in zip(xss, Qs)]

    def compute_reach(self, xss, Qs, bc_up, bc_dn, regime="subcritical",
                      reach_name=None, profile_name=None, start_dn=None, start_up=None,
                      structures=None, crits=None):
        """xss: secciones ordenadas de aguas arriba hacia aguas abajo.
        start_dn / start_up: nivel impuesto en el extremo aguas abajo / arriba
        (tramos conectados por uniones). structures: {i: InlineStructure}."""
        self._ctx = {"reach": reach_name, "profile": profile_name}
        crits = crits or self.criticals(xss, Qs)
        if regime == "subcritical":
            return self._sweep(xss, Qs, crits, bc_dn, "sub", start_dn, structures)
        if regime == "supercritical":
            if structures:
                self.msg("info", "Las estructuras en línea se evalúan en régimen "
                                 "subcrítico; en el barrido supercrítico se usa la "
                                 "ecuación de energía.")
            return self._sweep(xss, Qs, crits, bc_up, "super", start_up)
        # Régimen mixto
        sub = self._sweep(xss, Qs, crits, bc_dn, "sub", start_dn, structures)
        nwarn = len(self.messages)
        sup = self._sweep(xss, Qs, crits, bc_up, "super", start_up)
        # los avisos del barrido supercrítico son esperables en régimen mixto
        del self.messages[nwarn:]
        return self.combine_mixed(sub, sup)

    def combine_mixed(self, sub, sup):
        """Régimen mixto: en cada sección gana el perfil de mayor fuerza
        específica (momentum)."""
        out = []
        for rs_, rp in zip(sub, sup):
            if rp is not None and not rp["crit_assumed"] and \
                    rp["spec_force"] > rs_["spec_force"]:
                rp = dict(rp)
                rp["regime"] = "super"
                out.append(rp)
            else:
                out.append(rs_)
        for i in range(1, len(out)):
            if out[i - 1]["regime"] == "super" and out[i]["regime"] == "sub":
                self.msg("info", "Resalto hidráulico entre RS %s y RS %s."
                         % (out[i - 1]["rs_label"], out[i]["rs_label"]))
        return out
