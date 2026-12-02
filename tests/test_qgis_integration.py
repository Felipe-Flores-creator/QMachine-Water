# -*- coding: utf-8 -*-
"""Prueba de integración con QGIS (sin pantalla).
Ejecutar con el Python de QGIS:  python-qgis.bat tests/test_qgis_integration.py"""
import math
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("QRAS_WATCH"):          # depuración: pila del hilo principal cada 60 s
    import threading
    import traceback as _tb

    def _watch(main_id=threading.main_thread().ident):
        import time as _t
        while True:
            _t.sleep(60)
            fr = sys._current_frames().get(main_id)
            with open(os.environ["QRAS_WATCH"], "a", encoding="utf-8") as fh:
                fh.write("---- %s\n%s" % (_t.strftime("%H:%M:%S"),
                                          "".join(_tb.format_stack(fr)) if fr else "?"))
    threading.Thread(target=_watch, daemon=True).start()
_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.basename(_PLUGIN)
sys.path.insert(0, os.path.dirname(_PLUGIN))

import numpy as np  # noqa: E402
from osgeo import gdal, osr  # noqa: E402
from qgis.core import (QgsApplication, QgsRasterLayer, QgsVectorLayer, QgsFeature,  # noqa: E402
                       QgsGeometry, QgsPointXY, QgsProject)

app = QgsApplication([], True)
app.initQgis()

import importlib  # noqa: E402

Project = importlib.import_module(PKG + ".engine.project").Project
gt = importlib.import_module(PKG + ".gis.geometry_tools")
map_results = importlib.import_module(PKG + ".gis.mapping").map_results

TMP = os.path.join(tempfile.gettempdir(), "qras_it")
os.makedirs(TMP, exist_ok=True)
X0, Y0 = 300000.0, 6300000.0


def yc(x):
    return Y0 + 200 + 60 * np.sin((np.asarray(x) - X0) / 400.0)


def make_dem(path):
    nx, ny, cs = 800, 400, 2.5
    xs = X0 + (np.arange(nx) + 0.5) * cs
    ys = Y0 + 400 * 2.5 / 2.5 - (np.arange(ny) + 0.5) * cs + 600
    X, Y = np.meshgrid(xs, ys)
    d = np.abs(Y - yc(X))
    bed = 100 + 0.002 * (X0 + 2000 - X)
    z = bed + np.where(d < 12, 0.0, np.where(d < 18, (d - 12) / 6 * 3, 3 + (d - 18) * 0.03))
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(path, nx, ny, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((X0, cs, 0, Y0 + 400 * 2.5 / 2.5 + 600, 0, -cs))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32719)
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(z.astype(np.float32))
    ds = None


def main():
    dem_path = os.path.join(TMP, "dem.tif")
    make_dem(dem_path)
    dem = QgsRasterLayer(dem_path, "dem")
    assert dem.isValid()
    QgsProject.instance().addMapLayer(dem)
    cl = gt.memory_layer("LineString", "eje", "EPSG:32719",
                         [("River", "string(20)"), ("Reach", "string(20)")])
    f = QgsFeature(cl.fields())
    f.setGeometry(QgsGeometry.fromPolylineXY(
        [QgsPointXY(X0 + 20 + i * 19.5, float(yc(X0 + 20 + i * 19.5))) for i in range(100)]))
    f.setAttributes(["Rio Test", "Principal"])
    cl.dataProvider().addFeatures([f])
    QgsProject.instance().addMapLayer(cl)
    xsl, n = gt.generate_xs_lines(cl, 100.0, 160.0)
    print("XS generadas:", n)
    reaches, crs, warns = gt.import_geometry(dem, cl, "River", "Reach", xsl)
    print("Import:", len(reaches), [len(r.xs) for r in reaches], crs, warns[:3])
    r = reaches[0]
    x0 = r.xs[0]
    print("XS0 RS=%.1f pts=%d banks=%.1f/%.1f len=%.1f" % (x0.rs, len(x0.sta), x0.bank_l,
                                                           x0.bank_r, x0.len_c))
    p = Project()
    p.reaches = reaches
    p.crs = crs
    p.profiles = ["Q50", "Q300"]
    p.sync_flow_tables()
    p.flows[r.key][0]["q"] = [50.0, 300.0]
    for b in p.bcs[r.key]["dn"]:
        b.update(type="normal", value=0.002)
    ok, msgs = p.compute(print)
    assert ok
    rec = p.results["data"][r.key][1][len(r.xs) // 2]
    print("Medio: WS=%.3f depth=%.2f V=%.2f Fr=%.2f" % (rec["ws"], rec["max_depth"],
                                                       rec["vel_chnl"], rec["froude_chl"]))
    layers = map_results(p, 1, dem, os.path.join(TMP, "maps"),
                         {"wse": True, "depth": True, "vel": True, "boundary": True,
                          "xs_layer": True}, log=print)
    dp = gdal.Open(layers[1].source())
    arr = dp.GetRasterBand(1).ReadAsArray()
    wet = arr[arr != -9999]
    print("Profundidad: celdas=%d max=%.2f media=%.2f" % (wet.size, wet.max(), wet.mean()))
    assert wet.size > 1000 and 0 < wet.max() < 10
    p.save(os.path.join(TMP, "it.qras"))

    # ---- GUI
    QRasMainWindow = importlib.import_module(PKG + ".gui.main_window").QRasMainWindow
    w = QRasMainWindow(None)
    w.set_project(Project.load(os.path.join(TMP, "it.qras")))
    w.show()
    w.show_geometry()
    g = w.windows["geom"]
    g.lstXS.setCurrentRow(3)
    g.spN[1].setValue(0.04)
    assert g.commit(True)
    w.show_flow()
    w.windows["flow"].apply()
    w.show_run()
    w.windows["run"].rb["mixed"].setChecked(True)
    w.windows["run"].run()
    print(w.windows["run"].log.toPlainText().splitlines()[-1])
    for m in ("show_xs", "show_profile", "show_rating", "show_xyz", "show_table", "show_summary"):
        getattr(w, m)()
    xw = w.windows["xs"]
    xw.gbVel.setChecked(True)
    xw.step_rs(2)
    pw = w.windows["profile"]
    for i in range(pw.cbVar.count()):
        pw.cbVar.setCurrentIndex(i)
    tw = w.windows["table"]
    for i in range(tw.cbTable.count()):
        tw.cbTable.setCurrentIndex(i)
    print("Filas tabla:", tw.tbl.rowCount())
    w.load_example.__func__  # noqa
    eng = importlib.import_module(PKG + ".engine.project")
    example_project = eng.example_project
    w.set_project(example_project())
    w.show_geometry()
    w.windows["geom"].interpolate  # noqa
    w.show_run()
    w.windows["run"].run()
    w.show_xyz()
    w.windows["xyz"].redraw()
    # ---- red con unión y vertedero + herramientas nuevas
    w.set_project(eng.example_network_project())
    w.show_run()
    w.windows["run"].run()
    assert "Cálculo completado" in w.windows["run"].log.toPlainText()
    w.show_junctions()
    jd = w.windows["junctions"]
    assert jd.lst.count() == 1 and jd.apply()
    w.show_structures()
    sd = w.windows["structures"]
    sd.cbReach.setCurrentIndex(2)
    assert sd.lst.count() == 1 and sd.commit(True)
    sd.add_gate()
    assert sd.commit(True) and len(w.project.reaches[2].structures[0].gates) == 2
    # ---- puentes y alcantarillas
    w.show_crossings()
    cd = w.windows["crossings"]
    cd.cbReach.setCurrentIndex(0)
    assert cd.lst.count() == 0
    r0 = w.project.reaches[0]
    r0.sort()
    rs_b = 0.5 * (r0.xs[0].rs + r0.xs[1].rs)
    rs_c = 0.5 * (r0.xs[1].rs + r0.xs[2].rs)
    from qgis.PyQt.QtWidgets import QInputDialog
    cdm = importlib.import_module(PKG + ".gui.crossing_dialogs")
    warned = []
    cdm.warn = lambda parent, text, *a: warned.append(text)
    _orig = QInputDialog.getDouble
    QInputDialog.getDouble = staticmethod(lambda *a, **k: (rs_b, True))
    cd.new("bridge")
    QInputDialog.getDouble = staticmethod(lambda *a, **k: (rs_c, True))
    cd.new("culvert")
    QInputDialog.getDouble = staticmethod(lambda *a, **k: (0.5 * (rs_b + r0.xs[1].rs), True))
    cd.new("culvert")                       # mismo intervalo que el puente: rechazado
    QInputDialog.getDouble = _orig
    assert cd.lst.count() == 2 and any("solo cabe una" in t for t in warned), warned
    cd.lst.setCurrentRow(0)
    assert cd.cur.kind == "bridge" and cd.stack.currentIndex() == 0
    cd.tblPiers.set_rows([[r0.xs[0].bank_l + 5, 1.0]])
    assert cd.commit(True) and len(cd.cur.piers) == 1
    cd.lst.setCurrentRow(1)
    assert cd.cur.kind == "culvert" and cd.stack.currentIndex() == 1
    cd.spBarrels.setValue(3)
    assert cd.commit(True) and cd.cur.barrels == 3
    sd.cbReach.setCurrentIndex(0)
    assert sd.lst.count() == 0             # el editor de vertederos no los muestra
    w.show_run()
    w.windows["run"].run()
    assert "Cálculo completado" in w.windows["run"].log.toPlainText()
    kinds = {s["label"] for s in w.project.results["structures"]}
    assert len(kinds) == 3, kinds
    w.show_profile()
    w.windows["profile"].redraw()
    # ---- hidrología lluvia–caudal
    hgm = importlib.import_module(PKG + ".gui.hydrology_gui")
    said = []
    hgm.info = hgm.warn = lambda parent, text, *a: said.append(text)
    w.show_hydrology()
    hd = w.windows["hydrology"]
    hd.cbStorm.setCurrentIndex(hd.cbStorm.findData("idf"))
    hd.new_basin()
    hd.new_basin()
    assert hd.lst.count() == 2
    hd.cbLoss.setCurrentIndex(hd.cbLoss.findData("ga"))
    hd.cbSoil.setCurrentIndex(hd.cbSoil.findData("Franco"))
    res = hd.compute()
    assert res is not None and res["q_peak"] > 0
    hd.lst.setCurrentRow(0)
    hd.send()
    assert any("enviados" in t for t in said), said
    up = w.project.unsteady["bcs"][w.project.reaches[0].key]["up"]
    assert up["type"] == "flow_hydrograph" and len(up["table"]) > 10
    assert len(w.project.hydrology["basins"]) == 2
    assert w.project.hydrology["basins"][1]["loss"]["method"] == "ga"
    hd.close()
    # ---- calibración automática de n y ayuda de scripting
    cgm = importlib.import_module(PKG + ".gui.calibration_gui")
    cgm.info = cgm.warn = lambda parent, text, *a: said.append(text)
    cgm.ask = lambda *a, **k: True
    w.show_run()
    w.windows["run"].run()
    r0 = w.project.reaches[0]
    w.show_calibration()
    cw = w.windows["calibration"]
    for rs_obs in (r0.xs[1].rs, r0.xs[-2].rs):
        rec = w.project.result(r0.key, len(w.project.profiles) - 1, rs_obs)
        cw.add_row({"reach": r0.key, "rs": rs_obs, "profile": w.project.profiles[-1],
                    "ws": rec["ws"] + 0.15, "weight": 1.0})
    cw.cbZones.setCurrentIndex(cw.cbZones.findData("single"))
    cw.spRuns.setValue(12)
    n_before = r0.xs[1].n_c
    cw.run()
    assert cw.result is not None and cw.result["factors"]["*"][0] > 1.0, said[-3:]
    assert cw.tblRes.rowCount() == 2
    cw.apply()
    assert r0.xs[1].n_c > n_before
    assert w.project.results is None          # los resultados viejos ya no valen
    w.windows["run"].run()                    # recalcular con los n calibrados
    assert len(w.project.calibration["observations"]) == 2
    cw.close()
    w.show_scripting()
    assert "qr.calibrate" in w.windows["scripting"].ed.toPlainText()
    w.windows["scripting"].close()
    # ---- transporte de sedimentos (lecho móvil)
    sgm = importlib.import_module(PKG + ".gui.sediment_gui")
    sgm.info = sgm.warn = lambda parent, text, *a: said.append(text)
    sgm.ask = lambda *a, **k: True
    w.show_sediment()
    sw = w.windows["sediment"]
    free = [r for r in w.project.reaches if w.project.junction_up_of(r.key) is None]
    nfree = len(free)
    assert sw.tblSer.columnCount() == 2 + max(nfree, 1)
    sw.tblGrad.set_rows([[1.0, 0.0], [4.0, 40.0], [16.0, 80.0], [32.0, 100.0]])
    sw._update_grad_label()
    assert "3 clase" in sw.lblGrad.text(), sw.lblGrad.text()
    sw.cbInflow.setCurrentIndex(sw.cbInflow.findData("none"))
    qs = {r.key: w.project.xs_flows(r, 0)[0] for r in free}
    sw._fill_series([{"duration_h": 12.0, "ws_dn": None,
                      "q": qs if nfree > 1 else qs[free[0].key]}])
    sw.run()
    sr = w.project.sed_results
    assert sr is not None and sr["times_h"][-1] == 12.0, said[-3:]
    assert sr["balance"]["out"] > 0 and abs(sr["balance"]["error_pct"]) < 1e-6
    for i in range(sw.tabs.count()):
        sw.tabs.setCurrentIndex(i)
    assert sw.tblRes.rowCount() == len(w.project.reaches[0].xs)
    z0 = free[0].xs[0].ch_min
    sw.apply()
    assert free[0].xs[0].ch_min < z0
    assert "entra" in w.lbl["sed"].text()
    sw.close()
    assert w.project.sediment["inflow"]["type"] == "none"
    w.show_bcs.__func__  # noqa
    w.show_xs()
    xw = w.windows["xs"]
    xw.gbVel.setChecked(True)
    w.show_profile()
    pw = w.windows["profile"]
    pw.chkPath.setChecked(True)
    pw.cbVar.setCurrentIndex(1)
    pw.cbVar.setCurrentIndex(0)
    w.show_table()
    tw = w.windows["table"]
    tw.cbTable.setCurrentText("Estructuras en línea")
    assert tw.tbl.rowCount() == len(w.project.results["structures"])
    tw.cbTable.setCurrentText("Uniones entre tramos")
    assert tw.tbl.rowCount() == 2
    w.show_design()
    dw = w.windows["design"]
    dw.scour.src.cbReach.setCurrentIndex(2)
    dw.scour.take()
    dw.scour.edPiers.setText("95, 110")
    dw.scour.compute()
    assert "contracción" in dw.scour.out.toPlainText()
    dw.channel.compute()
    dw.sed.src.cbReach.setCurrentIndex(2)
    dw.sed.compute()
    assert dw.sed.tbl.rowCount() == len(w.project.reaches[2].xs)
    shots = os.environ.get("QRAS_SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)
        from qgis.PyQt.QtWidgets import QApplication
        for k, size in (("xs", (1150, 640)), ("profile", (1150, 620)), ("junctions", (900, 520)),
                        ("structures", (1300, 680)), ("design", (1300, 780)), ("table", (1150, 420))):
            win = w.windows[k]
            win.resize(*size)
            win.show()
            QApplication.processEvents()
            if hasattr(win, "redraw"):
                win.redraw()
            QApplication.processEvents()
            win.grab().save(os.path.join(shots, k + ".png"))
    # ---- flujo de detritos (fluido no newtoniano en el flujo no permanente)
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("_tdeb", os.path.join(_PLUGIN, "tests",
                                                               "test_debris.py"))
    tdeb = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(tdeb)
    w.project.modified = False
    pf, rf = tdeb.fan(tdeb._rh(type="water"))
    w.set_project(pf)
    w.show_uflow()
    uw = w.windows["uflow"]
    uw.cbFluid.setCurrentIndex(uw.cbFluid.findData("bingham"))
    assert not uw.gbBing.isHidden() and uw.gbVoel.isHidden()
    uw.cbMat.setCurrentIndex(uw.cbMat.findData("aspen1"))
    uw.spCv.setValue(0.45)
    assert 1800 < uw.spTau.value() < 2000, uw.spTau.value()
    assert "Bingham" in uw.lblRheo.text()
    uw.cbFluid.setCurrentIndex(uw.cbFluid.findData("voellmy"))
    uw.spMu.setValue(0.08)
    uw.spXi.setValue(300)
    uw.chkBulk.setChecked(False)
    assert uw.apply(True)
    assert pf.unsteady["rheology"]["type"] == "voellmy"
    assert "Voellmy" in w.lbl["uflow"].text()
    w.show_urun()
    w.windows["urun"].run()
    assert pf.results and "debris" in pf.results, said[-3:]
    w.show_hydro()
    hw = w.windows["hydro"]
    assert hw.idxDeb >= 0
    hw.tabs.setCurrentIndex(hw.idxDeb)
    assert hw.tblDeb.rowCount() == len(rf.xs)
    assert "Voellmy" in hw.lblDeb.text()
    pf.modified = False
    w.close()
    print("GUI OK")


if __name__ == "__main__":
    main()
