# -*- coding: utf-8 -*-
"""Pruebas de flujos de detritos y de barro (engine/debris.py + engine/unsteady.py).

Cubre: flujo uniforme Bingham cuadrático y Voellmy contra la solución exacta,
depósito estático de un barro (espesor = τy/(γm·S)), detención de un flujo
Voellmy donde la pendiente es menor que μ, factor de volumen de la mezcla,
unidades inglesas, validación y guardar/abrir."""
import os
import sys
import tempfile
import importlib

import numpy as np

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(_PLUGIN))
_pkg = os.path.basename(_PLUGIN)
_eng = importlib.import_module(_pkg + ".engine")
D = importlib.import_module(_pkg + ".engine.debris")
US = importlib.import_module(_pkg + ".engine.unsteady")
Project, Reach, CrossSection = _eng.Project, _eng.Reach, _eng.CrossSection


def _rh(**kw):
    return dict(D.default_rheology(), **kw)


def channel(rh, S=0.02, Q=50.0, b=20.0, n=0.04, n_xs=41, L=50.0, dur=1.0, dt=10.0,
            units="SI"):
    p = Project()
    p.units = units
    r = Reach("R", "A")
    for i in range(n_xs):
        rs = (n_xs - 1 - i) * L
        z0 = S * rs
        Li = L if i < n_xs - 1 else 0.0
        r.xs.append(CrossSection(rs, [0, 0, b, b], [z0 + 8, z0, z0, z0 + 8], bank_l=0,
                                 bank_r=b, n_l=n, n_c=n, n_r=n, len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [Q]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=dur, dt_s=dt)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph", "table": [[0, Q], [dur, Q]]},
                                 "dn": {"type": "normal", "value": S}}}
    p.unsteady["rheology"] = rh
    return p, r


def fan(rh, Ssteep=0.12, Sfan=0.03, nsteep=25, nfan=40, L=20.0, peak=60.0):
    """Quebrada empinada (10 m de ancho) que desemboca en un cono de 40 m de ancho;
    un pulso de caudal y después nada."""
    p = Project()
    r = Reach("Q", "A")
    n = nsteep + nfan + 1
    z = [0.0] * n
    for i in range(n - 2, -1, -1):
        z[i] = z[i + 1] + L * (Ssteep if i < nsteep else Sfan)
    for i in range(n):
        rs = (n - 1 - i) * L
        Li = L if i < n - 1 else 0.0
        bb = 10.0 if i < nsteep else 40.0
        r.xs.append(CrossSection(rs, [0, 0, bb, bb], [z[i] + 15, z[i], z[i], z[i] + 15],
                                 bank_l=0, bank_r=bb, n_l=.06, n_c=.06, n_r=.06,
                                 len_l=Li, len_c=Li, len_r=Li))
    r.sort()
    p.reaches = [r]
    p.flows = {r.key: [{"rs": r.xs[0].rs, "q": [1.0]}]}
    p.sync_flow_tables()
    p.unsteady.update(duration_h=1.5, dt_s=5.0, out_min=1.0, map_min=15)
    p.unsteady["bcs"] = {r.key: {"up": {"type": "flow_hydrograph",
                                        "table": [[0, 0.5], [0.05, peak], [0.2, 0.0],
                                                  [1.5, 0.0]]},
                                 "dn": {"type": "normal", "value": Sfan}}}
    p.unsteady["initial_q"] = {r.key: 0.5}
    p.unsteady["rheology"] = rh
    return p, r


def run(p):
    lines = []
    ok, _ = p.compute_unsteady(lines.append)
    assert ok, "\n".join(lines[-10:])
    return p.results


def final(p, r):
    s = p.results["unsteady"]["series"][r.key]
    zb = np.array([x.zmin for x in r.xs])
    return np.array(s["ws"][-1]) - zb, np.array(s["q"][-1])


def exact_rect(rh, Q, S, b, n, units="SI"):
    """Profundidad normal exacta en un canal rectangular con la reología rh."""
    rr = D.Rheology(rh, units)

    def sf(h):
        A = b * h
        R = A / (b + 2 * h)
        u = Q / A
        kc = 1.0 if units == "SI" else 1.486
        if rr.type == "bingham":
            return rr.ty_len / R + rr.nu_len * u / R ** 2 + (n * u / kc) ** 2 / R ** (4 / 3)
        return rr.mu + u * u / (rr.xi * R)
    lo, hi = 1e-3, 50.0
    for _ in range(100):
        m = 0.5 * (lo + hi)
        lo, hi = (m, hi) if sf(m) > S else (lo, m)
    return lo


def test_bingham_uniform_flow_matches_exact():
    for cv, S, dur in ((0.35, 0.02, 1.0), (0.45, 0.08, 2.0)):
        rh = _rh(type="bingham", cv=cv, bulk=False)
        p, r = channel(rh, S=S, dur=dur)
        res = run(p)
        h, q = final(p, r)
        he = exact_rect(rh, 50.0, S, 20.0, 0.04)
        assert abs(h[20] - he) / he < 0.005, (cv, h[20], he)
        assert abs(q[20] - 50.0) < 0.1
        assert abs(res["unsteady"]["balance"]["err"]) < 1e-6
        assert res["debris"]["type"] == "bingham"


def test_voellmy_uniform_flow_matches_exact():
    for mu, xi, S in ((0.05, 400.0, 0.10), (0.15, 200.0, 0.20)):
        rh = _rh(type="voellmy", mu=mu, xi=xi, bulk=False)
        p, r = channel(rh, S=S)
        run(p)
        h, _ = final(p, r)
        he = exact_rect(rh, 50.0, S, 20.0, 0.04)
        assert abs(h[20] - he) / he < 0.005, (mu, h[20], he)


def test_mud_stops_with_yield_thickness_and_bulking():
    rh = _rh(type="bingham", cv=0.45, bulk=True)
    p, r = fan(rh)
    res = run(p)
    h, q = final(p, r)
    bal = res["unsteady"]["balance"]
    bf = 1.0 / (1.0 - 0.45)
    # volumen de agua del pulso (trapecios) × factor de volumen
    tb = np.array(p.unsteady["bcs"][r.key]["up"]["table"])
    vw = float(np.sum(0.5 * (tb[1:, 1] + tb[:-1, 1]) * np.diff(tb[:, 0]))) * 3600
    assert abs(bal["vin"] - vw * bf) / (vw * bf) < 1e-3
    assert bal["vout"] < 1.0                       # el barro no llega al final
    assert abs(bal["err"]) < 1e-6
    assert np.max(np.abs(q)) < 1e-6                # todo detenido
    assert res["debris"]["stopped_pct"] == 100.0
    # capa estática en la quebrada: R = τy/(γm·S)  →  h = 10·R/(10 − 2·R)
    rr = D.Rheology(rh)
    Rc = rr.ty_len / 0.12
    hc = 10 * Rc / (10 - 2 * Rc)
    assert np.all(np.abs(h[3:20] - hc) / hc < 0.05), (h[3:20], hc)
    assert h[25:32].max() > 2 * hc                 # depósito en el cambio de pendiente
    d = res["debris"]["reaches"][r.key]
    assert max(d["p_max_kpa"]) > 10 and len(d["h_end"]) == len(r.xs)


def test_voellmy_runs_out_where_slope_below_mu():
    rh = _rh(type="voellmy", mu=0.08, xi=300.0, cv=0.5, bulk=False)
    p, r = fan(rh)
    res = run(p)
    h, q = final(p, r)
    assert res["unsteady"]["balance"]["vout"] < 1.0
    assert np.max(np.abs(q)) < 1e-6
    assert h[:10].max() < 0.02                     # la quebrada (S = 0,12 > μ) se vacía
    assert h[24:34].max() > 2.0                    # se detiene en el cono (S = 0,03 < μ)


def test_water_default_unchanged_and_io():
    p, r = channel(D.default_rheology(), S=0.002, dur=0.5)
    res = run(p)
    assert "debris" not in res
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "x.qras")
        p.unsteady["rheology"] = _rh(type="voellmy", mu=0.12, xi=600.0)
        p.save(f)
        q = Project.load(f)
        assert q.unsteady["rheology"]["type"] == "voellmy"
        assert q.unsteady["rheology"]["xi"] == 600.0


def test_us_units_match_si():
    ft = 0.3048
    rh = _rh(type="bingham", cv=0.35, bulk=False)
    p, r = channel(rh, S=0.02, Q=50.0 / ft ** 3, b=20.0 / ft, n=0.04, L=50.0 / ft, units="US")
    run(p)
    h, _ = final(p, r)
    he = exact_rect(rh, 50.0, 0.02, 20.0, 0.04)
    assert abs(h[20] * ft - he) / he < 0.01, (h[20] * ft, he)


def test_validation_and_materials():
    p, r = channel(_rh(type="bingham", cv=0.9), dur=0.1)
    errs = US.validate(p, p.unsteady)
    assert any("Cv" in e for e in errs)
    p.unsteady["rheology"] = _rh(type="voellmy", xi=0)
    assert any("ξ" in e for e in US.validate(p, p.unsteady))
    for k in D.MATERIALS:
        if k != "manual":
            tau, eta = D.material_props(k, 0.4)
            assert tau > 0 and eta > 0
    tau, eta = D.material_props("aspen1", 0.45)
    assert 1800 < tau < 2000 and 70 < eta < 80
    assert abs(D.bulking_factor(_rh(type="bingham", cv=0.5)) - 2.0) < 1e-12
    assert D.bulking_factor(_rh(type="water")) == 1.0


def test_scripting_and_cli():
    qr = importlib.import_module(_pkg + ".engine.scripting")
    cli = importlib.import_module(_pkg + ".engine.cli")
    p, r = fan(_rh(type="water"))
    try:
        qr.set_fluid(p, "bingham", cv=0.9)
        assert False
    except ValueError:
        pass
    qr.set_fluid(p, "voellmy", mu=0.08, xi=300.0, bulk=False)
    assert qr.run_unsteady(p)
    rows = qr.debris_table(p)
    assert len(rows) == len(r.xs) and max(x["h_end"] for x in rows) > 2.0
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "fan.qras")
        p.unsteady["rheology"] = _rh(type="water")
        p.save(f)
        out = os.path.join(d, "r.csv")
        rc = cli.main(["run", f, "--unsteady", "--fluid", "voellmy", "--mu", "0.08",
                       "--xi", "300", "--csv", out])
        assert rc == 0 and os.path.exists(out)


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
            print("ok", k)
