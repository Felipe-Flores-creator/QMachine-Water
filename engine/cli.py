# -*- coding: utf-8 -*-
"""
QMachine-Water por línea de comandos (sin QGIS, solo NumPy/SciPy).

Desde la carpeta que contiene la carpeta del plugin (por ejemplo, la carpeta
``plugins`` del perfil de QGIS)::

    python -m QMachine_Water.engine.cli info     proyecto.qras
    python -m QMachine_Water.engine.cli run      proyecto.qras [--unsteady] [--csv resultados.csv] [--save]
                                        [--fluid water|bingham|voellmy] [--cv 0.45]
                                        [--material aspen1] [--mu 0.1] [--xi 500]
    python -m QMachine_Water.engine.cli calibrate proyecto.qras observaciones.csv
                                        [--zones both|channel|overbank|single]
                                        [--by-reach] [--min 0.5] [--max 2.0]
                                        [--max-runs 60] [--save calibrado.qras]
    python -m QMachine_Water.engine.cli sweep    proyecto.qras --param flow_factor --values 0.8 1 1.2
                                        [--rs 975] [--csv barrido.csv]

Las observaciones son un CSV con columnas  tramo;rs;perfil;ws[;peso].
"""
import argparse
import sys
import time

from . import scripting as qr


def _out(s=""):
    print(s, flush=True)


def cmd_info(a):
    p = qr.load(a.project)
    _out("%s  (%s)" % (p.title, "SI" if p.units == "SI" else "US"))
    for r in p.reaches:
        st = ", ".join("%s RS %s" % (s.kind, s.label()) for s in r.structures)
        _out("  %s: %d secciones, RS %s a %s%s" % (r.label, len(r.xs),
                                                  r.xs[0].rs_label() if r.xs else "-",
                                                  r.xs[-1].rs_label() if r.xs else "-",
                                                  "; " + st if st else ""))
    _out("  Perfiles: %s" % ", ".join(p.profiles))
    _out("  Subcuencas: %d" % len(p.hydrology.get("basins", [])))
    return 0


def cmd_run(a):
    p = qr.load(a.project)
    t = time.time()
    log = _out if a.verbose else None
    if a.fluid:
        if not a.unsteady:
            _out("--fluid solo vale con --unsteady.")
            return 1
        opt = {k: getattr(a, k) for k in ("cv", "material", "mu", "xi")
               if getattr(a, k) is not None}
        qr.set_fluid(p, a.fluid, **opt)
    ok = qr.run_unsteady(p, log) if a.unsteady else qr.run_steady(p, log)
    _out("Cálculo %s en %.1f s." % ("terminado" if ok else "con errores", time.time() - t))
    if not ok:
        return 2
    rows = qr.results_table(p)
    if a.csv:
        qr.export_csv(rows, a.csv)
        _out("Resultados: %s (%d filas)" % (a.csv, len(rows)))
    else:
        for prof in p.results["profiles"][:6]:
            ws = [x["ws"] for x in rows if x["profile"] == prof]
            _out("  perfil %s: W.S. de %.3f a %.3f" % (prof, min(ws), max(ws)))
    if a.save:
        qr.save(p, a.project)
        _out("Proyecto guardado con resultados.")
    return 0


def cmd_calibrate(a):
    p = qr.load(a.project)
    obs = qr.read_observations_csv(a.observations, p)
    _out("%d observaciones." % len(obs))
    res = qr.calibrate(p, obs, apply=bool(a.save), log=_out,
                       mode="unsteady" if a.unsteady else "steady",
                       groups="reach" if a.by_reach else "global", zones=a.zones,
                       fmin=a.min, fmax=a.max, max_runs=a.max_runs)
    _out("")
    _out("RMSE antes %.4f  ->  después %.4f   (%d corridas, %s)"
         % (res["before"]["rmse"], res["after"]["rmse"], res["runs"], res["method"]))
    for g, (fc, fo) in res["factors"].items():
        name = "todo el modelo" if g == "*" else g
        _out("  %s: factor cauce %.3f, factor planicies %.3f" % (name, fc, fo))
    for row in res["table"]:
        _out("  %-40s obs %.3f  antes %+.3f  después %+.3f"
             % (row["label"], row["obs"], row["before"] - row["obs"],
                row["after"] - row["obs"]))
    if a.save:
        qr.save(p, a.save)
        _out("Proyecto con n calibrados: %s" % a.save)
    return 0


def cmd_sweep(a):
    p = qr.load(a.project)
    rows = qr.sweep(p, a.param, a.values, rs=a.rs, reach=a.reach, unsteady=a.unsteady)
    for x in rows:
        if x.get("ok") is False:
            _out("  %g: no convergió" % x["value"])
        else:
            _out("  %-8g %-12s RS %-10g W.S. %.3f  V %.2f"
                 % (x["value"], x["profile"], x["rs"], x["ws"], x["vel"] or 0))
    if a.csv:
        qr.export_csv([x for x in rows if x.get("ok") is not False], a.csv)
        _out("Resultados: %s" % a.csv)
    return 0


def cmd_sediment(a):
    p = qr.load(a.project)
    t = time.time()
    opts = {}
    if a.method:
        opts["method"] = a.method
    if a.inflow_factor is not None:
        opts["inflow"] = dict(p.sediment.get("inflow") or {}, type="equilibrium",
                              factor=a.inflow_factor)
    if a.clear_water:
        opts["inflow"] = dict(p.sediment.get("inflow") or {}, type="none")
    res = qr.run_sediment(p, _out if a.verbose else None, apply_bed=bool(a.apply_bed),
                          **opts)
    b = res["balance"]
    vu = "m³" if res["units"] == "SI" else "ft³"
    _out("Sedimentos: %g h en %.1f s (%d pasos, %d cálculos hidráulicos)."
         % (res["times_h"][-1], time.time() - t, res["steps"], res["hydraulic_runs"]))
    _out("  entra %.1f %s, sale %.1f %s, queda en el lecho %+.1f %s (balance %.2g %%)"
         % (b["in"], vu, b["out"], vu, b["stored"], vu, b["error_pct"]))
    rows = qr.sediment_table(p)
    lo = min(rows, key=lambda r: r["dz"])
    hi = max(rows, key=lambda r: r["dz"])
    _out("  erosión máx. %.3f en %s RS %g; depósito máx. %.3f en %s RS %g"
         % (lo["dz"], lo["reach"], lo["rs"], hi["dz"], hi["reach"], hi["rs"]))
    if a.csv:
        qr.export_csv(rows, a.csv)
        _out("Resultados: %s (%d filas)" % (a.csv, len(rows)))
    if a.save:
        qr.save(p, a.save)
        _out("Proyecto guardado: %s" % a.save)
    return 0


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover
        pass
    ap = argparse.ArgumentParser(prog="python -m QMachine_Water.engine.cli",
                                 description="QMachine-Water sin ventanas: calcular, calibrar el n, "
                                             "sedimentos y escenarios.")
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("info", help="resumen del proyecto")
    s.add_argument("project")
    s.set_defaults(fn=cmd_info)
    s = sp.add_parser("run", help="calcular flujo permanente o no permanente")
    s.add_argument("project")
    s.add_argument("--unsteady", action="store_true")
    s.add_argument("--fluid", choices=["water", "bingham", "voellmy"],
                   help="fluido del flujo no permanente (barro o detritos)")
    s.add_argument("--cv", type=float, help="concentración volumétrica de sedimento")
    s.add_argument("--material", help="material Bingham (aspen1, glenwood1, ...)")
    s.add_argument("--mu", type=float, help="fricción de Voellmy")
    s.add_argument("--xi", type=float, help="turbulencia de Voellmy (m/s²)")
    s.add_argument("--csv")
    s.add_argument("--save", action="store_true", help="guardar el proyecto con resultados")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_run)
    s = sp.add_parser("calibrate", help="calibrar el n contra niveles observados")
    s.add_argument("project")
    s.add_argument("observations", help="CSV: tramo;rs;perfil;ws[;peso]")
    s.add_argument("--zones", default="both", choices=["both", "channel", "overbank", "single"])
    s.add_argument("--by-reach", action="store_true", help="un juego de factores por tramo")
    s.add_argument("--min", type=float, default=0.5)
    s.add_argument("--max", type=float, default=2.0)
    s.add_argument("--max-runs", type=int, default=60)
    s.add_argument("--unsteady", action="store_true")
    s.add_argument("--save", help="guardar el proyecto calibrado en este archivo")
    s.set_defaults(fn=cmd_calibrate)
    s = sp.add_parser("sweep", help="barrido de escenarios")
    s.add_argument("project")
    s.add_argument("--param", default="flow_factor",
                   choices=["flow_factor", "n_factor", "n_channel", "n_overbank"])
    s.add_argument("--values", type=float, nargs="+", required=True)
    s.add_argument("--rs", type=float)
    s.add_argument("--reach")
    s.add_argument("--unsteady", action="store_true")
    s.add_argument("--csv")
    s.set_defaults(fn=cmd_sweep)
    s = sp.add_parser("sediment", help="transporte de sedimentos con lecho móvil")
    s.add_argument("project")
    s.add_argument("--method", choices=["mpm", "wp", "eh", "wc"])
    s.add_argument("--inflow-factor", type=float, help="aporte = capacidad × factor")
    s.add_argument("--clear-water", action="store_true", help="sin aporte de sedimento")
    s.add_argument("--apply-bed", action="store_true", help="dejar el lecho final en la "
                                                            "geometría (use con --save)")
    s.add_argument("--csv")
    s.add_argument("--save", help="guardar el proyecto en este archivo")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_sediment)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except ValueError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
