# -*- coding: utf-8 -*-
"""Mapeo de resultados (equivalente a RAS Mapper): superficie de agua
interpolada entre secciones, profundidad = WSE − terreno, velocidad local,
polígono de inundación y capa de secciones con resultados."""
import math
import os

import numpy as np
from osgeo import gdal, ogr, osr
from qgis.core import (QgsProject, QgsRasterLayer, QgsVectorLayer, QgsFeature,
                       QgsGeometry, QgsPointXY, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsColorRampShader, QgsRasterShader,
                       QgsSingleBandPseudoColorRenderer)
from qgis.PyQt.QtGui import QColor

from ..engine.project import xs_station_xy
from .geometry_tools import add_layer, memory_layer, GROUP_RES, _style_line

gdal.UseExceptions()
NODATA = -9999.0


def _safe(name):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)


def _fill_triangles(grid_list, tri_xy, tri_vals, gt, shape, filled):
    """Rasteriza triángulos con interpolación baricéntrica.
    grid_list: lista de arreglos destino; tri_vals: lista (por grid) de
    arreglos (3,) de valores."""
    x0, dx, _, y0, _, dy = gt
    ny, nx = shape
    (ax, ay), (bx, by), (cx, cy) = tri_xy
    det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(det) < 1e-12:
        return
    minx, maxx = min(ax, bx, cx), max(ax, bx, cx)
    miny, maxy = min(ay, by, cy), max(ay, by, cy)
    c0 = max(int(math.floor((minx - x0) / dx)), 0)
    c1 = min(int(math.ceil((maxx - x0) / dx)), nx - 1)
    r0 = max(int(math.floor((maxy - y0) / dy)), 0)
    r1 = min(int(math.ceil((miny - y0) / dy)), ny - 1)
    if c1 < c0 or r1 < r0:
        return
    cols = np.arange(c0, c1 + 1)
    rows = np.arange(r0, r1 + 1)
    px = x0 + (cols + 0.5) * dx
    py = y0 + (rows + 0.5) * dy
    PX, PY = np.meshgrid(px, py)
    l1 = ((by - cy) * (PX - cx) + (cx - bx) * (PY - cy)) / det
    l2 = ((cy - ay) * (PX - cx) + (ax - cx) * (PY - cy)) / det
    l3 = 1.0 - l1 - l2
    eps = -1e-9
    inside = (l1 >= eps) & (l2 >= eps) & (l3 >= eps)
    sub_filled = filled[r0:r1 + 1, c0:c1 + 1]
    inside &= ~sub_filled
    if not inside.any():
        return
    for g, v in zip(grid_list, tri_vals):
        val = l1 * v[0] + l2 * v[1] + l3 * v[2]
        sub = g[r0:r1 + 1, c0:c1 + 1]
        sub[inside] = val[inside]
    sub_filled[inside] = True


def _write_tif(path, arr, gt, wkt):
    drv = gdal.GetDriverByName("GTiff")
    ny, nx = arr.shape
    ds = drv.Create(path, nx, ny, 1, gdal.GDT_Float32, options=["COMPRESS=DEFLATE", "TILED=YES"])
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    b = ds.GetRasterBand(1)
    b.SetNoDataValue(NODATA)
    out = np.where(np.isnan(arr), NODATA, arr).astype(np.float32)
    b.WriteArray(out)
    b.FlushCache()
    ds = None


def style_raster(layer, vmin, vmax, kind):
    if not layer.isValid():
        return
    if not (vmax > vmin):
        vmax = vmin + 0.1
    ramps = {
        "depth": [(0.0, QColor(200, 230, 255)), (0.5, QColor(60, 140, 230)),
                  (1.0, QColor(0, 20, 120))],
        "wse": [(0.0, QColor(0, 200, 255)), (1.0, QColor(0, 40, 180))],
        "vel": [(0.0, QColor(0, 0, 255)), (0.25, QColor(0, 200, 255)),
                (0.5, QColor(0, 230, 0)), (0.75, QColor(255, 230, 0)),
                (1.0, QColor(255, 0, 0))],
    }[kind]
    sh = QgsColorRampShader()
    try:
        sh.setColorRampType(QgsColorRampShader.Type.Interpolated)
    except AttributeError:
        sh.setColorRampType(QgsColorRampShader.Interpolated)
    sh.setColorRampItemList([QgsColorRampShader.ColorRampItem(
        vmin + f * (vmax - vmin), c, "%.2f" % (vmin + f * (vmax - vmin))) for f, c in ramps])
    rs = QgsRasterShader()
    rs.setRasterShaderFunction(sh)
    ren = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, rs)
    try:
        ren.setClassificationMin(vmin)
        ren.setClassificationMax(vmax)
    except Exception:
        pass
    layer.setRenderer(ren)
    layer.triggerRepaint()


def map_results(project, p_idx, dem_layer, out_dir, opts, progress=None, log=None):
    """Genera los mapas del perfil p_idx. opts: dict con claves booleanas
    wse, depth, vel, boundary, xs_layer. Devuelve lista de capas creadas."""
    def say(t):
        if log:
            log(t)
    res = project.results
    if not res:
        raise RuntimeError("No hay resultados: ejecute primero el cálculo.")
    pname = res["profiles"][p_idx]
    src = dem_layer.source().split("|")[0]
    ds = gdal.Open(src)
    if ds is None:
        raise RuntimeError("No se pudo abrir el MDE con GDAL: %s" % src)
    gt = ds.GetGeoTransform()
    if gt[2] != 0 or gt[4] != 0:
        raise RuntimeError("El MDE está rotado; no soportado.")
    band = ds.GetRasterBand(1)
    dem_nd = band.GetNoDataValue()
    wkt = ds.GetProjection()
    geom_crs = QgsCoordinateReferenceSystem(project.crs) if project.crs else dem_layer.crs()
    if not geom_crs.isValid():
        geom_crs = QgsCoordinateReferenceSystem()
        geom_crs.createFromWkt(project.crs or "")
    tr = None
    if geom_crs.isValid() and geom_crs != dem_layer.crs():
        tr = QgsCoordinateTransform(geom_crs, dem_layer.crs(), QgsProject.instance())
    kc = 1.0 if project.units == "SI" else 1.486

    # --- 1. puntos por sección (XY en SRC del MDE, WSE, velocidad, validez)
    strips = []  # por tramo: lista de (X, Y, WSE, V)
    allx, ally = [], []
    for r in project.reaches:
        recs = res["data"].get(r.key)
        if not recs or p_idx >= len(recs):
            continue
        recs = recs[p_idx]
        lines = []
        for xs, rec in zip(r.xs, recs):
            if not xs.coords or len(xs.coords) < 2:
                continue
            c = np.asarray(xs.coords, dtype=float)
            Lpoly = float(np.sum(np.hypot(np.diff(c[:, 0]), np.diff(c[:, 1]))))
            npts = int(min(max(Lpoly / max(abs(gt[1]), 1e-6) / 2, 40), 400))
            s = np.linspace(xs.sta[0], xs.sta[-1], npts)
            X, Y = xs_station_xy(xs, s)
            if tr is not None:
                pts = [tr.transform(QgsPointXY(float(a), float(b))) for a, b in zip(X, Y)]
                X = np.array([p.x() for p in pts])
                Y = np.array([p.y() for p in pts])
            ws = rec["ws"]
            zg, d, n, act, dry = xs.local_point_info(s, ws)
            V = np.where(act, kc / n * d ** (2.0 / 3.0) * math.sqrt(max(rec["eg_slope"], 0)), 0.0)
            W = np.full(npts, ws)
            W[dry] = np.nan  # protegido por dique
            lines.append((X, Y, W, V))
            allx.extend(X.tolist())
            ally.extend(Y.tolist())
        if len(lines) >= 2:
            strips.append((r, lines))
        elif lines:
            say("Tramo %s: menos de 2 secciones con coordenadas; se omite." % r.label)
    if not strips:
        raise RuntimeError("Ninguna sección tiene coordenadas GIS. Importe la geometría "
                           "desde capas GIS (RAS Mapper > Importar).")

    # --- 2. ventana del MDE
    x0, dx, _, y0, _, dy = gt
    nxd, nyd = ds.RasterXSize, ds.RasterYSize
    c0 = max(int(math.floor((min(allx) - x0) / dx)) - 1, 0)
    c1 = min(int(math.ceil((max(allx) - x0) / dx)) + 1, nxd - 1)
    r0 = max(int(math.floor((max(ally) - y0) / dy)) - 1, 0)
    r1 = min(int(math.ceil((min(ally) - y0) / dy)) + 1, nyd - 1)
    if c1 <= c0 or r1 <= r0:
        raise RuntimeError("Las secciones no se superponen con el MDE.")
    nx, ny = c1 - c0 + 1, r1 - r0 + 1
    if nx * ny > 12e7:
        raise RuntimeError("Área demasiado grande (%d x %d celdas)." % (nx, ny))
    dem = band.ReadAsArray(c0, r0, nx, ny).astype(np.float64)
    if dem_nd is not None:
        dem[dem == dem_nd] = np.nan
    wgt = (x0 + c0 * dx, dx, 0.0, y0 + r0 * dy, 0.0, dy)
    say("Ventana del MDE: %d x %d celdas (%.3f)." % (nx, ny, dx))

    wse = np.full((ny, nx), np.nan)
    vel = np.full((ny, nx), np.nan)
    filled = np.zeros((ny, nx), dtype=bool)
    ntri = sum((len(lines) - 1) * (len(lines[0][0]) - 1) * 2 for _, lines in strips)
    k = 0
    for r, lines in strips:
        for (Xa, Ya, Wa, Va), (Xb, Yb, Wb, Vb) in zip(lines[:-1], lines[1:]):
            # remuestrear al mismo número de puntos
            m = max(len(Xa), len(Xb))
            fa = np.linspace(0, 1, len(Xa))
            fb = np.linspace(0, 1, len(Xb))
            f = np.linspace(0, 1, m)
            Xa2, Ya2 = np.interp(f, fa, Xa), np.interp(f, fa, Ya)
            Xb2, Yb2 = np.interp(f, fb, Xb), np.interp(f, fb, Yb)
            Wa2 = np.interp(f, fa, np.nan_to_num(Wa, nan=-1e30))
            Wb2 = np.interp(f, fb, np.nan_to_num(Wb, nan=-1e30))
            Va2, Vb2 = np.interp(f, fa, Va), np.interp(f, fb, Vb)
            for i in range(m - 1):
                quads = [((Xa2[i], Ya2[i]), (Xb2[i], Yb2[i]), (Xb2[i + 1], Yb2[i + 1]),
                          (Wa2[i], Wb2[i], Wb2[i + 1]), (Va2[i], Vb2[i], Vb2[i + 1])),
                         ((Xa2[i], Ya2[i]), (Xb2[i + 1], Yb2[i + 1]), (Xa2[i + 1], Ya2[i + 1]),
                          (Wa2[i], Wb2[i + 1], Wa2[i + 1]), (Va2[i], Vb2[i + 1], Va2[i + 1]))]
                for a, b, c, wv, vv in quads:
                    k += 1
                    if min(wv) < -1e29:
                        continue
                    _fill_triangles([wse, vel], (a, b, c), [wv, vv], wgt, (ny, nx), filled)
            if progress:
                progress(80.0 * k / max(ntri, 1))

    depth = wse - dem
    wet = np.isfinite(depth) & (depth > 0.001)
    depth[~wet] = np.nan
    wse_m = np.where(wet, wse, np.nan)
    vel_m = np.where(wet, vel, np.nan)
    say("Celdas inundadas: %d  (área %.1f %s²)" % (int(wet.sum()), wet.sum() * abs(dx * dy),
                                                  "m" if project.units == "SI" else "ft"))
    if not wet.any():
        say("ADVERTENCIA: no hay celdas inundadas; revise que el MDE y las secciones "
            "coincidan (mismas cotas y SRC).")

    os.makedirs(out_dir, exist_ok=True)
    tag = _safe(pname)
    layers = []
    outs = []
    if opts.get("wse", True):
        outs.append(("WSE", wse_m, "wse", "WSE (%s)" % pname))
    if opts.get("depth", True):
        outs.append(("Profundidad", depth, "depth", "Profundidad (%s)" % pname))
    if opts.get("vel", True):
        outs.append(("Velocidad", vel_m, "vel", "Velocidad (%s)" % pname))
    for fname, arr, kind, lname in outs:
        path = os.path.join(out_dir, "%s_%s.tif" % (fname, tag))
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            path = os.path.join(out_dir, "%s_%s_%d.tif" % (fname, tag, os.getpid()))
        _write_tif(path, arr, wgt, wkt)
        lyr = QgsRasterLayer(path, lname)
        if lyr.isValid() and np.isfinite(arr).any():
            style_raster(lyr, float(np.nanmin(arr)), float(np.nanmax(arr)), kind)
        add_layer(lyr, GROUP_RES)
        layers.append(lyr)
        say("Raster creado: %s" % path)
    if progress:
        progress(90.0)

    if opts.get("boundary", True) and wet.any():
        path = os.path.join(out_dir, "Inundacion_%s.gpkg" % tag)
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            path = os.path.join(out_dir, "Inundacion_%s_%d.gpkg" % (tag, os.getpid()))
        mem = gdal.GetDriverByName("MEM").Create("", nx, ny, 1, gdal.GDT_Byte)
        mem.SetGeoTransform(wgt)
        mem.SetProjection(wkt)
        mb = mem.GetRasterBand(1)
        mb.WriteArray(wet.astype(np.uint8))
        drv = ogr.GetDriverByName("GPKG")
        vds = drv.CreateDataSource(path)
        srs = osr.SpatialReference()
        srs.ImportFromWkt(wkt)
        lyr = vds.CreateLayer("inundacion", srs, ogr.wkbPolygon)
        lyr.CreateField(ogr.FieldDefn("wet", ogr.OFTInteger))
        gdal.Polygonize(mb, mb, lyr, 0, [], callback=None)
        lyr = None
        vds = None
        mem = None
        vl = QgsVectorLayer(path + "|layername=inundacion", "Límite de inundación (%s)" % pname, "ogr")
        if vl.isValid():
            try:
                sym = vl.renderer().symbol()
                sym.setColor(QColor(0, 120, 255, 60))
                sym.symbolLayer(0).setStrokeColor(QColor(0, 40, 160))
                sym.symbolLayer(0).setStrokeWidth(0.4)
            except Exception:
                pass
            add_layer(vl, GROUP_RES)
            layers.append(vl)
            say("Polígono de inundación: %s" % path)

    if opts.get("xs_layer", True):
        layers.append(results_xs_layer(project, p_idx))
    if progress:
        progress(100.0)
    ds = None
    return layers


def results_xs_layer(project, p_idx):
    res = project.results
    pname = res["profiles"][p_idx]
    crs = project.crs or QgsProject.instance().crs().authid()
    fields = [("River", "string(60)"), ("Reach", "string(60)"), ("RS", "double"),
              ("Profile", "string(40)"), ("Q", "double"), ("WS", "double"),
              ("EG", "double"), ("CritWS", "double"), ("MinChEl", "double"),
              ("VelChnl", "double"), ("Area", "double"), ("TopW", "double"),
              ("Froude", "double"), ("Regime", "string(6)")]
    vl = memory_layer("LineString", "Secciones con resultados (%s)" % pname, crs, fields)
    feats = []
    for r in project.reaches:
        recs = res["data"].get(r.key)
        if not recs:
            continue
        for xs, rec in zip(r.xs, recs[p_idx]):
            if not xs.coords:
                continue
            f = QgsFeature(vl.fields())
            f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in xs.coords]))
            f.setAttributes([r.river, r.reach, xs.rs, pname, rec["q_total"], rec["ws"],
                             rec["eg"], rec["crit_ws"], rec["min_ch_el"], rec["vel_chnl"],
                             rec["flow_area"], rec["top_width"], rec["froude_chl"],
                             rec["regime"]])
            feats.append(f)
    vl.dataProvider().addFeatures(feats)
    vl.updateExtents()
    _style_line(vl, QColor(255, 120, 0), 0.6)
    try:
        from qgis.core import QgsPalLayerSettings, QgsVectorLayerSimpleLabeling
        s = QgsPalLayerSettings()
        s.fieldName = "concat(\"RS\", ' / WS=', round(\"WS\",2))"
        s.isExpression = True
        vl.setLabeling(QgsVectorLayerSimpleLabeling(s))
        vl.setLabelsEnabled(True)
    except Exception:
        pass
    add_layer(vl, GROUP_RES)
    return vl
