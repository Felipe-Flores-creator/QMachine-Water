# -*- coding: utf-8 -*-
"""Pruebas de la calibración automática de n (engine/calibration.py) y del
scripting (engine/scripting.py, engine/cli.py).
Ejecutar:  python -m pytest tests  (o python tests/test_calibration.py)

Casos con solución conocida: se generan observaciones con un n "verdadero",
se parte de otro n y la calibración debe recuperar los factores."""
import csv
import os
import subprocess
import sys
import tempfile
import importlib

import numpy as np

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(_PLUGIN))
_pkg = os.path.basename(_PLUGIN)
_eng = importlib.import_module(_pkg + ".engine")
CAL = importlib.import_module(_pkg + ".engine.calibration")
SC = importlib.import_module(_pkg + ".engine.scripting")
CrossSection, Project, Reach = _eng.CrossSection, _eng.Project, _eng.Reach


def valley(nc=0.035, nob=0.06, S=0.002, n_xs=16, L=150.0):
    """Cauce de 20 m con planicies anchas: el cauce y las planicies influyen distinto."""
    p = Project()
    r = Reach("R", "A")
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        z0 = S * rs
        Li = L if i < n_xs - 1 else 0.0
        r.xs.append(CrossSection(rs, [0, 60, 80, 82, 102, 104, 124, 184],
                                 [z0 + 6, z0 + 2.6, z0 + 2.5, z0, z0, z0 + 2.5, z0 + 2.6,
                                  z0 + 6], bank_l=80, bank_r=104, n_l=nob, n_c=nc, n_r=nob,
                                 len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.profiles = ["Bajo", "Alto"]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [60.0, 600.0]}]}
    p.bcs = {r.key: {"up": [{"type": "critical"}] * 2,
                     "dn": [{"type": "normal", "value": S}] * 2}}
    p.sync_flow_tables()
    return p, r


def observations(p, r, rs_list):
    p.compute()
    obs = []
    for j, prof in enumerate(p.profiles):
        for rs in rs_list:
            rec = p.result(r.key, j, rs)
            obs.append({"reach": r.key, "rs": rs, "profile": prof, "ws": rec["ws"]})
    return obs


def test_steady_two_factors_recovered():
    truth, rt = valley(0.035, 0.06)
    obs = observations(truth, rt, [2100.0, 1500.0, 900.0, 450.0])
    p, r = valley(0.025, 0.04)              # factores verdaderos 1,4 y 1,5
    cal = CAL.default_calibration()
    cal.update(observations=obs, zones="both", max_runs=40)
    res = CAL.calibrate(p, cal)
    fc, fo = res["factors"]["*"]
    assert abs(fc - 1.4) < 0.03 and abs(fo - 1.5) < 0.06, (fc, fo)
    assert res["after"]["rmse"] < 0.005 < res["before"]["rmse"], res["after"]
    assert res["runs"] <= 45
    assert p.reaches[0].xs[0].n_c == 0.025          # el proyecto no se tocó
    CAL.apply_factors(p, res["factors"])
    assert abs(p.reaches[0].xs[3].n_c - 0.035) < 0.001
    assert abs(p.reaches[0].xs[3].n_l - 0.06) < 0.003


def test_single_factor_and_validation():
    truth, rt = valley(0.04, 0.04)
    obs = observations(truth, rt, [1800.0, 600.0])
    p, r = valley(0.03, 0.03)
    cal = CAL.default_calibration()
    cal.update(observations=obs, zones="single", max_runs=25)
    res = CAL.calibrate(p, cal)
    f = res["factors"]["*"][0]
    assert abs(f - 4 / 3) < 0.02, f
    # observaciones inválidas
    cal["observations"] = [{"reach": r.key, "rs": 99999.0, "profile": "Bajo", "ws": 1.0},
                           {"reach": r.key, "rs": 300.0, "profile": "X", "ws": 1.0}]
    try:
        CAL.calibrate(p, cal)
        raise AssertionError("debía fallar")
    except ValueError as e:
        assert "fuera del tramo" in str(e) and "no existe" in str(e)


def test_unsteady_stage_hydrograph():
    def chan(n):
        p = Project()
        r = Reach("R", "A")
        for i in range(21):
            rs = (20 - i) * 250.0
            z0 = 0.001 * rs
            Li = 250.0 if i < 20 else 0.0
            r.xs.append(CrossSection(rs, [0, 0, 20, 20], [z0 + 8, z0, z0, z0 + 8], bank_l=0,
                                     bank_r=20, n_l=n, n_c=n, n_r=n,
                                     len_l=Li, len_c=Li, len_r=Li))
        r.sort()
        p.reaches = [r]
        p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [20.0]}]}
        p.sync_flow_tables()
        p.unsteady.update(duration_h=8.0, dt_s=120.0, out_min=15.0)
        p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                            "table": [[0, 20], [1, 20], [3, 120], [6, 20],
                                                      [8, 20]]},
                                     "dn": {"type": "normal", "value": 0.001}}}
        return p, r
    t, rt = chan(0.035)
    t.compute_unsteady()
    U = t.results["unsteady"]
    i = U["series"][rt.key]["rs"].index(2500.0)
    table = [[th, row[i]] for th, row in zip(U["times_h"], U["series"][rt.key]["ws"])][::2]
    p, r = chan(0.028)
    cal = CAL.default_calibration()
    cal.update(mode="unsteady", zones="single", max_runs=15,
               observations=[{"reach": r.key, "rs": 2500.0, "table": table}])
    res = CAL.calibrate(p, cal)
    f = res["factors"]["*"][0]
    assert abs(f - 1.25) < 0.04, f
    assert res["after"]["rmse"] < 0.01


def test_scripting_api_and_cli():
    p, r = valley()
    d = tempfile.mkdtemp()
    path = os.path.join(d, "v.qras")
    p.save(path)
    p2 = SC.load(path)
    ok = SC.run_steady(p2)
    assert ok
    rows = SC.results_table(p2)
    assert len(rows) == 2 * len(r.xs) and {"reach", "rs", "profile", "ws", "q", "vel"} <= set(rows[0])
    out = os.path.join(d, "t.csv")
    SC.export_csv(rows, out)
    with open(out, encoding="utf-8-sig") as fh:
        assert len(list(csv.DictReader(fh, delimiter=";"))) == len(rows)
    # barrido de escenarios: caudal x 0,5 / 1 / 1,5
    sw = SC.sweep(p2, "flow_factor", [0.5, 1.0, 1.5], rs=1500.0)
    ws = [s["ws"] for s in sw if s["profile"] == "Alto"]
    assert ws[0] < ws[1] < ws[2]
    sw = SC.sweep(p2, "n_factor", [0.8, 1.2], rs=1500.0)
    assert sw[0]["ws"] < sw[-1]["ws"]
    # línea de comandos
    env = dict(os.environ, PYTHONPATH=os.path.dirname(_PLUGIN))
    cmd = [sys.executable, "-m", _pkg + ".engine.cli", "run", path, "--csv", out]
    r1 = subprocess.run(cmd, capture_output=True, text=True, env=env, encoding="utf-8")
    assert r1.returncode == 0, r1.stderr
    assert "Cálculo" in r1.stdout or "perfil" in r1.stdout.lower()
    # calibración desde un CSV de observaciones
    truth, rt = valley(0.035, 0.06)
    obs = observations(truth, rt, [2100.0, 900.0])
    pc, _ = valley(0.03, 0.05)
    pc.save(path)
    ocsv = os.path.join(d, "obs.csv")
    with open(ocsv, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["tramo", "rs", "perfil", "ws"])
        for o in obs:
            w.writerow([rt.label, o["rs"], o["profile"], "%.4f" % o["ws"]])
    outp = os.path.join(d, "cal.qras")
    cmd = [sys.executable, "-m", _pkg + ".engine.cli", "calibrate", path, ocsv,
           "--zones", "single", "--max-runs", "20", "--save", outp]
    r2 = subprocess.run(cmd, capture_output=True, text=True, env=env, encoding="utf-8")
    assert r2.returncode == 0, r2.stderr + r2.stdout
    assert os.path.exists(outp) and "RMSE" in r2.stdout
    pc2 = Project.load(outp)
    assert pc2.reaches[0].xs[0].n_c > 0.03


if __name__ == "__main__":
    import time
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t = time.time()
            fn()
            print("OK  %-45s %.1f s" % (name, time.time() - t))
