# -*- coding: utf-8 -*-
"""
Modelo de datos del proyecto QMachine-Water (equivalente a los archivos .prj, .g01,
.f01 y .p01 de HEC-RAS, pero en un único archivo JSON *.qras).
"""
import copy
import json
import math
import os
import datetime

import numpy as np

from .xsection import CrossSection
from .solver import SteadySolver, SolverMessage
from .structures import InlineStructure
from .crossings import structure_from_dict
from .unsteady import default_unsteady, run_unsteady, UBC_ALLOWED
from .hydrology import default_hydrology
from .calibration import default_calibration
from .sediment import default_sediment, run_sediment

FILE_VERSION = 4
APP_NAME = "QMachine-Water"
REGIMES = ("subcritical", "supercritical", "mixed")
REGIME_LABELS = {"subcritical": "Subcrítico", "supercritical": "Supercrítico",
                 "mixed": "Mixto"}


class Reach:
    def __init__(self, river="Río", reach="Tramo 1", xs=None, centerline=None,
                 structures=None):
        self.river = river
        self.reach = reach
        self.xs = xs or []
        self.centerline = centerline  # [[x, y], ...] dibujada aguas arriba -> abajo
        self.structures = structures or []   # [InlineStructure | Bridge | Culvert]

    def structure_map(self):
        """{i: estructura} con la estructura ubicada entre xs[i] y xs[i+1]."""
        self.sort()
        out = {}
        for st in self.structures:
            for i in range(len(self.xs) - 1):
                if self.xs[i].rs > st.rs > self.xs[i + 1].rs:
                    out[i] = st
                    if hasattr(st, "bind"):
                        st.bind(self.xs[i], self.xs[i + 1])
                    break
        return out

    def structure_in_interval(self, rs, exclude=None):
        """Estructura (distinta de ``exclude``) que ya ocupa el intervalo entre
        secciones donde cae la RS ``rs``: solo cabe una por intervalo."""
        for i in range(len(self.xs) - 1):
            a, b = self.xs[i].rs, self.xs[i + 1].rs
            if a > rs > b:
                for s in self.structures:
                    if s is not exclude and a > s.rs > b:
                        return s
        return None

    def find_structure(self, rs):
        for s in self.structures:
            if abs(s.rs - rs) < 1e-6:
                return s
        return None

    @property
    def length(self):
        if self.centerline and len(self.centerline) >= 2:
            c = np.asarray(self.centerline, dtype=float)
            return float(np.sum(np.hypot(np.diff(c[:, 0]), np.diff(c[:, 1]))))
        return sum(x.len_c for x in self.xs[:-1])

    @property
    def key(self):
        return "%s|%s" % (self.river, self.reach)

    @property
    def label(self):
        return "%s : %s" % (self.river, self.reach)

    def sort(self):
        self.xs.sort(key=lambda s: -s.rs)

    def find(self, rs):
        for s in self.xs:
            if abs(s.rs - rs) < 1e-6:
                return s
        return None

    def to_dict(self):
        return {"river": self.river, "reach": self.reach,
                "centerline": self.centerline,
                "xs": [s.to_dict() for s in self.xs],
                "structures": [s.to_dict() for s in self.structures]}

    @classmethod
    def from_dict(cls, d, units="SI"):
        r = cls(d.get("river", "Río"), d.get("reach", "Tramo 1"),
                [CrossSection.from_dict(x) for x in d.get("xs", [])],
                d.get("centerline"),
                [structure_from_dict(s, units) for s in d.get("structures", []) or []])
        r.sort()
        return r


class Project:
    def __init__(self):
        self.title = "Nuevo proyecto"
        self.description = ""
        self.units = "SI"
        self.file_path = None
        self.geom_title = "Geometría 1"
        self.crs = None  # authid o WKT del SRC de la geometría
        self.reaches = []
        # Uniones: [{"name", "up": [claves], "dn": [claves], "lengths": {clave: L},
        #            "optimize": bool}]
        self.junctions = []
        self.flow_title = "Flujo permanente 1"
        self.profiles = ["PF 1"]
        self.flows = {}       # key -> [{"rs": float, "q": [..]}]
        self.bcs = {}         # key -> {"up": [{type, value}], "dn": [...]}
        self.plan = {"title": "Plan 1", "regime": "subcritical",
                     "tol": None, "max_iter": 40}
        self.unsteady = default_unsteady()
        self.hydrology = default_hydrology()
        self.calibration = default_calibration()
        self.sediment = default_sediment()
        self.sed_results = None
        self.results = None
        self.modified = False

    # ------------------------------------------------------------ helpers
    def reach_by_key(self, key):
        for r in self.reaches:
            if r.key == key:
                return r
        return None

    def rename_reach_key(self, old, new):
        """Actualiza las referencias a un tramo renombrado."""
        for dct in (self.flows, self.bcs, self.unsteady["bcs"], self.unsteady["initial_q"]):
            if old in dct:
                dct[new] = dct.pop(old)
        for lt in self.unsteady.get("lateral", []):
            if lt.get("reach") == old:
                lt["reach"] = new
        for b in self.hydrology.get("basins", []):
            if (b.get("target") or {}).get("reach") == old:
                b["target"]["reach"] = new
        for o in self.calibration.get("observations", []):
            if o.get("reach") == old:
                o["reach"] = new
        for b in self.sediment.get("series", []):
            if isinstance(b.get("q"), dict) and old in b["q"]:
                b["q"][new] = b["q"].pop(old)
        if self.sed_results and old in self.sed_results.get("reaches", {}):
            self.sed_results["reaches"][new] = self.sed_results["reaches"].pop(old)
        if self.results and old in self.results.get("data", {}):
            self.results["data"][new] = self.results["data"].pop(old)
        for j in self.junctions:
            j["up"] = [new if k == old else k for k in j.get("up", [])]
            j["dn"] = [new if k == old else k for k in j.get("dn", [])]
            L = j.get("lengths") or {}
            if old in L:
                L[new] = L.pop(old)

    def n_profiles(self):
        return len(self.profiles)

    def all_xs_count(self):
        return sum(len(r.xs) for r in self.reaches)

    def sync_flow_tables(self):
        """Ajusta las tablas de caudal / condiciones de borde al número de
        perfiles y tramos actuales."""
        n = self.n_profiles()
        keys = {r.key for r in self.reaches}
        for k in list(self.flows):
            if k not in keys:
                del self.flows[k]
        for k in list(self.bcs):
            if k not in keys:
                del self.bcs[k]
        for j in list(self.junctions):
            j["up"] = [k for k in j.get("up", []) if k in keys]
            j["dn"] = [k for k in j.get("dn", []) if k in keys]
            j["lengths"] = {k: v for k, v in (j.get("lengths") or {}).items() if k in keys}
            if not j["up"] and not j["dn"]:
                self.junctions.remove(j)
        for r in self.reaches:
            fl = self.flows.setdefault(r.key, [])
            if not fl and r.xs:
                fl.append({"rs": r.xs[0].rs, "q": [0.0] * n})
            for f in fl:
                q = list(f.get("q", []))
                q = (q + [q[-1] if q else 0.0] * n)[:n]
                f["q"] = q
            bc = self.bcs.setdefault(r.key, {"up": [], "dn": []})
            for side in ("up", "dn"):
                lst = list(bc.get(side, []))
                default = {"type": "normal" if side == "dn" else "critical",
                           "value": 0.001 if side == "dn" else None}
                while len(lst) < n:
                    lst.append(copy.deepcopy(lst[-1]) if lst else default)
                bc[side] = lst[:n]

    def sync_unsteady(self):
        """Crea las condiciones de borde no permanentes que falten en los extremos
        libres de cada tramo (los conectados a uniones no llevan condición)."""
        U = self.unsteady
        for k, v in default_unsteady().items():
            U.setdefault(k, v)
        keys = {r.key for r in self.reaches}
        for dct in (U["bcs"], U["initial_q"]):
            for k in list(dct):
                if k not in keys:
                    del dct[k]
        U["lateral"] = [lt for lt in U.get("lateral", []) if lt.get("reach") in keys]
        dur = float(U.get("duration_h") or 24.0)
        for r in self.reaches:
            bc = U["bcs"].setdefault(r.key, {"up": None, "dn": None})
            for side in ("up", "dn"):
                j = self.junction_up_of(r.key) if side == "up" else self.junction_down_of(r.key)
                if j is not None:
                    continue
                cur = bc.get(side)
                if cur and cur.get("type") in UBC_ALLOWED[side]:
                    continue
                if side == "up":
                    q0 = 1.0
                    if self.flows.get(r.key) and r.xs:
                        try:
                            q0 = max(float(self.xs_flows(r, 0)[0]), 1e-3)
                        except (IndexError, ValueError):
                            pass
                    bc[side] = {"type": "flow_hydrograph", "table": [[0.0, q0], [dur, q0]]}
                else:
                    S = 0.001
                    sbc = (self.bcs.get(r.key) or {}).get("dn") or []
                    if sbc and sbc[0].get("type") == "normal" and sbc[0].get("value"):
                        S = float(sbc[0]["value"])
                    bc[side] = {"type": "normal", "value": S}

    def compute_unsteady(self, log=None, progress=None, cancel=None):
        """Ejecuta la simulación de flujo no permanente. Devuelve (ok, mensajes)."""
        ok, msgs, res = run_unsteady(self, log, progress, cancel)
        if res is not None:
            self.results = res
            self.modified = True
        return ok and res is not None, msgs

    def compute_sediment(self, log=None, progress=None, cancel=None):
        """Transporte de sedimentos con lecho móvil. Devuelve (ok, mensajes).
        No cambia la geometría: use sediment.apply_final_bed para adoptar el
        lecho final."""
        ok, msgs, res = run_sediment(self, log, progress, cancel)
        if res is not None:
            self.sed_results = res
            self.modified = True
        return ok and res is not None, msgs

    def xs_flows(self, reach, p):
        """Caudal del perfil p en cada sección del tramo (orden aguas
        arriba -> abajo)."""
        fl = sorted(self.flows.get(reach.key, []), key=lambda f: -f["rs"])
        out = []
        for xs in reach.xs:
            q = None
            for f in fl:  # descendente: la última con rs >= xs.rs gana
                if f["rs"] >= xs.rs - 1e-6:
                    q = f["q"][p]
            if q is None and fl:
                q = fl[0]["q"][p]
            out.append(float(q) if q is not None else 0.0)
        return out

    # --------------------------------------------------------- junctions
    def junction_down_of(self, key):
        """Unión ubicada en el extremo aguas abajo del tramo ``key``."""
        for j in self.junctions:
            if key in j.get("up", []):
                return j
        return None

    def junction_up_of(self, key):
        """Unión ubicada en el extremo aguas arriba del tramo ``key``."""
        for j in self.junctions:
            if key in j.get("dn", []):
                return j
        return None

    @staticmethod
    def junction_length(j, u, d):
        L = j.get("lengths", {}) or {}
        k = u if len(j.get("dn", [])) == 1 else d
        try:
            return max(float(L.get(k, 0.0) or 0.0), 0.0)
        except (TypeError, ValueError):
            return 0.0

    def validate_junctions(self):
        errs = []
        keys = {r.key for r in self.reaches}
        seen_up, seen_dn = {}, {}
        for j in self.junctions:
            nm = j.get("name", "?")
            up, dn = j.get("up", []), j.get("dn", [])
            if not up or not dn:
                errs.append("La unión %s necesita al menos un tramo aguas arriba y uno "
                            "aguas abajo." % nm)
                continue
            if len(up) > 1 and len(dn) > 1:
                errs.append("La unión %s mezcla confluencia y bifurcación; use dos "
                            "uniones." % nm)
            for k in up + dn:
                if k not in keys:
                    errs.append("La unión %s hace referencia a un tramo inexistente (%s)."
                                % (nm, k))
            if set(up) & set(dn):
                errs.append("La unión %s tiene el mismo tramo aguas arriba y abajo." % nm)
            for k in up:
                if k in seen_up:
                    errs.append("El tramo %s termina en dos uniones (%s y %s)."
                                % (k, seen_up[k], nm))
                seen_up[k] = nm
            for k in dn:
                if k in seen_dn:
                    errs.append("El tramo %s nace en dos uniones (%s y %s)."
                                % (k, seen_dn[k], nm))
                seen_dn[k] = nm
        if not errs and self._network_order("sub") is None:
            errs.append("Las uniones forman un circuito cerrado; QMachine-Water solo resuelve "
                        "redes dendríticas (confluencias y bifurcaciones sin lazos).")
        return errs

    def _network_order(self, regime):
        """Orden de cálculo de los tramos: subcrítico desde aguas abajo,
        supercrítico desde aguas arriba. None si hay un circuito."""
        keys = [r.key for r in self.reaches]
        done, order = set(), []
        for _ in range(len(keys) + 1):
            progressed = False
            for k in keys:
                if k in done:
                    continue
                j = self.junction_down_of(k) if regime == "sub" else self.junction_up_of(k)
                deps = (j.get("dn", []) if regime == "sub" else j.get("up", [])) if j else []
                if all(d in done for d in deps):
                    done.add(k)
                    order.append(k)
                    progressed = True
            if len(done) == len(keys):
                return order
            if not progressed:
                return None
        return order

    # ---------------------------------------------------------- compute
    def compute(self, log=None):
        """Ejecuta el plan de flujo permanente. Devuelve (ok, mensajes)."""
        def say(t):
            if log:
                log(t)
        self.sync_flow_tables()
        regime = self.plan.get("regime", "subcritical")
        solver = SteadySolver(self.units, self.plan.get("tol"),
                              self.plan.get("max_iter", 40))
        errors = []
        if not self.reaches:
            errors.append("No hay tramos en la geometría.")
        for r in self.reaches:
            if len(r.xs) < 2:
                errors.append("El tramo %s necesita al menos 2 secciones." % r.label)
            if not self.flows.get(r.key):
                errors.append("El tramo %s no tiene caudales definidos." % r.label)
            for p in range(self.n_profiles()):
                if any(q <= 0 for q in self.xs_flows(r, p)):
                    errors.append("El tramo %s tiene caudales nulos o negativos "
                                  "en el perfil %s." % (r.label, self.profiles[p]))
                    break
        errors += self.validate_junctions()
        if errors:
            msgs = [SolverMessage("error", e) for e in errors]
            for m in msgs:
                say(str(m))
            return False, msgs

        t0 = datetime.datetime.now()
        say("%s – Flujo permanente – %s" % (APP_NAME, t0.strftime("%d/%m/%Y %H:%M:%S")))
        say("Plan: %s   Régimen: %s   Unidades: %s" %
            (self.plan.get("title"), REGIME_LABELS[regime], self.units))
        if self.junctions:
            say("Red de %d tramos con %d unión(es)." % (len(self.reaches), len(self.junctions)))
        for r in self.reaches:
            r.sort()
            for xs in r.xs:
                if xs.len_c <= 0 and xs is not r.xs[-1]:
                    solver.msg("warn", "Longitud de canal nula hacia aguas abajo.",
                               xs.rs_label())
            smap = r.structure_map()
            for st in r.structures:
                if st not in smap.values():
                    solver.msg("warn", "La estructura RS %s no está entre dos secciones del "
                                       "tramo %s; se ignora." % (st.label(), r.label))
        data = {r.key: [] for r in self.reaches}
        junc_out = []
        for p, pname in enumerate(self.profiles):
            say("  Calculando %s ..." % pname)
            res, jinfo = self._compute_profile(solver, p, pname, regime)
            for k in data:
                data[k].append(res[k])
            junc_out.extend(jinfo)
        dt = (datetime.datetime.now() - t0).total_seconds()
        for m in solver.messages:
            say(str(m))
        say("Cálculo terminado en %.2f s. %d advertencia(s)." %
            (dt, sum(1 for m in solver.messages if m.level == "warn")))
        self.results = {
            "time": t0.isoformat(),
            "regime": regime,
            "profiles": list(self.profiles),
            "units": self.units,
            "data": data,
            "structures": solver.structure_results,
            "junctions": junc_out,
            "messages": [[m.level, str(m)] for m in solver.messages],
        }
        self.modified = True
        return True, solver.messages

    def _compute_profile(self, solver, p, pname, regime):
        """Calcula un perfil en toda la red de tramos."""
        Q = {r.key: self.xs_flows(r, p) for r in self.reaches}
        bcs = {r.key: self.bcs[r.key] for r in self.reaches}
        jinfo = []
        # continuidad en las uniones
        for j in self.junctions:
            qin = sum(Q[k][-1] for k in j["up"])
            qout = sum(Q[k][0] for k in j["dn"])
            if j.get("optimize") and len(j["dn"]) > 1:
                continue
            if qin > 0 and abs(qin - qout) / qin > 0.01:
                solver._ctx = {"profile": pname}
                solver.msg("warn", "Unión %s: el caudal que entra (%.3f) no coincide con el "
                                   "que sale (%.3f)." % (j.get("name", ""), qin, qout))
        if regime in ("subcritical", "mixed"):
            sub = self._network_pass(solver, "sub", Q, bcs, p, pname, jinfo)
        if regime in ("supercritical", "mixed"):
            nmsg = len(solver.messages)
            sup = self._network_pass(solver, "super", Q, bcs, p, pname, None)
            if regime == "mixed":
                del solver.messages[nmsg:]
        if regime == "subcritical":
            return sub, jinfo
        if regime == "supercritical":
            return sup, jinfo
        out = {}
        for r in self.reaches:
            solver._ctx = {"reach": r.label, "profile": pname}
            out[r.key] = solver.combine_mixed(sub[r.key], sup[r.key])
        return out, jinfo

    def _transfer(self, solver, j, u, d, Q, res, regime):
        """Nivel transferido a través de la unión j entre el tramo u (aguas
        arriba) y d (aguas abajo) mediante la ecuación de energía."""
        ru, rd = self.reach_by_key(u), self.reach_by_key(d)
        U = ru.xs[-1].copy()
        U.len_l = U.len_c = U.len_r = self.junction_length(j, u, d)
        D = rd.xs[0]
        QU, QD = Q[u][-1], Q[d][0]
        solver._ctx = {"reach": ru.label if regime == "sub" else rd.label}
        if regime == "sub":
            crit = solver.critical(U, QU)
            ws, _, ok = solver.balance(U, D, QU, QD, res[d][0]["ws"], True, crit)
            if ws is None or not ok:
                solver.msg("warn", "Unión %s: no se pudo balancear la energía hacia %s; se "
                                   "usa profundidad crítica." % (j.get("name", ""), ru.label))
                ws = crit
            return ws
        crit = solver.critical(D, QD)
        ws, _, ok = solver.balance(U, D, QU, QD, res[u][-1]["ws"], False, crit)
        if ws is None or not ok:
            ws = crit
        return ws

    def _run_reach(self, solver, r, Q, bcs, p, pname, rg, start):
        return solver.compute_reach(
            r.xs, Q[r.key], bcs[r.key]["up"][p], bcs[r.key]["dn"][p],
            "subcritical" if rg == "sub" else "supercritical", r.label, pname,
            start_dn=start if rg == "sub" else None,
            start_up=start if rg == "super" else None,
            structures=r.structure_map())

    def _network_pass(self, solver, rg, Q, bcs, p, pname, jinfo):
        order = self._network_order(rg)
        res = {}
        handled = set()
        for k in order:
            if k in res:
                continue
            r = self.reach_by_key(k)
            if rg == "sub":
                jd = self.junction_up_of(k)
                if (jd is not None and jd.get("optimize") and len(jd["dn"]) == 2
                        and id(jd) not in handled):
                    if self._optimize_split(solver, jd, Q, bcs, p, pname, res, jinfo):
                        handled.add(id(jd))
                    if k in res:
                        continue
                j = self.junction_down_of(k)
                start = None
                if j is not None:
                    start = max(self._transfer(solver, j, k, d, Q, res, "sub")
                                for d in j["dn"])
            else:
                j = self.junction_up_of(k)
                start = None
                if j is not None:
                    start = max(self._transfer(solver, j, u, k, Q, res, "super")
                                for u in j["up"])
            res[k] = self._run_reach(solver, r, Q, bcs, p, pname, rg, start)
        return res

    def _optimize_split(self, solver, j, Q, bcs, p, pname, res, jinfo):
        """Optimización de la división de caudal en una bifurcación (dos tramos
        aguas abajo): busca el reparto que iguala los niveles calculados en el
        extremo aguas abajo del tramo que se divide (como HEC-RAS)."""
        u = j["up"][0]
        a, b = j["dn"]
        Qu = Q[u][-1]
        base = {k: list(Q[k]) for k in (a, b)}
        ready = all(all(d in res for d in (self.junction_down_of(k) or {}).get("dn", []))
                    for k in (a, b))
        if not ready:
            return False

        def run(f):
            nm, ns = len(solver.messages), len(solver.structure_results)
            for k, qk in ((a, f * Qu), (b, (1 - f) * Qu)):
                Q[k] = [q - base[k][0] + qk for q in base[k]]
                jd = self.junction_down_of(k)
                start = None
                if jd is not None:
                    start = max(self._transfer(solver, jd, k, d, Q, res, "sub")
                                for d in jd["dn"])
                res[k] = self._run_reach(solver, self.reach_by_key(k), Q, bcs, p, pname,
                                         "sub", start)
            wa = self._transfer(solver, j, u, a, Q, res, "sub")
            wb = self._transfer(solver, j, u, b, Q, res, "sub")
            return wa - wb, nm, ns

        f0 = base[a][0] / (base[a][0] + base[b][0]) if base[a][0] + base[b][0] > 0 else 0.5
        f0 = min(max(f0, 0.02), 0.98)
        e0, nm, ns = run(f0)
        f1 = min(max(f0 + (0.05 if e0 < 0 else -0.05), 0.01), 0.99)
        best = (abs(e0), f0)
        for _ in range(25):
            del solver.messages[nm:]
            del solver.structure_results[ns:]
            e1, nm, ns = run(f1)
            if abs(e1) < best[0]:
                best = (abs(e1), f1)
            if abs(e1) < solver.tol * 0.5:
                break
            den = e1 - e0
            if abs(den) < 1e-12:
                break
            f2 = f1 - e1 * (f1 - f0) / den
            f0, e0 = f1, e1
            f1 = min(max(f2, 0.001), 0.999)
        if abs(best[1] - f1) > 1e-9:
            del solver.messages[nm:]
            del solver.structure_results[ns:]
            run(best[1])
        f = best[1]
        if jinfo is not None:
            jinfo.append({"junction": j.get("name", ""), "profile": pname,
                          "q_up": Qu, "split": {a: f * Qu, b: (1 - f) * Qu}})
        solver._ctx = {"profile": pname}
        solver.msg("info", "Unión %s: división de caudal optimizada %s = %.3f, %s = %.3f."
                   % (j.get("name", ""), self.reach_by_key(a).label, f * Qu,
                      self.reach_by_key(b).label, (1 - f) * Qu))
        return True

    def result(self, key, p, rs):
        if not self.results:
            return None
        for rec in self.results["data"].get(key, [[]] * (p + 1))[p]:
            if abs(rec["rs"] - rs) < 1e-6:
                return rec
        return None

    # -------------------------------------------------------------- I/O
    def to_dict(self):
        return {
            "format": APP_NAME, "version": FILE_VERSION,
            "title": self.title, "description": self.description,
            "units": self.units,
            "geometry": {"title": self.geom_title, "crs": self.crs,
                         "reaches": [r.to_dict() for r in self.reaches],
                         "junctions": self.junctions},
            "flow": {"title": self.flow_title, "profiles": self.profiles,
                     "flows": self.flows, "bcs": self.bcs},
            "plan": self.plan,
            "unsteady": self.unsteady,
            "hydrology": self.hydrology,
            "calibration": self.calibration,
            "sediment": self.sediment,
            "results": self.results,
            "sediment_results": self.sed_results,
        }

    @classmethod
    def from_dict(cls, d):
        p = cls()
        p.title = d.get("title", p.title)
        p.description = d.get("description", "")
        p.units = d.get("units", "SI")
        g = d.get("geometry", {})
        p.geom_title = g.get("title", p.geom_title)
        p.crs = g.get("crs")
        p.reaches = [Reach.from_dict(r, p.units) for r in g.get("reaches", [])]
        p.junctions = g.get("junctions", []) or []
        f = d.get("flow", {})
        p.flow_title = f.get("title", p.flow_title)
        p.profiles = f.get("profiles", p.profiles) or ["PF 1"]
        p.flows = f.get("flows", {})
        p.bcs = f.get("bcs", {})
        p.plan.update(d.get("plan", {}))
        p.unsteady.update(d.get("unsteady") or {})
        h = d.get("hydrology") or {}
        p.hydrology.update({k: v for k, v in h.items() if k != "storm"})
        p.hydrology["storm"].update(h.get("storm") or {})
        p.calibration.update(d.get("calibration") or {})
        p.sediment.update(d.get("sediment") or {})
        p.sed_results = d.get("sediment_results")
        p.results = d.get("results")
        p.sync_flow_tables()
        return p

    def save(self, path=None):
        path = path or self.file_path
        if not path:
            raise ValueError("No se indicó archivo.")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=1,
                      default=_json_default)
        self.file_path = path
        self.modified = False

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as fh:
            p = cls.from_dict(json.load(fh))
        p.file_path = path
        p.modified = False
        return p


def _json_default(o):
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(type(o))


# ===================================================================
#  Interpolación de secciones (Geometric Data > Tools > XS Interpolation)
# ===================================================================
def _resample_part(sta, elev, a, b, npts):
    """Remuestrea el tramo de estaciones [a, b] en npts puntos (fracción 0-1)."""
    f = np.linspace(0.0, 1.0, npts)
    s = a + f * (b - a)
    z = np.interp(s, sta, elev)
    return s, z


def _resample_coords(coords, fracs):
    c = np.asarray(coords, dtype=float)
    seg = np.hypot(np.diff(c[:, 0]), np.diff(c[:, 1]))
    cum = np.concatenate([[0], np.cumsum(seg)])
    if cum[-1] <= 0:
        return np.repeat(c[:1], len(fracs), axis=0)
    d = np.asarray(fracs) * cum[-1]
    return np.column_stack([np.interp(d, cum, c[:, 0]), np.interp(d, cum, c[:, 1])])


def interpolate_between(U, D, max_dist, npts_part=None):
    """Crea secciones interpoladas entre U (aguas arriba) y D (aguas abajo).
    Devuelve la lista de nuevas secciones (aguas arriba -> abajo)."""
    L = U.len_c if U.len_c > 0 else abs(U.rs - D.rs)
    if L <= max_dist or max_dist <= 0:
        return []
    nnew = int(math.ceil(L / max_dist)) - 1
    if nnew <= 0:
        return []
    parts = []
    for xs in (U, D):
        sta, el = np.array(xs.sta), np.array(xs.elev)
        parts.append([(sta[0], xs.bank_l), (xs.bank_l, xs.bank_r), (xs.bank_r, sta[-1])])

    def cnt(xs, a, b):
        return int(np.sum((np.array(xs.sta) >= a) & (np.array(xs.sta) <= b)))
    npart = []
    for k in range(3):
        n = max(cnt(U, *parts[0][k]), cnt(D, *parts[1][k]), 2)
        npart.append(min(npts_part or n, 150))
    resU = [_resample_part(U.sta, U.elev, a, b, npart[k]) for k, (a, b) in enumerate(parts[0])]
    resD = [_resample_part(D.sta, D.elev, a, b, npart[k]) for k, (a, b) in enumerate(parts[1])]

    # coordenadas
    def frac_of(xs, s):
        s0, s1 = xs.sta[0], xs.sta[-1]
        return (np.asarray(s) - s0) / (s1 - s0) if s1 > s0 else np.zeros(len(s))
    out = []
    dlen = [U.len_l / (nnew + 1), U.len_c / (nnew + 1), U.len_r / (nnew + 1)]
    for j in range(1, nnew + 1):
        f = j / (nnew + 1.0)          # 0 en U, 1 en D
        sta, el = [], []
        for k in range(3):
            su, zu = resU[k]
            sd, zd = resD[k]
            s = su + f * (sd - su)
            z = zu + f * (zd - zu)
            if k > 0:
                s, z = s[1:], z[1:]
            sta.extend(s.tolist())
            el.extend(z.tolist())
        rs = U.rs - f * (U.rs - D.rs)
        coords = None
        if U.coords and D.coords:
            m = 40
            fr = np.linspace(0, 1, m)
            cu = _resample_coords(U.coords, fr)
            cd = _resample_coords(D.coords, fr)
            coords = (cu + f * (cd - cu)).tolist()
        xs = CrossSection(
            rs, sta, el,
            desc="Interpolada entre %s y %s" % (U.rs_label(), D.rs_label()),
            bank_l=U.bank_l + f * (D.bank_l - U.bank_l),
            bank_r=U.bank_r + f * (D.bank_r - U.bank_r),
            n_l=U.n_l + f * (D.n_l - U.n_l),
            n_c=U.n_c + f * (D.n_c - U.n_c),
            n_r=U.n_r + f * (D.n_r - U.n_r),
            len_l=dlen[0], len_c=dlen[1], len_r=dlen[2],
            cc=U.cc, ce=U.ce, coords=coords, interp=True)
        out.append(xs)
    U.len_l, U.len_c, U.len_r = dlen
    U.prepare()
    return out


def interpolate_reach(reach, max_dist, rs_from=None, rs_to=None):
    reach.sort()
    new = []
    xs = list(reach.xs)
    for U, D in zip(xs[:-1], xs[1:]):
        if rs_from is not None and U.rs > rs_from + 1e-6:
            continue
        if rs_to is not None and D.rs < rs_to - 1e-6:
            continue
        new.extend(interpolate_between(U, D, max_dist))
    reach.xs.extend(new)
    reach.sort()
    return len(new)


# ===================================================================
#  Proyecto de ejemplo
# ===================================================================
def example_project():
    """Río sintético de 3 km con planicie de inundación, útil para probar."""
    p = Project()
    p.title = "Ejemplo – Río Sintético"
    p.description = ("Proyecto de demostración: canal trapecial con planicies "
                     "de inundación, pendiente 0.002, 3 perfiles.")
    r = Reach("Río Ejemplo", "Tramo Alto")
    x0, y0 = 300000.0, 6300000.0
    total = 3000.0
    spacing = 150.0
    cl = []
    for i in range(61):
        s = total * i / 60.0
        cl.append([x0 + s, y0 + 120.0 * math.sin(s / 600.0)])
    r.centerline = cl
    nxs = int(total / spacing) + 1
    for i in range(nxs):
        rs = total - i * spacing            # aguas arriba primero
        dist = total - rs                   # distancia desde aguas arriba
        z0 = 100.0 + 0.002 * rs
        bw = 20.0 + 6.0 * math.sin(i * 0.7)
        # puntos: planicie izq, banca, fondo, banca, planicie der
        sta = [0, 40, 80, 110, 116, 116 + bw, 122 + bw, 150 + bw, 200 + bw, 240 + bw]
        el = [z0 + 6.0, z0 + 3.2, z0 + 2.8, z0 + 2.5, z0, z0, z0 + 2.5,
              z0 + 2.9, z0 + 3.4, z0 + 6.5]
        xc = x0 + dist
        yc = y0 + 120.0 * math.sin(dist / 600.0)
        ang = math.atan(120.0 / 600.0 * math.cos(dist / 600.0))
        half = sta[-1] / 2.0
        # perpendicular a la izquierda mirando aguas abajo (dirección +x)
        nx, ny = -math.sin(ang), math.cos(ang)
        coords = [[xc + nx * half, yc + ny * half], [xc - nx * half, yc - ny * half]]
        xs = CrossSection(rs, sta, el, bank_l=110, bank_r=122 + bw,
                          n_l=0.06, n_c=0.035, n_r=0.07,
                          len_l=spacing * 1.05, len_c=spacing, len_r=spacing * 0.95,
                          coords=coords, desc="Sección %d" % (i + 1))
        if i == nxs - 1:
            xs.len_l = xs.len_c = xs.len_r = 0.0
            xs.prepare()
        r.xs.append(xs)
    r.sort()
    p.reaches = [r]
    p.profiles = ["Q 2 años", "Q 25 años", "Q 100 años"]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [40.0, 180.0, 420.0]}]}
    p.bcs = {r.key: {"up": [{"type": "critical", "value": None}] * 3,
                     "dn": [{"type": "normal", "value": 0.002}] * 3}}
    p.crs = "EPSG:32719"
    p.sync_flow_tables()
    return p


def xs_station_xy(xs, stations):
    """Convierte estaciones de una sección a coordenadas XY usando su línea
    de corte. Si las estaciones caben en la longitud de la línea se usan
    como distancia a lo largo de ella (caso importado de GIS); si no, se
    reparten proporcionalmente."""
    c = np.asarray(xs.coords, dtype=float)
    seg = np.hypot(np.diff(c[:, 0]), np.diff(c[:, 1]))
    cum = np.concatenate([[0], np.cumsum(seg)])
    Lp = cum[-1]
    s = np.asarray(stations, dtype=float)
    s0, s1 = xs.sta[0], xs.sta[-1]
    if s0 >= -1e-6 and s1 <= Lp * 1.001 + 1e-6:
        d = np.clip(s, 0, Lp)
    else:
        d = (s - s0) / (s1 - s0) * Lp if s1 > s0 else np.zeros(len(s))
    return np.interp(d, cum, c[:, 0]), np.interp(d, cum, c[:, 1])


# ===================================================================
#  Uniones detectadas desde los ejes (RAS Mapper)
# ===================================================================
def detect_junctions(reaches, tol=10.0):
    """Busca uniones donde el final de un eje coincide (a menos de ``tol``)
    con el inicio de otro. Devuelve una lista de uniones con sus longitudes
    (distancia por los ejes entre la última sección aguas arriba y la primera
    aguas abajo)."""
    def end(r, first):
        c = r.centerline
        return np.asarray(c[0] if first else c[-1], dtype=float)
    rr = [r for r in reaches if r.centerline and len(r.centerline) >= 2 and r.xs]
    found = {}
    for u in rr:
        dns = [d for d in rr if d is not u and np.hypot(*(end(u, False) - end(d, True))) <= tol]
        if len(dns) >= 2:
            found[("split", u.key)] = ([u], dns)
    for d in rr:
        ups = [u for u in rr if u is not d and np.hypot(*(end(u, False) - end(d, True))) <= tol]
        if not ups:
            continue
        if len(ups) == 1 and ("split", ups[0].key) in found:
            continue
        found[("conf", d.key)] = (ups, [d])
    out = []
    for i, (ups, dns) in enumerate(found.values()):
        lengths = {}
        single_dn = len(dns) == 1
        for u in ups:
            for d in dns:
                L = u.xs[-1].rs + max(d.length - d.xs[0].rs, 0.0)
                lengths[u.key if single_dn else d.key] = round(float(L), 3)
        out.append({"name": "J%d" % (i + 1), "up": [u.key for u in ups],
                    "dn": [d.key for d in dns], "lengths": lengths, "optimize": False})
    return out


# ===================================================================
#  Ejemplo de red: afluente + vertedero con compuerta
# ===================================================================
def example_network_project():
    """Río principal (2 tramos) con un afluente que llega en la unión J1 y un
    vertedero con compuerta en el tramo aguas abajo."""
    p = Project()
    p.title = "Ejemplo – Red con afluente y vertedero"
    p.description = ("Río Principal (Alto y Bajo) + Estero Afluente que confluyen en J1. "
                     "Vertedero de cresta ancha con una compuerta en el tramo Bajo.")
    x0, y0 = 300000.0, 6300000.0

    def reach(river, name, xa, ya, xb, yb, z_dn, slope, nxs, bw, total):
        r = Reach(river, name)
        r.centerline = [[xa, ya], [xb, yb]]
        dx, dy = (xb - xa) / total, (yb - ya) / total
        nx, ny = -dy, dx            # izquierda mirando aguas abajo
        spacing = total / (nxs - 1)
        for i in range(nxs):
            rs = total - i * spacing
            z0 = z_dn + slope * rs
            sta = [0, 30, 60, 70, 70 + bw, 80 + bw, 110 + bw, 140 + bw]
            el = [z0 + 5, z0 + 3, z0 + 2.6, z0, z0, z0 + 2.6, z0 + 3, z0 + 5]
            half = sta[-1] / 2.0
            xc, yc = xa + dx * (total - rs), ya + dy * (total - rs)
            coords = [[xc + nx * half, yc + ny * half], [xc - nx * half, yc - ny * half]]
            L = spacing if i < nxs - 1 else 0.0
            r.xs.append(CrossSection(rs, sta, el, bank_l=60, bank_r=80 + bw, n_l=0.05,
                                     n_c=0.035, n_r=0.05, len_l=L, len_c=L, len_r=L,
                                     coords=coords))
        r.sort()
        return r

    alto = reach("Río Principal", "Alto", x0, y0, x0 + 1500, y0, 101.5, 0.002, 11, 18, 1500.0)
    afl = reach("Estero Afluente", "Afluente", x0 + 1500, y0 + 1000, x0 + 1500, y0, 101.5,
                0.003, 9, 8, 1000.0)
    bajo = reach("Río Principal", "Bajo", x0 + 1500, y0, x0 + 3000, y0, 100.0, 0.001, 16,
                 24, 1500.0)
    # la última sección de los tramos que llegan está a 0 m del final; la
    # primera del tramo Bajo está en su inicio: longitud de unión pequeña
    p.reaches = [alto, afl, bajo]
    p.junctions = [{"name": "J1", "up": [alto.key, afl.key], "dn": [bajo.key],
                    "lengths": {alto.key: 20.0, afl.key: 25.0}, "optimize": False}]
    zc = 100.0 + 0.001 * 750 + 1.8
    st = InlineStructure(750.0, "Vertedero", crest=[[0, zc + 3.4], [60, zc], [80 + 24, zc],
                                                    [140 + 24, zc + 3.4]],
                         shape="broad", width=4.0, units="SI",
                         gates=[{"name": "Compuerta 1", "count": 1, "width": 4.0,
                                 "height": 2.0, "invert": zc - 1.6, "opening": 1.0,
                                 "cd": 0.6, "co": 0.8}])
    bajo.structures = [st]
    p.profiles = ["Q 10 años", "Q 100 años"]
    p.flows = {alto.key: [{"rs": alto.xs[0].rs, "q": [60.0, 220.0]}],
               afl.key: [{"rs": afl.xs[0].rs, "q": [20.0, 80.0]}],
               bajo.key: [{"rs": bajo.xs[0].rs, "q": [80.0, 300.0]}]}
    p.bcs = {k: {"up": [{"type": "critical", "value": None}] * 2,
                 "dn": [{"type": "normal", "value": 0.001}] * 2}
             for k in (alto.key, afl.key, bajo.key)}
    p.crs = "EPSG:32719"
    p.sync_flow_tables()
    return p
