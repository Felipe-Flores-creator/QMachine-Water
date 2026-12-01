# -*- coding: utf-8 -*-
"""Pruebas de la hidrología lluvia–caudal (engine/hydrology.py).
Ejecutar:  python -m pytest tests  (o python tests/test_hydrology.py)

Cubre: lámina efectiva del número de curva, Green-Ampt contra la solución
analítica con encharcamiento, bloques alternos (lluvia total = IDF), SCS tipo II,
volumen y caudal máximo del hidrograma unitario del SCS, caudal base, unidades US,
conexión con el flujo no permanente (simulación completa) y guardar/abrir."""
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
H = importlib.import_module(_pkg + ".engine.hydrology")
CrossSection, Project, Reach = _eng.CrossSection, _eng.Project, _eng.Reach


def test_curve_number_depth():
    P, CN = 100.0, 80.0
    S = 25400 / CN - 254
    pe_exact = (P - 0.2 * S) ** 2 / (P + 0.8 * S)
    rain = np.full(50, P / 50)
    pe = H.losses_scs(rain, CN)
    assert abs(pe.sum() - pe_exact) < 1e-9
    assert np.all(pe >= 0) and pe[:5].sum() == 0.0        # primero se cubre Ia
    # λ = 0,05
    pe05 = H.losses_scs(rain, CN, 0.05).sum()
    assert abs(pe05 - (P - 0.05 * S) ** 2 / (P + 0.95 * S)) < 1e-9


def test_green_ampt_ponded_analytic():
    """Lluvia muy intensa: encharcado desde el inicio, F(t) analítico:
    Ks·t = F − ψΔθ·ln(1 + F/(ψΔθ))."""
    ks, psi, dth = 10.9, 110.1, 0.3
    sd = psi * dth
    dt = 1.0 / 600.0
    n = 1200                                   # 2 h
    rain = np.full(n, 500.0 * dt)              # 500 mm/h
    pe = H.losses_ga(rain, dt, ks, psi, dth)
    F_num = (rain - pe).sum()
    t = n * dt
    F = ks * t + sd
    for _ in range(100):                        # Newton sobre la ecuación implícita
        g = F - sd * math.log(1 + F / sd) - ks * t
        F -= g / (1 - sd / (F + sd))
    assert abs(F_num - F) / F < 0.01, (F_num, F)
    # lluvia menor que Ks: todo infiltra
    pe = H.losses_ga(np.full(100, 0.5 * ks * dt), dt, ks, psi, dth)
    assert pe.sum() == 0.0


def test_initial_constant():
    rain = np.array([5.0, 5.0, 10.0, 10.0])
    pe = H.losses_ic(rain, 1.0, 8.0, 2.0)
    assert np.allclose(pe, [0.0, 0.0, 8.0, 8.0])


def test_storms():
    # bloques alternos: la lluvia total es i(D)·D y el mayor bloque queda al centro
    st = {"method": "idf", "a": 1200.0, "b": 12.0, "c": 0.8, "duration_h": 6.0, "peak": 0.5,
          "block_min": 15.0}
    t, c = H.storm_cumulative(st)
    D = 360.0
    assert abs(c[-1] - H.idf_intensity(D, 1200, 12, 0.8) * D / 60.0) < 1e-9
    inc = np.diff(c)
    assert int(np.argmax(inc)) == len(inc) // 2
    assert abs(inc.max() - H.idf_intensity(15, 1200, 12, 0.8) * 0.25) < 1e-9
    # SCS tipo II: total y concentración alrededor de las 12 h
    rain = H.hyetograph({"method": "scs2", "total": 100.0, "duration_h": 24.0}, 0.25, 96)
    assert abs(rain.sum() - 100.0) < 1e-9
    assert abs(rain[44:50].sum() - (0.735 - 0.235) * 100) < 1e-9      # 11 h a 12,5 h
    # tabla de incrementos
    rain = H.hyetograph({"method": "table", "table": [[1, 10], [2, 30], [3, 5]]}, 0.5, 8)
    assert np.allclose(rain, [5, 5, 15, 15, 2.5, 2.5, 0, 0])


def test_unit_hydrograph_volume_and_peak():
    A, tc, dt = 25.0, 3.0, 0.1
    uh = H.scs_unit_hydrograph(A, tc, dt)
    assert abs(uh.sum() * dt * 3600 - A * 1e3) < 1e-6        # 1 mm sobre A
    tp = dt / 2 + 0.6 * tc
    qp = 0.208 * A / tp
    assert abs(uh.max() - qp) / qp < 0.03
    assert abs(np.argmax(uh) * dt - tp) <= dt


def test_basin_mass_balance_and_baseflow():
    hd = H.default_hydrology()
    hd.update(dt_min=10.0, duration_h=48.0)
    hd["storm"].update(method="scs2", total=90.0, duration_h=24.0)
    b = H.default_basin()
    b.update(area=40.0, tc_h=4.0, impervious=10.0)
    b["loss"].update(method="scs", cn=78.0)
    b["base"].update(method="recession", q0=2.0, k=0.8)
    res = H.basin_hydrograph(b, hd)
    S = 25400 / 78 - 254
    pe = 0.1 * 90 + 0.9 * (90 - 0.2 * S) ** 2 / (90 + 0.8 * S)
    assert abs(res["Pe"] - pe) < 1e-6
    vol_out = res["q_direct"].sum() * res["dt_h"] * 3600
    assert abs(vol_out - pe * 40 * 1e3) / (pe * 40e3) < 1e-3     # todo sale en 48 h
    assert abs(res["q_base"][0] - 2.0) < 1e-12
    assert abs(res["q_base"][-1] - 2.0 * 0.8 ** 2) < 1e-9
    assert 12.0 < res["t_peak"] < 20.0 and res["q_peak"] > 2.0


def test_us_units():
    hd = H.default_hydrology()
    hd["storm"].update(method="scs2", total=4.0, duration_h=24.0)        # pulgadas
    b = H.default_basin()
    b.update(area=10.0, tc_h=3.0)                                        # mi²
    b["base"]["method"] = "none"
    us = H.basin_hydrograph(b, hd, "US")
    hd["storm"]["total"] = 4.0 * 25.4
    b["area"] = 10.0 * H.KM2_PER_MI2
    si = H.basin_hydrograph(b, hd, "SI")
    assert abs(us["q_peak"] - si["q_peak"] * H.CFS_PER_CMS) < 1e-6 * us["q_peak"]
    assert abs(us["Pe"] * 25.4 - si["Pe"]) < 1e-9


def test_apply_to_unsteady_and_run():
    p = Project()
    r = Reach("R", "A")
    S, L, b = 0.002, 250.0, 20.0
    for i in range(21):
        rs = (20 - i) * L
        z0 = S * rs
        Li = L if i < 20 else 0.0
        r.xs.append(CrossSection(rs, [0, 0, b, b], [z0 + 8, z0, z0, z0 + 8], bank_l=0,
                                 bank_r=b, n_l=0.035, n_c=0.035, n_r=0.035,
                                 len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [5.0]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=12.0, dt_s=60.0)
    p.unsteady["bcs"] = {r.key: {"up": None, "dn": {"type": "normal", "value": S}}}
    hd = p.hydrology
    hd.update(dt_min=10.0, duration_h=18.0)
    hd["storm"].update(method="idf", a=900.0, b=10.0, c=0.75, duration_h=3.0, peak=0.4)
    b1 = H.default_basin("Alta")
    b1.update(area=30.0, tc_h=1.5)
    b1["base"].update(method="constant", q0=5.0)
    b1["target"] = {"kind": "up", "reach": r.key, "rs": None}
    b2 = H.default_basin("Quebrada")
    b2.update(area=8.0, tc_h=0.8)
    b2["base"].update(method="constant", q0=1.0)
    b2["target"] = {"kind": "lateral", "reach": r.key, "rs": 2500.0}
    hd["basins"] = [b1, b2]
    msgs = H.apply_to_unsteady(p)
    assert any("Aguas arriba" in m for m in msgs) and any("lateral" in m for m in msgs)
    assert any("alárguela" in m for m in msgs)
    up = p.unsteady["bcs"][r.key]["up"]
    assert up["type"] == "flow_hydrograph" and up["table"][0][1] == 5.0
    assert len(p.unsteady["lateral"]) == 1
    H.apply_to_unsteady(p)                        # repetir no duplica el lateral
    assert len(p.unsteady["lateral"]) == 1
    p.unsteady["duration_h"] = 18.0
    lines = []
    ok, _ = p.compute_unsteady(lines.append)
    assert ok, lines
    s = p.results["unsteady"]["series"][r.key]
    q = np.array(s["q"])
    qin = max(v for _, v in up["table"])
    assert q[:, -1].max() > 0.5 * qin              # la crecida sale por el extremo
    # guardar / abrir
    path = os.path.join(tempfile.mkdtemp(), "h.qras")
    p.save(path)
    p2 = Project.load(path)
    assert p2.hydrology["basins"][1]["target"]["rs"] == 2500.0
    assert p2.hydrology["storm"]["method"] == "idf"


if __name__ == "__main__":
    import time
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t = time.time()
            fn()
            print("OK  %-45s %.1f s" % (name, time.time() - t))
