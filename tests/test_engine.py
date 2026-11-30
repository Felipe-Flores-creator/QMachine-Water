# -*- coding: utf-8 -*-
"""Pruebas del motor hidráulico contra soluciones analíticas.
Ejecutar:  python -m pytest tests  (o python tests/test_engine.py)"""
import math
import os
import sys
import tempfile

import importlib  # noqa: E402

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(_PLUGIN))
_eng = importlib.import_module(os.path.basename(_PLUGIN) + ".engine")
design = importlib.import_module(os.path.basename(_PLUGIN) + ".engine.design")
CrossSection, SteadySolver, Project, Reach = (_eng.CrossSection, _eng.SteadySolver,
                                              _eng.Project, _eng.Reach)
example_project, interpolate_reach = _eng.example_project, _eng.interpolate_reach
example_network_project, detect_junctions = _eng.example_network_project, _eng.detect_junctions
InlineStructure = _eng.InlineStructure

G = 9.81


def rect(rs, z0, b=10.0, h=10.0, n=0.03, L=100.0):
    return CrossSection(rs, [0, 0, b, b], [z0 + h, z0, z0, z0 + h],
                        bank_l=0, bank_r=b, n_l=n, n_c=n, n_r=n,
                        len_l=L, len_c=L, len_r=L)


def test_rect_props():
    xs = rect(0, 0)
    p = xs.props(2.0)
    assert abs(p["A"] - 20.0) < 1e-9
    assert abs(p["P"] - 14.0) < 1e-9
    assert abs(p["T"] - 10.0) < 1e-9
    K = 1 / 0.03 * 20 * (20 / 14) ** (2 / 3)
    assert abs(p["K"] - K) < 1e-6


def test_critical_rect():
    xs = rect(0, 0)
    s = SteadySolver("SI")
    Q = 50.0
    yc = (Q ** 2 / (G * 10 ** 2)) ** (1 / 3)
    assert abs(s.critical(xs, Q) - yc) < 2e-3


def test_normal_rect():
    xs = rect(0, 0)
    s = SteadySolver("SI")
    Q, S = 30.0, 0.001
    y = s.normal(xs, Q, S)
    A, P = 10 * y, 10 + 2 * y
    assert abs(1 / 0.03 * A * (A / P) ** (2 / 3) * math.sqrt(S) - Q) < 1e-3


def _uniform_reach(S=0.001, n_xs=60, L=100.0):
    r = Reach("R", "A")
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        r.xs.append(rect(rs, rs * S, L=L if i < n_xs - 1 else 0))
    r.sort()
    return r


def test_subcritical_tends_to_normal():
    S, Q = 0.001, 30.0
    p = Project()
    r = _uniform_reach(S, 120)
    p.reaches = [r]
    p.profiles = ["P1"]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    # Borde aguas abajo muy alto -> curva M1 que debe acercarse a normal
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "known_ws", "value": 3.0}]}}
    ok, msgs = p.compute()
    assert ok
    up = p.results["data"][r.key][0][0]
    yn = SteadySolver().normal(r.xs[0], Q, S) - r.xs[0].zmin
    assert abs((up["ws"] - r.xs[0].zmin) - yn) < 0.02, (up["ws"], yn)
    # M1: profundidad crece hacia aguas abajo
    recs = p.results["data"][r.key][0]
    depths = [rr["ws"] - rr["min_ch_el"] for rr in recs]
    assert all(b >= a - 1e-6 for a, b in zip(depths, depths[1:]))


def test_supercritical_steep():
    S, Q = 0.02, 30.0
    p = Project()
    r = _uniform_reach(S, 40)
    p.reaches = [r]
    p.profiles = ["P1"]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "normal", "value": S}]}}
    p.plan["regime"] = "supercritical"
    ok, _ = p.compute()
    assert ok
    last = p.results["data"][r.key][0][-1]
    yn = SteadySolver().normal(r.xs[-1], Q, S) - r.xs[-1].zmin
    assert abs((last["ws"] - last["min_ch_el"]) - yn) < 0.02
    assert last["froude_chl"] > 1


def test_mixed_jump():
    # tramo empinado seguido de tramo suave con nivel alto aguas abajo
    p = Project()
    r = Reach("R", "A")
    z = 0.0
    xs = []
    for i in range(60):
        rs = (59 - i) * 50.0
        xs.append(rs)
    zs = {}
    zc = 0.0
    for rs in sorted(xs):
        zs[rs] = zc
        zc += (0.0005 if rs < 1500 else 0.02) * 50
    for rs in sorted(xs, reverse=True):
        r.xs.append(rect(rs, zs[rs], L=50 if rs > 0 else 0))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [30.0]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "normal", "value": 0.0005}]}}
    p.plan["regime"] = "mixed"
    ok, msgs = p.compute()
    assert ok
    regs = [rr["regime"] for rr in p.results["data"][r.key][0]]
    assert "super" in regs and "sub" in regs
    assert any("Resalto" in m.text for m in msgs)


def test_example_and_io():
    p = example_project()
    ok, msgs = p.compute()
    assert ok
    nwarn = sum(1 for m in msgs if m.level == "warn")
    path = os.path.join(tempfile.gettempdir(), "qras_test.qras")
    p.save(path)
    q = Project.load(path)
    assert len(q.reaches[0].xs) == len(p.reaches[0].xs)
    assert q.results["data"]
    n0 = len(q.reaches[0].xs)
    added = interpolate_reach(q.reaches[0], 50.0)
    assert added > 0 and len(q.reaches[0].xs) == n0 + added
    ok, _ = q.compute()
    assert ok
    return nwarn


def test_ineffective_and_levee():
    xs = CrossSection(0, [0, 50, 50, 60, 60, 110], [5, 5, 0, 0, 5, 5], bank_l=50, bank_r=60,
                      ineff={"l_sta": 50, "l_elev": 6, "r_sta": None, "r_elev": None},
                      levee={"l_sta": None, "l_elev": None, "r_sta": 60, "r_elev": 7})
    p = xs.props(5.5)
    # izquierda inefectiva, derecha protegida por dique -> solo canal activo
    assert abs(p["A"] - 55.0) < 1e-9
    p2 = xs.props(6.5)  # ws > ineff elev: izquierda activa; dique aún seco
    assert abs(p2["A_z"][0] - 50 * 1.5) < 1e-9 and p2["A_z"][2] == 0


def test_velocity_distribution_rect():
    xs = rect(0, 0)
    Q = 30.0
    vd = xs.velocity_distribution(2.0, Q, 1.0, (0, 10, 0))
    assert len(vd) == 10
    assert abs(sum(r["q"] for r in vd) - Q) < 1e-6
    # los extremos tienen el muro (más perímetro) -> algo más lentos que el centro
    vmid = vd[5]["v"]
    assert vd[0]["v"] < vmid and abs(vmid - Q / 20.0) < 0.3


def _weir_reach(gates=None, crest_z=2.0):
    r = Reach("R", "W")
    for i, rs in enumerate((300.0, 200.0, 100.0, 0.0)):
        r.xs.append(rect(rs, 0.0, b=10.0, h=10.0, L=100.0 if rs > 0 else 0.0))
    r.sort()
    st = InlineStructure(150.0, "W", crest=[[0, crest_z], [10, crest_z]], weir_c=1.44,
                         gates=gates)
    r.structures = [st]
    return r, st


def test_weir_headwater():
    r, st = _weir_reach()
    p = Project()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": 300.0, "q": [20.0]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "known_ws", "value": 1.0}]}}
    ok, msgs = p.compute()
    assert ok, [str(m) for m in msgs]
    sres = p.results["structures"]
    assert len(sres) == 1 and sres[0]["control"] == "Estructura"
    H = (20.0 / (1.44 * 10.0)) ** (2.0 / 3.0)
    assert abs((sres[0]["eg"] - 2.0) - H) < 2e-3, (sres[0]["eg"], H)
    # sección aguas arriba de la estructura: W.S. > cresta
    up = p.result(r.key, 0, 200.0)
    assert up["ws"] > 2.0


def test_gate_free_flow():
    gates = [{"count": 1, "width": 2.0, "height": 1.0, "invert": 0.0, "opening": 0.5,
              "cd": 0.6, "co": 0.8}]
    r, st = _weir_reach(gates, crest_z=6.0)
    s = SteadySolver("SI")
    U = r.xs[1]
    ws, det = st.headwater(U, 5.0, 0.2, s)
    H = det["eg"] - 0.0
    q = 0.6 * 2.0 * 0.5 * math.sqrt(2 * 9.81 * H)
    assert abs(q - 5.0) < 1e-3 and det["q_weir"] == 0.0


def test_network_confluence_and_structure():
    p = example_network_project()
    ok, msgs = p.compute()
    assert ok, [str(m) for m in msgs]
    alto, afl, bajo = p.reaches
    d = p.results["data"]
    for up in (alto, afl):
        assert d[up.key][0][-1]["ws"] >= d[bajo.key][0][0]["ws"] - 0.01
    st = p.results["structures"]
    assert len(st) == 2 and st[0]["control"] == "Estructura"
    assert not any("no coincide" in m.text for m in msgs)
    # mixto también funciona en red
    p.plan["regime"] = "mixed"
    ok, _ = p.compute()
    assert ok
    # detección de uniones desde los ejes
    js = detect_junctions(p.reaches, 1.0)
    assert len(js) == 1 and set(js[0]["up"]) == {alto.key, afl.key}


def test_split_optimization():
    p = Project()
    up = Reach("R", "Arriba")
    for i in range(6):
        rs = 500 - i * 100.0
        up.xs.append(rect(rs, 2.0 + rs * 0.001, b=20, L=100 if i < 5 else 0))
    up.sort()
    a, b = Reach("R", "BrazoA"), Reach("R", "BrazoB")
    for rch in (a, b):
        for i in range(11):
            rs = 1000 - i * 100.0
            rch.xs.append(rect(rs, rs * 0.001, b=10, L=100 if i < 10 else 0))
        rch.sort()
    p.reaches = [up, a, b]
    p.junctions = [{"name": "J", "up": [up.key], "dn": [a.key, b.key],
                    "lengths": {a.key: 10, b.key: 10}, "optimize": True}]
    p.flows = {up.key: [{"rs": 500, "q": [60.0]}], a.key: [{"rs": 1000, "q": [45.0]}],
               b.key: [{"rs": 1000, "q": [15.0]}]}
    p.bcs = {k: {"up": [{"type": "critical"}], "dn": [{"type": "normal", "value": 0.001}]}
             for k in (up.key, a.key, b.key)}
    ok, msgs = p.compute()
    assert ok, [str(m) for m in msgs]
    sp = p.results["junctions"][0]["split"]
    assert abs(sp[a.key] - 30.0) < 0.5 and abs(sp[b.key] - 30.0) < 0.5, sp


def test_design_functions():
    # pila circular (CSU): verificación directa de la ecuación
    r = design.pier_scour(1.5, 3.0, 2.0, "circular")
    fr = 2.0 / math.sqrt(9.81 * 3.0)
    ys = 2.0 * 1.0 * 1.0 * 1.1 * (1.5 / 3.0) ** 0.65 * fr ** 0.43 * 3.0
    assert abs(r["ys"] - min(ys, 2.4 * 1.5)) < 1e-9
    # canal uniforme: Q recalculado con la profundidad normal
    c = design.uniform_channel("y", Q=25.0, b=4.0, z1=1.5, n=0.025, S=0.001)
    assert abs(c["Q"] - 25.0) < 1e-6 and c["yc"] < c["y"]
    c2 = design.uniform_channel("b", Q=25.0, y=c["y"], z1=1.5, n=0.025, S=0.001)
    assert abs(c2["b"] - 4.0) < 1e-4
    # contracción agua clara: v1 < vc
    cs = design.contraction_scour(100, 100, 60, 40, 2.0, 2.0, 0.3, 0.05)
    assert cs["condition"].startswith("Agua clara") and cs["ys"] >= 0
    # contracción lecho vivo con anchos iguales y caudal igual -> sin socavación
    lv = design.contraction_scour(100, 100, 40, 40, 2.0, 2.0, 2.0, 0.0005)
    assert lv["condition"].startswith("Lecho vivo") and abs(lv["ys"]) < 1e-9
    f = design.abutment_scour_froehlich(50.0, 1.5, 0.3, "spill")
    assert f["ys"] > 1.5
    s = design.sediment_capacity(50, 1.5, 1.2, 0.002, 25, 0.02, "mpm")
    assert s["qs"] > 0 and s["tau_star"] > 0.047


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            r = fn()
            print("OK", name, "" if r is None else r)
