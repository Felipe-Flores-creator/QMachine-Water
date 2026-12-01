# -*- coding: utf-8 -*-
"""Pruebas del motor de flujo no permanente (engine/unsteady.py).
Ejecutar:  python -m pytest tests  (o python tests/test_unsteady.py)

Cubre: conservación del flujo permanente, balance de masa, solución exacta de
Stoker (rotura instantánea con choque), pendiente fuerte supercrítica, resalto
móvil (régimen mixto), red con unión y vertedero, rotura de presa, condiciones
de borde de nivel / curva de descarga, caudal lateral y guardar/abrir."""
import math
import os
import sys
import tempfile
import importlib

import numpy as np

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(_PLUGIN))
_pkg = os.path.basename(_PLUGIN)
_eng = importlib.import_module(_pkg + ".engine")
US = importlib.import_module(_pkg + ".engine.unsteady")
CrossSection, SteadySolver, Project, Reach = (_eng.CrossSection, _eng.SteadySolver,
                                              _eng.Project, _eng.Reach)
InlineStructure = _eng.InlineStructure
G = 9.81


def channel(S=0.001, n_xs=41, L=250.0, b=20.0, Q=50.0, dur=4.0, dt=60.0, table=None,
            wall=8.0, n=0.03):
    p = Project()
    r = Reach("R", "A")
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        z0 = S * rs
        Li = L if i < n_xs - 1 else 0.0
        r.xs.append(CrossSection(rs, [0, 0, b, b], [z0 + wall, z0, z0, z0 + wall], bank_l=0,
                                 bank_r=b, n_l=n, n_c=n, n_r=n, len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=dur, dt_s=dt)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                        "table": table or [[0, Q], [dur, Q]]},
                                 "dn": {"type": "normal", "value": S}}}
    return p, r


def run(p):
    lines = []
    ok, msgs = p.compute_unsteady(lines.append)
    bal = p.results["unsteady"]["balance"] if p.results else None
    return ok, lines, bal


def series(p, r):
    s = p.results["unsteady"]["series"][r.key]
    return np.array(p.results["unsteady"]["times_h"]), np.array(s["ws"]), np.array(s["q"])


def test_constant_flow_keeps_normal_depth():
    p, r = channel(dur=2.0)
    ok, _, bal = run(p)
    assert ok
    _, ws, q = series(p, r)
    yn = SteadySolver().normal(r.xs[0], 50.0, 0.001) - r.xs[0].zmin
    depth = ws[-1] - np.array([x.zmin for x in r.xs])
    assert np.max(np.abs(depth - yn)) < 2e-3
    assert np.max(np.abs(q[-1] - 50.0)) < 1e-3
    assert abs(bal["err"]) < 1e-3


def test_flood_wave_attenuates_and_conserves_mass():
    wave = [[0, 50], [1, 50], [3, 400], [6, 50], [10, 50]]
    p, r = channel(Q=50, dur=10, table=wave, n_xs=61, L=250, dt=120)
    ok, _, bal = run(p)
    assert ok
    t, _, q = series(p, r)
    qin, qout = q[:, 0].max(), q[:, -1].max()
    assert 250 < qout < qin                         # el peak se atenúa
    assert t[q[:, -1].argmax()] > t[q[:, 0].argmax()]   # y llega más tarde
    assert abs(bal["err"]) < 0.01                   # % de error de volumen
    assert p.results["profiles"][0].startswith("Máximo")


def _stoker(dx=10.0, T=40.0, hL=10.0, hR=1.0):
    Lc, x0 = 2000.0, 1000.0
    p = Project()
    r = Reach("R", "A")
    n = int(Lc / dx) + 1
    for i in range(n):
        rs = Lc - i * dx
        L = dx if i < n - 1 else 0
        r.xs.append(CrossSection(rs, [0, 0, 10, 10], [30, 0, 0, 30], bank_l=0, bank_r=10,
                                 n_l=1e-4, n_c=1e-4, n_r=1e-4, len_l=L, len_c=L, len_r=L))
    r.sort()
    p.reaches = [r]
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph", "table": [[0, 0.0]]},
                                 "dn": {"type": "stage_hydrograph", "table": [[0, hR]]}}}
    m = US._Model(p, p.unsteady)
    x = np.array([Lc - xs.rs for xs in r.xs])
    h = np.where(x < x0, hL, hR).astype(float)
    u = np.zeros(m.ns)
    t = 0.0
    while t < T - 1e-9:
        dt = min(1.0, m.courant_dt(u, h), T - t)
        h, u = m.step(h, u, t / 3600.0, dt)[:2]
        t += dt
    cL = math.sqrt(G * hL)

    def F(hm):
        um = 2 * (cL - math.sqrt(G * hm))
        S = hm * um / (hm - hR)
        return S * hm * um - (hm * um * um + 0.5 * G * (hm * hm - hR * hR))
    lo, hi = hR + 1e-6, hL - 1e-6
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if F(lo) * F(mid) <= 0:
            hi = mid
        else:
            lo = mid
    hm = 0.5 * (lo + hi)
    um = 2 * (cL - math.sqrt(G * hm))
    S = hm * um / (hm - hR)
    cm = math.sqrt(G * hm)
    plateau = h[(x - x0 > (um - cm) * T + 30) & (x - x0 < S * T - 30)].mean()
    front = x[np.argmax(h < 0.5 * (hm + hR))] - x0
    return hm, plateau, S * T, front


def test_stoker_dam_break_analytical():
    hm, plateau, xf, front = _stoker()
    assert abs(plateau - hm) / hm < 0.02            # nivel tras el choque
    assert abs(front - xf) < 25.0                   # frente a < 2,5 celdas


def test_steep_supercritical_is_stable():
    p, r = channel(S=0.03, Q=30, dur=3, n_xs=41, L=50, b=10,
                   table=[[0, 30], [1, 300], [2, 30], [3, 30]])
    ok, lines, bal = run(p)
    assert ok, lines
    assert abs(bal["err"]) < 0.01
    _, ws, q = series(p, r)
    assert np.all(np.isfinite(ws)) and q[:, -1].max() > 200


def test_slope_break_with_moving_jump():
    p = Project()
    r = Reach("R", "A")
    n, L = 61, 50.0
    for i in range(n):
        rs = (n - 1 - i) * L
        zb = 0.0005 * min(rs, 1500) + 0.02 * max(rs - 1500, 0)
        Li = L if i < n - 1 else 0
        r.xs.append(CrossSection(rs, [0, 0, 15, 15], [zb + 8, zb, zb, zb + 8], bank_l=0,
                                 bank_r=15, n_l=.03, n_c=.03, n_r=.03, len_l=Li, len_c=Li,
                                 len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [40]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=3, dt_s=30)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                        "table": [[0, 40], [1, 200], [2, 40], [3, 40]]},
                                 "dn": {"type": "normal", "value": 0.0005}}}
    ok, lines, bal = run(p)
    assert ok, lines
    assert abs(bal["err"]) < 0.01


def test_network_with_weir_and_breach():
    p = _eng.example_network_project()
    p.sync_unsteady()
    for bc in p.unsteady["bcs"].values():
        if bc.get("up"):
            q0 = bc["up"]["table"][0][1]
            bc["up"]["table"] = [[0, q0], [2, 3 * q0], [5, q0], [6, q0]]
    p.unsteady.update(duration_h=6, dt_s=60)
    ok, lines, bal = run(p)
    assert ok, lines
    assert abs(bal["err"]) < 0.01
    # en la unión el nivel es común y el caudal se conserva
    T, _, _ = series(p, p.reaches[0])
    alto, afl, bajo = p.reaches
    qa = np.array(p.results["unsteady"]["series"][alto.key]["q"])[:, -1]
    qf = np.array(p.results["unsteady"]["series"][afl.key]["q"])[:, -1]
    qb = np.array(p.results["unsteady"]["series"][bajo.key]["q"])[:, 0]
    assert np.max(np.abs(qa + qf - qb)) / qb.max() < 0.05
    q_nobreach = max(r["q"] for r in p.results["structures"])
    st = bajo.structures[0]
    st.breach.update(enabled=True, trigger="time", t_start_h=1.0, form_h=0.5,
                     bottom_el=st.crest_min - 1.0, width=15.0, side_z=1.0)
    ok, lines, bal = run(p)
    assert ok, lines
    assert any("Brecha iniciada" in l for l in lines)
    assert max(r["q_breach"] for r in p.results["structures"]) > 10.0
    assert abs(bal["err"]) < 0.01
    assert q_nobreach > 0


def test_high_dam_breach_drains_reservoir():
    p = Project()
    r = Reach("Río", "Presa")
    S, n_dn, Ld = 0.004, 31, 200.0
    rs_dam = n_dn * Ld
    for i in range(8):
        rs = rs_dam + (8 - i) * 300.0
        zb = S * rs
        r.xs.append(CrossSection(rs, [0, 0, 20, 280, 300, 300],
                                 [zb + 40, zb + 10, zb, zb, zb + 10, zb + 40], bank_l=20,
                                 bank_r=280, n_l=.04, n_c=.035, n_r=.04, len_l=300, len_c=300,
                                 len_r=300))
    for i in range(n_dn + 1):
        rs = rs_dam + 50 if i == 0 else (rs_dam - 50 if i == 1 else rs_dam - i * Ld)
        zb = S * rs
        L = 100 if i == 0 else (Ld if i < n_dn else 0)
        r.xs.append(CrossSection(rs, [0, 40, 70, 75, 95, 100, 130, 170],
                                 [zb + 30, zb + 3, zb + 2, zb, zb, zb + 2, zb + 3, zb + 30],
                                 bank_l=70, bank_r=100, n_l=.06, n_c=.035, n_r=.06,
                                 len_l=L, len_c=L, len_r=L))
    r.sort()
    zc = S * rs_dam + 25.0
    st = InlineStructure(rs_dam, "Presa", crest=[[0, zc + 15], [0.1, zc], [169.9, zc],
                                                 [170, zc + 15]], width=8)
    st.breach.update(enabled=True, trigger="ws", ws_trigger=zc + 0.05, form_h=0.5,
                     bottom_el=S * rs_dam + 1.0, width=40, side_z=0.5, center=85)
    r.structures = [st]
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [5.0]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=4, dt_s=30)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                        "table": [[0, 5], [0.3, 60], [4, 60]]},
                                 "dn": {"type": "normal", "value": S}}}
    ok, lines, bal = run(p)
    assert ok, lines
    _, ws, q = series(p, r)
    assert q[:, 9].max() > 2000            # caudal de rotura aguas abajo de la presa
    assert ws[-1, 7] < ws[0, 7] - 10       # el embalse se vacía
    assert abs(bal["err"]) < 0.01


def test_stage_and_rating_boundaries_and_lateral():
    p, r = channel(Q=40, dur=3, n_xs=31, L=200)
    yn = SteadySolver().normal(r.xs[-1], 40.0, 0.001)
    p.unsteady["bcs"][r.key]["dn"] = {"type": "stage_hydrograph",
                                      "table": [[0, yn], [1.5, yn + 0.5], [3, yn]]}
    p.unsteady["lateral"] = [{"reach": r.key, "rs": 3000.0,
                              "table": [[0, 0], [1, 20], [2, 0], [3, 0]]}]
    ok, lines, bal = run(p)
    assert ok, lines
    assert abs(bal["err"]) < 0.01
    _, ws, q = series(p, r)
    assert abs(ws[:, -1].max() - (yn + 0.5)) < 0.01
    assert q[:, -1].max() > 45                     # el lateral llega a la salida
    xs = r.xs[-1]
    tab = [[Q, SteadySolver().normal(xs, Q, 0.001)] for Q in (5, 20, 40, 80, 160, 320)]
    p.unsteady["bcs"][r.key]["dn"] = {"type": "rating", "table": tab}
    p.unsteady["lateral"] = []
    ok, lines, bal = run(p)
    assert ok, lines
    _, ws, q = series(p, r)
    assert abs(ws[-1, -1] - SteadySolver().normal(xs, 40.0, 0.001)) < 0.05


def test_validation_and_io():
    p, r = channel(dur=1)
    p.unsteady["bcs"][r.key]["dn"] = {"type": "normal", "value": 0}
    ok, lines, _ = run(p)
    assert not ok and any("pendiente" in l for l in lines)
    p.unsteady["bcs"][r.key]["dn"] = {"type": "normal", "value": 0.001}
    p.unsteady["lateral"] = [{"reach": r.key, "rs": 5000.0, "table": [[0, 1.0], [1, 2.0]]}]
    path = os.path.join(tempfile.mkdtemp(), "u.qras")
    p.save(path)
    p2 = Project.load(path)
    assert p2.unsteady["bcs"][r.key]["dn"]["value"] == 0.001
    assert p2.unsteady["lateral"][0]["rs"] == 5000.0
    ok, lines, _ = run(p2)
    assert ok, lines


if __name__ == "__main__":
    import time
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t = time.time()
            fn()
            print("OK  %-45s %.1f s" % (name, time.time() - t))
