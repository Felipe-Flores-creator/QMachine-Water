# -*- coding: utf-8 -*-
"""Pruebas del transporte de sedimentos con lecho móvil (engine/sediment.py).
Ejecutar:  python -m pytest tests  (o python tests/test_sediment.py)

Casos con respuesta conocida:
* aporte en equilibrio en un canal uniforme: el lecho no cambia;
* agua clara: el lecho se erosiona desde aguas arriba, sin pasar el límite;
* sobrecarga ×2 con nivel de base fijo: la pendiente tiende a la de equilibrio
  S2 tal que la capacidad en flujo normal se duplica (solución analítica);
* Wilcock-Crowe con agua clara: la superficie se acoraza (D50 crece);
* vertedero: depósito en el remanso y erosión aguas abajo (agua clara);
* red con confluencia: se conserva la masa;
* unidades US y SI dan el mismo cambio del lecho."""
import copy
import importlib
import os
import sys

import numpy as np

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(_PLUGIN))
_pkg = os.path.basename(_PLUGIN)
_eng = importlib.import_module(_pkg + ".engine")
SED = importlib.import_module(_pkg + ".engine.sediment")
CrossSection, Project, Reach = _eng.CrossSection, _eng.Project, _eng.Reach
SteadySolver = _eng.SteadySolver
InlineStructure = _eng.InlineStructure
FT = 0.3048


def channel(S=0.002, n_xs=21, L=200.0, B=30.0, n=0.03, Q=100.0, name=("R", "A"), z_dn=0.0,
            x0=0.0, units="SI"):
    p = Project()
    p.units = units
    r = Reach(*name)
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        z0 = z_dn + S * rs
        Li = L if i < n_xs - 1 else 0.0
        r.xs.append(CrossSection(rs, [x0, x0 + 1, x0 + 1 + B, x0 + 2 + B],
                                 [z0 + 5, z0, z0, z0 + 5], bank_l=x0 + 1, bank_r=x0 + 1 + B,
                                 n_l=n, n_c=n, n_r=n, len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}], "dn": [{"type": "normal", "value": S}]}}
    p.sync_flow_tables()
    p.sediment["gradation"] = [[1.0, 50.0]]
    return p, r


def run(p):
    ok, msgs, res = SED.run_sediment(p)
    assert ok, msgs
    return res


def test_equilibrium_no_change():
    p, r = channel()
    p.sediment["series"] = [{"duration_h": 240.0, "q": 100.0}]
    res = run(p)
    dz = np.array(res["reaches"][r.key]["series"]["dz"][-1])
    assert np.abs(dz).max() < 1e-6
    assert abs(res["balance"]["error_pct"]) < 1e-6


def test_clear_water_degradation_and_limit():
    p, r = channel()
    p.sediment["inflow"] = {"type": "none"}
    p.sediment["max_erosion"] = 0.5
    p.sediment["series"] = [{"duration_h": 96.0, "q": 100.0}]
    res = run(p)
    dz = np.array(res["reaches"][r.key]["series"]["dz"][-1])
    assert dz[0] < -0.4
    assert dz.min() >= -0.5 - 1e-6                 # límite de erosión
    assert np.all(np.diff(dz[:8]) >= -1e-9)         # se atenúa hacia aguas abajo
    b = res["balance"]
    assert b["in"] == 0.0 and b["out"] > 0
    assert abs(b["error_pct"]) < 1e-6
    # el volumen que sale es el que perdió el lecho
    assert abs(b["out"] + b["stored"]) < 1e-6 * b["out"]


def test_overloading_reaches_equilibrium_slope():
    S = 0.002
    p, r = channel(S=S, n_xs=11, L=200.0)
    p.sediment["inflow"] = {"type": "equilibrium", "factor": 2.0}
    p.sediment["max_erosion"] = None
    p.compute()
    wsd = p.results["data"][r.key][0][-1]["ws"]
    p.sediment["series"] = [{"duration_h": 24.0 * 40, "q": 100.0, "ws_dn": wsd}]
    p.sediment["dt_max_h"] = 48.0
    res = run(p)
    # pendiente de equilibrio analítica: capacidad en flujo normal = 2 × la inicial
    xs = copy.deepcopy(r.xs[0])
    xs.prepare()
    c0 = _cap_normal(xs, 100.0, S)
    lo, hi = S, 4 * S
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if _cap_normal(xs, 100.0, mid) < 2 * c0:
            lo = mid
        else:
            hi = mid
    S2 = 0.5 * (lo + hi)
    rr = res["reaches"][r.key]
    bed = np.array(rr["series"]["bed"][-1])
    rs = np.array(rr["rs"])
    s_up = (bed[0] - bed[4]) / (rs[0] - rs[4])
    assert abs(s_up - S2) / S2 < 0.05, (s_up, S2)
    assert abs(res["balance"]["error_pct"]) < 1e-6


def _cap_normal(xs, Q, S):
    sv = SteadySolver("SI")
    ws = sv.normal(xs, Q, S)
    rec = sv.record(xs, ws, Q, ws - 1.0)
    R = rec["area_chnl"] / rec["wp_chnl"]
    return SED.capacity("mpm", [R], [rec["vel_chnl"]], [S], np.array([0.001]),
                        np.array([[1.0]]))[0, 0] * rec["tw_chnl"]


def test_wilcock_crowe_armouring():
    p, r = channel(S=0.004, Q=150.0)
    p.sediment["method"] = "wc"
    p.sediment["gradation"] = [[0.5, 0.0], [2.0, 25.0], [8.0, 45.0], [32.0, 80.0],
                               [90.0, 100.0]]
    p.sediment["inflow"] = {"type": "none"}
    p.sediment["series"] = [{"duration_h": 72.0, "q": 150.0}]
    res = run(p)
    d50 = np.array(res["reaches"][r.key]["series"]["d50_mm"])
    assert d50[-1][0] > 1.3 * d50[0][0]              # la superficie se acoraza
    assert abs(res["balance"]["error_pct"]) < 1e-6


def test_weir_traps_sediment():
    p, r = channel(S=0.002, n_xs=21)
    z = 0.002 * 1100.0
    st = InlineStructure(1100.0, "Azud", crest=[[0, z + 6], [1, z + 2.5], [31, z + 2.5],
                                                 [32, z + 6]])
    r.structures = [st]
    p.sediment["series"] = [{"duration_h": 120.0, "q": 100.0}]
    res = run(p)
    rr = res["reaches"][r.key]
    dz = np.array(rr["series"]["dz"][-1])
    rs = np.array(rr["rs"])
    up = dz[(rs > 1100) & (rs < 1600)]
    assert up.max() > 0.05                          # depósito en el remanso
    assert dz[rs == 1000.0][0] < -0.5               # agua "hambrienta" bajo el azud
    assert abs(res["balance"]["error_pct"]) < 1e-6


def test_confluence_mass_balance():
    pa, ra = channel(S=0.002, n_xs=11, L=200, Q=60.0, name=("R", "A"), z_dn=4.0, x0=0)
    pb, rb = channel(S=0.002, n_xs=11, L=200, Q=40.0, name=("T", "B"), z_dn=4.0, x0=0)
    pc, rc = channel(S=0.002, n_xs=11, L=200, Q=100.0, name=("R", "C"), z_dn=0.0)
    p = Project()
    p.reaches = [ra, rb, rc]
    p.flows = {ra.key: pa.flows[ra.key], rb.key: pb.flows[rb.key], rc.key: pc.flows[rc.key]}
    p.bcs = {ra.key: pa.bcs[ra.key], rb.key: pb.bcs[rb.key], rc.key: pc.bcs[rc.key]}
    p.junctions = [{"name": "J", "up": [ra.key, rb.key], "dn": [rc.key],
                    "lengths": {ra.key: 0.0, rb.key: 0.0}}]
    p.sync_flow_tables()
    p.sediment["gradation"] = [[1.0, 50.0]]
    p.sediment["inflow"] = {"type": "equilibrium", "factor": 1.5}
    p.sediment["series"] = [{"duration_h": 48.0, "q": {ra.key: 60.0, rb.key: 40.0}},
                            {"duration_h": 48.0, "q": {ra.key: 120.0, rb.key: 80.0}}]
    res = run(p)
    b = res["balance"]
    assert b["in"] > 0 and abs(b["error_pct"]) < 1e-6
    qc = res["reaches"][rc.key]["series"]["q"][-1][0]
    assert abs(qc - 200.0) < 1.0


def test_us_units_match_si():
    p, r = channel()
    p.sediment["inflow"] = {"type": "none"}
    p.sediment["series"] = [{"duration_h": 24.0, "q": 100.0}]
    res = run(p)
    pu, ru = channel(S=0.002, L=200 / FT, B=30 / FT, Q=100 / FT ** 3, units="US")
    pu.sediment["inflow"] = {"type": "none"}
    pu.sediment["max_erosion"] = 3.0 / FT
    pu.sediment["series"] = [{"duration_h": 24.0, "q": 100 / FT ** 3}]
    for xs in ru.xs:      # paredes de 5 m también en pies
        xs.sta = [xs.sta[0], xs.sta[0] + 1 / FT, xs.sta[0] + 31 / FT, xs.sta[0] + 32 / FT]
        z0 = xs.elev[1]
        xs.elev = [z0 + 5 / FT, z0, z0, z0 + 5 / FT]
        xs.bank_l, xs.bank_r = xs.sta[1], xs.sta[2]
        xs.n_l = xs.n_c = xs.n_r = 0.03
        xs.prepare()
    resu = run(pu)
    a = np.array(res["reaches"][r.key]["series"]["dz"][-1])
    b = np.array(resu["reaches"][ru.key]["series"]["dz"][-1]) * FT
    assert np.abs(a - b).max() < 0.03 * np.abs(a).max()


def test_series_from_hydrograph_keeps_volume():
    tab = [[0, 10], [6, 100], [12, 40], [24, 10]]
    blocks = SED.series_from_hydrograph(tab, block_h=2.0)
    vol = sum(b["duration_h"] * b["q"] for b in blocks)
    t = np.linspace(0, 24, 2401)
    ref = (getattr(np, "trapezoid", None) or np.trapz)(np.interp(t, [r[0] for r in tab], [r[1] for r in tab]), t)
    assert len(blocks) == 12
    assert abs(vol - ref) / ref < 1e-3


def test_apply_final_bed_and_save():
    p, r = channel()
    p.sediment["inflow"] = {"type": "none"}
    p.sediment["series"] = [{"duration_h": 24.0, "q": 100.0}]
    ok, _, res = SED.run_sediment(p)
    z0 = r.xs[0].ch_min
    n = SED.apply_final_bed(p, res)
    assert n == len(r.xs)
    assert r.xs[0].ch_min < z0 - 0.05
    d = Project.from_dict(p.to_dict())
    assert d.sediment["inflow"]["type"] == "none"


def test_gradation_classes():
    d, f = SED.gradation_classes([[2, 0], [8, 30], [16, 50], [32, 80], [64, 100]])
    assert len(d) == 4 and abs(f.sum() - 1) < 1e-12
    assert abs(SED.d_percentile(d, f, 50) * 1000 - 16.0) < 3.0


if __name__ == "__main__":
    import time
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            t = time.time()
            fn()
            print("OK  %-45s %.1f s" % (name, time.time() - t))
