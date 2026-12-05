# -*- coding: utf-8 -*-
"""Herramientas GIS para construir la geometría (al estilo HEC-GeoRAS /
RAS Mapper): capas de eje del río, bancas, líneas de flujo y líneas de corte
de secciones; generación automática de secciones y extracción del terreno
desde un MDE."""
import math

import numpy as np
from qgis.core import (QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry,
                       QgsPointXY, QgsCoordinateTransform, QgsCoordinateReferenceSystem,
                       QgsSpatialIndex, QgsLayerTreeGroup)

from ..engine.xsection import CrossSection
from ..engine.project import Reach

GROUP_GEOM = "QMachine-Water – Geometría"
GROUP_RES = "QMachine-Water – Resultados"


# ------------------------------------------------------------------ util
def get_group(name):
    root = QgsProject.instance().layerTreeRoot()
    g = root.findGroup(name)
    if g is None:
        g = root.insertGroup(0, name)
    return g


def add_layer(layer, group_name):
    QgsProject.instance().addMapLayer(layer, False)
    get_group(group_name).insertLayer(0, layer)
    return layer


def memory_layer(kind, name, crs_authid, fields):
    uri = "%s?crs=%s" % (kind, crs_authid)
    for fname, ftype in fields:
        uri += "&field=%s:%s" % (fname, ftype)
    return QgsVectorLayer(uri, name, "memory")


def _style_line(layer, color, width=0.6, dash=False):
    try:
        sym = layer.renderer().symbol()
        sym.setColor(color)
        sym.setWidth(width)
        if dash:
            from qgis.PyQt.QtCore import Qt
            sym.symbolLayer(0).setPenStyle(Qt.PenStyle.DashLine)
        layer.triggerRepaint()
    except Exception:
        pass


def crs_of(layer):
    return layer.crs().authid() or layer.crs().toWkt()


def transform(src_crs, dst_crs):
    if src_crs == dst_crs:
        return None
    return QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance())


def tgeom(geom, tr):
    g = QgsGeometry(geom)
    if tr is not None:
        g.transform(tr)
    return g


def single_line(geom):
    """Devuelve la parte más larga como QgsGeometry de línea simple."""
    if geom is None or geom.isEmpty():
        return None
    if geom.isMultipart():
        parts = geom.asMultiPolyline()
        if not parts:
            return None
        part = max(parts, key=lambda pl: QgsGeometry.fromPolylineXY(pl).length())
        return QgsGeometry.fromPolylineXY(part)
    return QgsGeometry.fromPolylineXY(geom.asPolyline())


def _points_of(geom):
    if geom is None or geom.isEmpty():
        return []
    if geom.isMultipart():
        try:
            return list(geom.asMultiPoint())
        except Exception:
            pass
    try:
        return [geom.asPoint()]
    except Exception:
        # intersecciones colineales pueden dar líneas; usar sus vértices
        return [QgsPointXY(v) for v in geom.vertices()]


def intersections(a, b):
    return _points_of(a.intersection(b))


def locate(line, pt):
    return line.lineLocatePoint(QgsGeometry.fromPointXY(pt))


# --------------------------------------------------- capas de geometría
def create_geometry_layers(crs_authid):
    layers = {}
    layers["river"] = add_layer(memory_layer("LineString", "Eje del río (River)", crs_authid,
                                             [("River", "string(60)"), ("Reach", "string(60)")]),
                                GROUP_GEOM)
    layers["banks"] = add_layer(memory_layer("LineString", "Líneas de banca (Banks)", crs_authid,
                                             [("Side", "string(10)")]), GROUP_GEOM)
    layers["flowpaths"] = add_layer(memory_layer("LineString", "Líneas de flujo (Flowpaths)",
                                                 crs_authid, [("Type", "string(10)")]), GROUP_GEOM)
    layers["xs"] = add_layer(memory_layer("LineString", "Líneas de corte XS", crs_authid,
                                          [("RS", "double"), ("Name", "string(40)")]), GROUP_GEOM)
    from qgis.PyQt.QtGui import QColor
    _style_line(layers["river"], QColor(0, 80, 255), 0.9)
    _style_line(layers["banks"], QColor(220, 0, 0), 0.5)
    _style_line(layers["flowpaths"], QColor(0, 160, 0), 0.4, True)
    _style_line(layers["xs"], QColor(0, 150, 0), 0.5)
    return layers


def start_digitizing(iface, layer):
    if layer is None:
        return
    iface.setActiveLayer(layer)
    if not layer.isEditable():
        layer.startEditing()
    iface.actionAddFeature().trigger()


# ------------------------------------------------ generación de XS
def generate_xs_lines(centerline_layer, spacing, width, crs_authid=None, name=None):
    """Genera líneas de corte perpendiculares al eje, orientadas de
    izquierda a derecha mirando aguas abajo (el eje debe estar dibujado
    de aguas arriba hacia aguas abajo)."""
    crs_authid = crs_authid or crs_of(centerline_layer)
    out = memory_layer("LineString", name or "Líneas de corte XS (auto)", crs_authid,
                       [("RS", "double"), ("Name", "string(40)"),
                        ("River", "string(60)"), ("Reach", "string(60)")])
    feats = []
    flds = [f.name() for f in centerline_layer.fields()]
    for f in centerline_layer.getFeatures():
        line = single_line(f.geometry())
        if line is None:
            continue
        L = line.length()
        ds = list(np.arange(0.0, L, spacing))
        if L - ds[-1] > spacing * 0.25:
            ds.append(L)
        else:
            ds[-1] = L
        river = f["River"] if "River" in flds else ""
        reach = f["Reach"] if "Reach" in flds else ""
        for d in ds:
            d0 = max(d - 1.0, 0.0)
            d1 = min(d + 1.0, L)
            p0 = line.interpolate(d0).asPoint()
            p1 = line.interpolate(d1).asPoint()
            pc = line.interpolate(d).asPoint()
            fx, fy = p1.x() - p0.x(), p1.y() - p0.y()
            nrm = math.hypot(fx, fy) or 1.0
            fx, fy = fx / nrm, fy / nrm
            # izquierda mirando aguas abajo = rotación +90°
            lx, ly = -fy, fx
            h = width / 2.0
            a = QgsPointXY(pc.x() + lx * h, pc.y() + ly * h)
            b = QgsPointXY(pc.x() - lx * h, pc.y() - ly * h)
            ft = QgsFeature(out.fields())
            ft.setGeometry(QgsGeometry.fromPolylineXY([a, b]))
            ft.setAttributes([round(L - d, 3), "XS %.0f" % (L - d), river, reach])
            feats.append(ft)
    out.dataProvider().addFeatures(feats)
    out.updateExtents()
    from qgis.PyQt.QtGui import QColor
    _style_line(out, QColor(0, 150, 0), 0.5)
    add_layer(out, GROUP_GEOM)
    return out, len(feats)


# --------------------------------------------- simplificación de perfiles
def douglas_peucker(x, z, tol):
    n = len(x)
    if n <= 2:
        return list(range(n))
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        xi, zi, xj, zj = x[i], z[i], x[j], z[j]
        xs, zs = x[i + 1:j], z[i + 1:j]
        if xj == xi:
            d = np.abs(xs - xi)
        else:
            zl = zi + (zj - zi) * (xs - xi) / (xj - xi)
            d = np.abs(zs - zl)
        k = int(np.argmax(d))
        if d[k] > tol:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return list(np.nonzero(keep)[0])


def simplify_profile(sta, elev, max_pts=500, tol=0.01):
    x = np.asarray(sta)
    z = np.asarray(elev)
    idx = douglas_peucker(x, z, tol)
    while len(idx) > max_pts:
        tol *= 1.5
        idx = douglas_peucker(x, z, tol)
    return x[idx].tolist(), z[idx].tolist()


def auto_banks(sta, elev, cl_sta):
    """Heurística para estaciones de banca cuando no hay capa de bancas."""
    x = np.asarray(sta)
    z = np.asarray(elev)
    n = len(x)
    L = x[-1] - x[0]
    win = (x > cl_sta - 0.2 * L) & (x < cl_sta + 0.2 * L)
    it = int(np.argmin(np.where(win, z, np.inf))) if win.any() else int(np.argmin(z))
    zt = z[it]
    rise = max(0.15 * (z.max() - zt), 0.3)

    def walk(step):
        i = it
        while 0 < i + step < n:
            j = i + step
            dx = abs(x[j] - x[i]) or 1e-6
            slope = (z[j] - z[i]) / dx
            if z[i] - zt >= rise and slope < 0.03:
                return i
            i = j
        return i
    return float(x[walk(-1)]), float(x[walk(1)])


# ----------------------------------------------------- importación
def import_geometry(dem_layer, cl_layer, river_field, reach_field, xs_layer,
                    banks_layer=None, fp_layer=None, fp_field=None,
                    lc_layer=None, n_field=None, n_defaults=(0.06, 0.035, 0.06),
                    step=0.0, max_pts=500, progress=None):
    """Construye los tramos y secciones a partir de las capas GIS.
    Devuelve (reaches, crs_authid, warnings)."""
    warnings = []
    work_crs = cl_layer.crs()
    dem_crs = dem_layer.crs()
    tr_dem = transform(work_crs, dem_crs)
    tr_xs = transform(xs_layer.crs(), work_crs)
    prov = dem_layer.dataProvider()
    if step <= 0:
        step = max(abs(dem_layer.rasterUnitsPerPixelX()), 0.1)
        if dem_crs.isGeographic() and not work_crs.isGeographic():
            step = 1.0
    nodata = prov.sourceNoDataValue(1) if prov.sourceHasNoDataValue(1) else None

    xs_geoms = []
    for f in xs_layer.getFeatures():
        g = single_line(tgeom(f.geometry(), tr_xs))
        if g is not None and g.length() > 0:
            xs_geoms.append(g)
    banks = []
    if banks_layer is not None:
        trb = transform(banks_layer.crs(), work_crs)
        for f in banks_layer.getFeatures():
            g = tgeom(f.geometry(), trb)
            if not g.isEmpty():
                banks.append(g)
    fps = {"l": [], "c": [], "r": []}
    if fp_layer is not None:
        trf = transform(fp_layer.crs(), work_crs)
        for f in fp_layer.getFeatures():
            t = str(f[fp_field] if fp_field else "").strip().lower()
            side = "l" if t[:1] in ("l", "i") else ("r" if t[:1] in ("r", "d") else "c")
            g = single_line(tgeom(f.geometry(), trf))
            if g is not None:
                fps[side].append(g)
    lc = None
    if lc_layer is not None and n_field:
        trl = transform(lc_layer.crs(), work_crs)
        lc_feats = {}
        idx = QgsSpatialIndex()
        for f in lc_layer.getFeatures():
            g = tgeom(f.geometry(), trl)
            try:
                nval = float(f[n_field])
            except (TypeError, ValueError):
                continue
            nf = QgsFeature(f)
            nf.setGeometry(g)
            lc_feats[f.id()] = (g, nval)
            idx.addFeature(nf)
        lc = (idx, lc_feats)

    reaches = []
    cl_feats = list(cl_layer.getFeatures())
    total = max(len(cl_feats) * max(len(xs_geoms), 1), 1)
    done = 0
    for cf in cl_feats:
        line = single_line(cf.geometry())
        if line is None:
            continue
        river = str(cf[river_field]) if river_field else "Río"
        reach_name = str(cf[reach_field]) if reach_field else "Tramo %d" % (len(reaches) + 1)
        if river in ("", "NULL", "None"):
            river = "Río"
        if reach_name in ("", "NULL", "None"):
            reach_name = "Tramo %d" % (len(reaches) + 1)
        Lcl = line.length()
        items = []
        for xg in xs_geoms:
            done += 1
            if progress and done % 5 == 0:
                progress(100.0 * done / total)
            pts = intersections(line, xg)
            if not pts:
                continue
            ip = pts[0]
            dloc = locate(line, ip)
            rs = Lcl - dloc
            # orientación: izquierda -> derecha mirando aguas abajo
            p0 = line.interpolate(max(dloc - 1, 0)).asPoint()
            p1 = line.interpolate(min(dloc + 1, Lcl)).asPoint()
            fx, fy = p1.x() - p0.x(), p1.y() - p0.y()
            vx = xg.asPolyline()[-1].x() - xg.asPolyline()[0].x()
            vy = xg.asPolyline()[-1].y() - xg.asPolyline()[0].y()
            if fx * vy - fy * vx > 0:
                xg = QgsGeometry.fromPolylineXY(list(reversed(xg.asPolyline())))
            items.append((rs, xg, ip))
        items.sort(key=lambda t: -t[0])
        if len(items) < 2:
            warnings.append("El tramo %s/%s intersecta menos de 2 líneas de corte." %
                            (river, reach_name))
        xss = []
        for k, (rs, xg, ip) in enumerate(items):
            Lx = xg.length()
            ds = list(np.arange(0.0, Lx, step)) + [Lx]
            sta, el = [], []
            nnull = 0
            ns = []
            for d in ds:
                pt = xg.interpolate(d).asPoint()
                q = QgsPointXY(pt)
                if tr_dem is not None:
                    q = tr_dem.transform(q)
                val, ok = prov.sample(q, 1)
                if not ok or val is None or (nodata is not None and val == nodata) or \
                        (isinstance(val, float) and math.isnan(val)):
                    nnull += 1
                    continue
                sta.append(float(d))
                el.append(float(val))
                if lc is not None:
                    nn = None
                    pg = QgsGeometry.fromPointXY(pt)
                    for fid in lc[0].intersects(pg.boundingBox()):
                        g, nv = lc[1][fid]
                        if g.contains(pg):
                            nn = nv
                            break
                    ns.append(nn)
            if len(sta) < 3:
                warnings.append("RS %.2f: sin datos suficientes del MDE; se omite." % rs)
                continue
            if nnull:
                warnings.append("RS %.2f: %d puntos sin dato en el MDE." % (rs, nnull))
            cl_sta = locate(xg, ip)
            # bancas
            bl = br = None
            if banks:
                cand = []
                for bg in banks:
                    for bp in intersections(xg, bg):
                        cand.append(locate(xg, bp))
                left = [c for c in cand if c < cl_sta]
                right = [c for c in cand if c > cl_sta]
                if left:
                    bl = max(left)
                if right:
                    br = min(right)
            if bl is None or br is None:
                al, ar = auto_banks(sta, el, cl_sta)
                if bl is None:
                    bl = al
                if br is None:
                    br = ar
                if not banks:
                    pass
                else:
                    warnings.append("RS %.2f: no se encontraron ambas bancas; se "
                                    "estimaron automáticamente." % rs)
            # n horizontal desde cobertura
            n_h = None
            if lc is not None and ns:
                n_h = []
                for s_, n_ in zip(sta, ns):
                    if n_ is None:
                        continue
                    if not n_h or abs(n_h[-1][1] - n_) > 1e-9:
                        n_h.append([s_, n_])
                if n_h:
                    n_h[0][0] = sta[0]
                    if len(n_h) > 20:
                        warnings.append("RS %.2f: más de 20 cambios de n; se "
                                        "simplificó." % rs)
                        n_h = n_h[::int(math.ceil(len(n_h) / 20.0))]
                else:
                    n_h = None
            # simplificar (conservar bancas)
            s2, z2 = simplify_profile(sta, el, max_pts)
            coords = [[p.x(), p.y()] for p in xg.asPolyline()]
            xs = CrossSection(round(rs, 3), s2, z2, bank_l=bl, bank_r=br,
                              n_l=n_defaults[0], n_c=n_defaults[1], n_r=n_defaults[2],
                              n_horiz=n_h, coords=coords,
                              desc="Importada de GIS")
            xs._xg = xg
            xss.append(xs)
        # longitudes de tramo
        for i in range(len(xss) - 1):
            U, D = xss[i], xss[i + 1]
            lc_ = U.rs - D.rs
            lens = {"l": lc_, "c": lc_, "r": lc_}
            for side in ("l", "c", "r"):
                for fg in fps[side]:
                    pu = intersections(fg, U._xg)
                    pd = intersections(fg, D._xg)
                    if pu and pd:
                        lens[side] = abs(locate(fg, pu[0]) - locate(fg, pd[0]))
                        break
            U.len_l, U.len_c, U.len_r = lens["l"], lens["c"], lens["r"]
        for xs in xss:
            if hasattr(xs, "_xg"):
                del xs._xg
            xs.prepare()
        r = Reach(river, reach_name, xss,
                  [[p.x(), p.y()] for p in line.asPolyline()])
        r.sort()
        reaches.append(r)
    if progress:
        progress(100.0)
    return reaches, crs_of(cl_layer), warnings


# -------------------------------------------- capa de geometría del proyecto
def project_geometry_layers(project):
    """Crea capas de memoria con el eje y las secciones del proyecto."""
    crs = project.crs or QgsProject.instance().crs().authid()
    cl = memory_layer("LineString", "QMachine-Water Eje", crs,
                      [("River", "string(60)"), ("Reach", "string(60)")])
    xl = memory_layer("LineString", "QMachine-Water Secciones", crs,
                      [("River", "string(60)"), ("Reach", "string(60)"), ("RS", "double"),
                       ("Desc", "string(80)"), ("Bank_L", "double"), ("Bank_R", "double")])
    cf, xf = [], []
    for r in project.reaches:
        if r.centerline:
            f = QgsFeature(cl.fields())
            f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in r.centerline]))
            f.setAttributes([r.river, r.reach])
            cf.append(f)
        for xs in r.xs:
            if not xs.coords:
                continue
            f = QgsFeature(xl.fields())
            f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in xs.coords]))
            f.setAttributes([r.river, r.reach, xs.rs, xs.desc or "", xs.bank_l, xs.bank_r])
            xf.append(f)
    cl.dataProvider().addFeatures(cf)
    xl.dataProvider().addFeatures(xf)
    from qgis.PyQt.QtGui import QColor
    _style_line(cl, QColor(0, 80, 255), 0.9)
    _style_line(xl, QColor(0, 150, 0), 0.5)
    if cf:
        add_layer(cl, GROUP_GEOM)
    if xf:
        add_layer(xl, GROUP_GEOM)
    return cl if cf else None, xl if xf else None
