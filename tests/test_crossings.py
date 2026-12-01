# -*- coding: utf-8 -*-
"""Pruebas de puentes y alcantarillas (engine/crossings.py).
Ejecutar:  python -m pytest tests  (o python tests/test_crossings.py)

Cubre: control de entrada y de salida de alcantarillas (FHWA HDS-5),
sobrevertimiento del camino, puente en flujo bajo sin obstrucción, pérdida
por pilas de Yarnell, flujo a presión con vertimiento sobre el tablero,
coherencia entre flujo permanente y no permanente, y guardar/abrir."""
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
CR = importlib.import_module(_pkg + ".engine.crossings")
CrossSection, SteadySolver, Project, Reach = (_eng.CrossSection, _eng.SteadySolver,
                                              _eng.Project, _eng.Reach)
Bridge, Culvert = _eng.Bridge, _eng.Culvert
G = 9.81


def reach(S=0.002, b=20.0, n_xs=21, L=100.0, n=0.035, wall=12.0, st=None):
    r = Reach("R", "A")
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        z0 = S * rs
        Li = L if i < n_xs - 1 else 0.0
        r.xs.append(CrossSection(rs, [0, 0, b, b], [z0 + wall, z0, z0, z0 + wall],
                                 bank_l=0, bank_r=b, n_l=n, n_c=n, n_r=n,
                                 len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    if st is not None:
        r.structures = [st]
    return r


def steady(r, Q, S=0.002):
    p = Project()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "normal", "value": S}]}}
    ok, msgs = p.compute()
    assert ok, [str(m) for m in msgs]
    return p


def ws_at(p, r, rs):
    return p.result(r.key, 0, rs)["ws"]


# ------------------------------------------------------------------ alcantarillas
def _dc_circ(q, D):
    lo, hi = 1e-6, D * 0.9999
    for _ in range(200):
        y = 0.5 * (lo + hi)
        th = 2 * math.acos(1 - 2 * y / D)
        A = D * D / 8 * (th - math.sin(th))
        T = D * math.sin(th / 2)
        if q * q * T / (G * A ** 3) > 1:
            lo = y
        else:
            hi = y
    return y, A


def test_culvert_inlet_control_hds5():
    D, S = 1.5, 0.01
    c = Culvert(1000.0, shape="circular", rise=D, length=30.0, inv_up=100.3, inv_dn=100.0,
                inlet="circ_concrete_square")
    A = math.pi * D * D / 4
    # no sumergida (forma 1): HW/D = Hc/D + K·x^M − 0,5·S
    Q = 2.0
    x = 1.811 * Q / (A * math.sqrt(D))
    assert x < 3.5
    dc, Ac = _dc_circ(Q, D)
    hc = dc + (Q / Ac) ** 2 / (2 * G)
    hw = 100.3 + D * (hc / D + 0.0098 * x ** 2 - 0.5 * S)
    assert abs(c.hw_inlet(Q, G) - hw) < 2e-3, (c.hw_inlet(Q, G), hw)
    # sumergida: HW/D = c·x² + Y − 0,5·S
    Q = 7.0
    x = 1.811 * Q / (A * math.sqrt(D))
    assert x > 4.0
    hw = 100.3 + D * (0.0398 * x * x + 0.67 - 0.5 * S)
    assert abs(c.hw_inlet(Q, G) - hw) < 1e-6
    # dos barriles pasan el doble con el mismo nivel
    c2 = Culvert(1000.0, rise=D, barrels=2, length=30.0, inv_up=100.3, inv_dn=100.0)
    assert abs(c2.hw_inlet(2 * Q, G) - c.hw_inlet(Q, G)) < 1e-9


def test_culvert_outlet_control_full():
    D, L, n = 1.2, 40.0, 0.013
    c = Culvert(1000.0, rise=D, length=L, n=n, inv_up=100.2, inv_dn=100.0, ke=0.5)
    Q, tw = 3.0, 102.0                    # descarga ahogada
    V = Q / (math.pi * D * D / 4)
    kf = 2 * G * n * n * L / (D / 4) ** (4 / 3)
    hw = tw + (1 + 0.5 + kf) * V * V / (2 * G)
    assert abs(c.hw_outlet(Q, tw, G) - hw) < 1e-9
    hw_c, ctrl = c.headwater_q(Q, tw, G)
    assert ctrl == "control de salida" and abs(hw_c - hw) < 1e-9
    # total_flow invierte la relación
    qt, qw, qc, _, _ = c.total_flow(hw, tw, G)
    assert qw == 0.0 and abs(qc - Q) < 1e-4


def test_culvert_in_reach_and_road_overtopping():
    S = 0.002
    zU = S * 1000                          # fondo en la sección aguas arriba aprox.
    c = Culvert(1050.0, "Alcantarilla", shape="box", rise=1.5, span=2.0, barrels=2,
                length=25.0, inv_up=zU + 0.05, inv_dn=zU - 0.05, inlet="box_wing_30_75",
                road=[[0, zU + 3.0], [20, zU + 3.0]])
    r = reach(S=S, st=c)
    Q = 12.0
    p = steady(r, Q, S)
    sres = p.results["structures"]
    assert len(sres) == 1 and sres[0]["control"] == "Estructura", sres
    rec = sres[0]
    hw_q, _ = c.headwater_q(Q, rec["tw"], G)
    assert abs(rec["eg"] - hw_q) < 5e-3
    assert rec["q_weir"] == 0.0
    # caudal grande: vierte sobre el camino y la suma cierra
    Q = 60.0
    p = steady(r, Q, S)
    rec = p.results["structures"][0]
    assert rec["q_weir"] > 1.0 and abs(rec["q_weir"] + rec["q_gates"] - Q) < 0.02, rec
    assert rec["hw"] > zU + 3.0


# ------------------------------------------------------------------- puentes
def test_bridge_low_flow_without_obstruction():
    """Un puente alto, sin pilas y tan ancho como el cauce casi no cambia el perfil."""
    S = 0.002
    r0 = reach(S=S)
    br = Bridge(1050.0, "Puente", deck=[[0, 20, 19], [20, 20, 19]], width=8.0)
    r1 = reach(S=S, st=br)
    Q = 40.0
    p0, p1 = steady(r0, Q, S), steady(r1, Q, S)
    for rs in (1100.0, 1500.0):
        assert abs(ws_at(p0, r0, rs) - ws_at(p1, r1, rs)) < 0.03


def test_bridge_yarnell_piers():
    S = 0.002
    piers = [[5.0, 1.2], [10.0, 1.2], [15.0, 1.2]]
    br = Bridge(1050.0, "Puente", deck=[[0, 20, 19], [20, 20, 19]], piers=piers,
                width=8.0, pier_shape="square", low_method="yarnell")
    r = reach(S=S, st=br)
    Q = 60.0
    p = steady(r, Q, S)
    rec = p.results["structures"][0]
    assert rec["control"] == "Estructura" and "Yarnell" in rec["mode"], rec
    # Yarnell independiente con el nivel aguas abajo del resultado
    D = r.xs[r.xs.index(br._D)]
    tw = rec["tw"]
    y3 = tw - D.zmin
    A3 = 20 * y3
    hv = (Q / A3) ** 2 / (2 * G)
    al = 3 * 1.2 / 20.0
    K = 1.25
    dy = 2 * K * (K + 10 * hv / y3 - 0.6) * (al + 15 * al ** 4) * hv
    U = br._U
    hu = (Q / (20 * (rec["eg"] - U.zmin))) ** 2 / (2 * G)
    hf = 100.0 * Q * Q / (U.props(rec["eg"])["K"] * D.props(tw)["K"])
    assert abs((rec["eg"] - tw) - (dy + hu + hf)) < 0.01, (rec["eg"] - tw, dy + hu + hf)
    # con pilas, el remanso supera al del cauce sin puente
    p0 = steady(reach(S=S), Q, S)
    assert ws_at(p, r, 1100.0) > ws_at(p0, r, 1100.0) + 0.02


def test_bridge_pressure_and_overtopping():
    S = 0.002
    zU = S * 1100
    low, top = zU + 2.0, zU + 3.0
    br = Bridge(1050.0, "Puente", deck=[[0, top, low], [20, top, low]], width=10.0)
    r = reach(S=S, st=br)
    r.structure_map()                      # asocia el puente con sus secciones
    U = br._U
    Ab = 20 * (low - U.zmin)
    # compuerta (salida libre): Q = Cd·Ab·√(2g·(H − Z/2))
    eg, tw = low + 1.0, U.zmin + 0.5
    qt, qw, ql, _, mode = br.total_flow(eg, tw, G)
    q = 0.5 * Ab * math.sqrt(2 * G * (eg - U.zmin - (low - U.zmin) / 2))
    assert "compuerta" in mode and qw == 0.0 and abs(ql - q) < 1e-6, (mode, ql, q)
    # orificio (salida ahogada): Q = C·Ab·√(2g·(E − WS_D)); se toma la
    # respuesta de mayor energía (menor Q) entre energía y orificio
    eg, tw = low + 0.6, low + 0.3
    q_en = br.total_flow(eg, tw, G)[2]
    bo = Bridge(1050.0, "P", deck=br.deck, width=10.0, c_orifice=0.6)
    r2 = reach(S=S, st=bo)
    r2.structure_map()
    qt, qw, ql, _, mode = bo.total_flow(eg, tw, G)
    q = 0.6 * Ab * math.sqrt(2 * G * 0.3)
    assert q < q_en
    assert "orificio" in mode and abs(ql - q) < 1e-6, (mode, ql, q)
    # caudal mayor: presión + vertedero sobre el tablero
    Q = 200.0
    p = steady(r, Q, S)
    rec = p.results["structures"][0]
    assert rec["q_weir"] > 1.0 and abs(rec["q_weir"] + rec["q_gates"] - Q) < 0.05, rec
    assert rec["hw"] > top


# ------------------------------------------------------- no permanente / E/S
def test_unsteady_culvert_reaches_steady_state():
    S = 0.002
    zU = S * 1000
    c = Culvert(1050.0, shape="box", rise=1.5, span=2.0, barrels=2, length=25.0,
                inv_up=zU + 0.05, inv_dn=zU - 0.05, inlet="box_wing_30_75",
                road=[[0, zU + 3.0], [20, zU + 3.0]])
    r = reach(S=S, st=c)
    Q = 12.0
    ps = steady(r, Q, S)
    hw_steady = ws_at(ps, r, 1100.0)
    p = Project()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=8.0, dt_s=30.0)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                        "table": [[0, Q], [8.0, Q]]},
                                 "dn": {"type": "normal", "value": S}}}
    lines = []
    ok, _ = p.compute_unsteady(lines.append)
    assert ok, lines
    s = p.results["unsteady"]["series"][r.key]
    i = s["rs"].index(1100.0)
    ws = np.array(s["ws"])
    q = np.array(s["q"])
    assert abs(q[-1, i] - Q) < 0.05 * Q
    assert abs(ws[-1, i] - hw_steady) < 0.08, (ws[-1, i], hw_steady)


def test_save_load_roundtrip():
    br = Bridge(1050.0, "P", deck=[[0, 9, 8], [20, 9, 8]], piers=[[10, 1.0]], width=7.0,
                pier_shape="twin", low_method="energy", cc=0.1, ce=0.3)
    c = Culvert(1550.0, "C", shape="box", rise=1.2, span=1.8, barrels=3, length=18.0,
                inlet="box_wing_0", inv_up=3.2, inv_dn=3.1, road=[[0, 6], [20, 6]])
    r = reach(st=br)
    r.structures.append(c)
    p = Project()
    p.reaches = [r]
    path = os.path.join(tempfile.mkdtemp(), "c.qras")
    p.save(path)
    r2 = Project.load(path).reaches[0]
    kinds = sorted(type(s).__name__ for s in r2.structures)
    assert kinds == ["Bridge", "Culvert"]
    b2 = [s for s in r2.structures if isinstance(s, Bridge)][0]
    c2 = [s for s in r2.structures if isinstance(s, Culvert)][0]
    assert b2.to_dict() == br.to_dict() and c2.to_dict() == c.to_dict()
    assert len(r2.structure_map()) == 2


if __name__ == "__main__":
    import time
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t = time.time()
            fn()
            print("OK  %-45s %.1f s" % (name, time.time() - t))
