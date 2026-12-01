# -*- coding: utf-8 -*-
"""Ventanas de resultados: secciones, perfil, curva de descarga, vista XYZ y
tablas (equivalentes a las de HEC-RAS)."""
import csv

import numpy as np
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QPushButton,
    QListWidget, QListWidgetItem, QCheckBox, QSplitter, QWidget, QTableWidget,
    QHeaderView, QFileDialog, QPlainTextEdit, QGroupBox, QGridLayout, QSpinBox)

from .common import (PlotWidget, item, fnum, warn, copy_table_to_clipboard,
                     C_GROUND, C_GROUND_FILL, C_GROUND_DARK, C_BANK, C_WS, C_WATER,
                     C_WATER_DEEP, C_EG, C_CRIT, C_INEFF, C_LEVEE, C_STRUCT, C_TEXT,
                     PROFILE_COLORS, VEL_CMAP, draw_n_labels, style_axes, style_legend,
                     gradient_fill, get_cmap)

try:
    from matplotlib.patches import Rectangle
except Exception:  # pragma: no cover
    Rectangle = None


class _ResultWindow(QDialog):
    """Base: selector de tramo + lista de perfiles."""

    def __init__(self, main, title, parent=None, with_rs=False, multi_profile=True):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle(title)
        self.resize(1000, 640)
        v = QVBoxLayout(self)
        self.bar = QHBoxLayout()
        self.bar.addWidget(QLabel("Tramo:"))
        self.cbReach = QComboBox()
        self.bar.addWidget(self.cbReach, 1)
        self.cbRS = None
        if with_rs:
            self.bar.addWidget(QLabel("RS:"))
            b = QPushButton("◀")
            b.setMaximumWidth(30)
            b.setToolTip("Sección aguas arriba")
            b.clicked.connect(lambda: self.step_rs(-1))
            self.bar.addWidget(b)
            self.cbRS = QComboBox()
            self.cbRS.setMinimumWidth(110)
            self.bar.addWidget(self.cbRS)
            b = QPushButton("▶")
            b.setMaximumWidth(30)
            b.setToolTip("Sección aguas abajo")
            b.clicked.connect(lambda: self.step_rs(1))
            self.bar.addWidget(b)
        v.addLayout(self.bar)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        v.addWidget(self.split, 1)
        side = QWidget()
        self.side = QVBoxLayout(side)
        self.side.setContentsMargins(0, 0, 0, 0)
        self.side.addWidget(QLabel("Perfiles:"))
        self.lstProf = QListWidget()
        self.side.addWidget(self.lstProf, 1)
        self.multi_profile = multi_profile
        self.split.addWidget(side)
        self.plot = PlotWidget(projection=getattr(self, "PROJECTION", None))
        self.split.addWidget(self.plot)
        self.split.setSizes([170, 830])
        self.cbReach.currentIndexChanged.connect(self._reach_changed)
        if self.cbRS is not None:
            self.cbRS.currentIndexChanged.connect(self.redraw)
        self.lstProf.itemChanged.connect(self.redraw)
        self.lstProf.currentRowChanged.connect(self.redraw)

    @property
    def project(self):
        return self.main.project

    def refresh(self):
        p = self.project
        keep = self.cbReach.currentData()
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in p.reaches:
            self.cbReach.addItem(r.label, r.key)
        i = self.cbReach.findData(keep)
        self.cbReach.setCurrentIndex(max(i, 0))
        self.cbReach.blockSignals(False)
        self.lstProf.blockSignals(True)
        checked = {self.lstProf.item(i).text() for i in range(self.lstProf.count())
                   if self.lstProf.item(i).checkState() == Qt.CheckState.Checked}
        self.lstProf.clear()
        profs = (p.results or {}).get("profiles", [])
        unsteady = (p.results or {}).get("kind") == "unsteady"
        for j, name in enumerate(profs):
            it = QListWidgetItem(name)
            if self.multi_profile:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                # en flujo no permanente se parte solo con la envolvente máxima
                st = name in checked if checked else (j == 0 if unsteady else True)
                it.setCheckState(Qt.CheckState.Checked if st else Qt.CheckState.Unchecked)
            self.lstProf.addItem(it)
        if not self.multi_profile and profs:
            self.lstProf.setCurrentRow(len(profs) - 1)
        self.lstProf.blockSignals(False)
        self._reach_changed()

    def _reach_changed(self, *_):
        if self.cbRS is not None:
            keep = self.cbRS.currentData()
            self.cbRS.blockSignals(True)
            self.cbRS.clear()
            r = self.reach()
            if r:
                for xs in r.xs:
                    self.cbRS.addItem(xs.rs_label(), xs.rs)
            i = self.cbRS.findData(keep)
            self.cbRS.setCurrentIndex(max(i, 0))
            self.cbRS.blockSignals(False)
        self.redraw()

    def step_rs(self, d):
        i = self.cbRS.currentIndex() + d
        if 0 <= i < self.cbRS.count():
            self.cbRS.setCurrentIndex(i)

    def reach(self):
        return self.project.reach_by_key(self.cbReach.currentData())

    def selected_profiles(self):
        if not self.multi_profile:
            r = self.lstProf.currentRow()
            return [r] if r >= 0 else []
        return [i for i in range(self.lstProf.count())
                if self.lstProf.item(i).checkState() == Qt.CheckState.Checked]

    def reach_results(self, p):
        r = self.reach()
        res = self.project.results
        if not r or not res or r.key not in res["data"]:
            return None
        lst = res["data"][r.key]
        return lst[p] if p < len(lst) else None

    def ulen(self):
        return self.main.ulen()

    def redraw(self, *_):
        pass


# ----------------------------------------------------------------------
class XSPlotWindow(_ResultWindow):
    def __init__(self, main, parent=None):
        super().__init__(main, "Gráfico de Sección Transversal", parent, with_rs=True)
        self.chkEG = QCheckBox("Línea de energía")
        self.chkEG.setChecked(True)
        self.chkCrit = QCheckBox("Nivel crítico")
        self.chkCrit.setChecked(True)
        self.chkN = QCheckBox("Valores de n")
        self.chkN.setChecked(True)
        for c in (self.chkEG, self.chkCrit, self.chkN):
            self.side.addWidget(c)
            c.toggled.connect(self.redraw)
        gb = QGroupBox("Distribución de velocidad")
        gb.setCheckable(True)
        gb.setChecked(False)
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Franjas LOB / Canal / ROB:"), 0, 0, 1, 3)
        self.spSlices = []
        for i, v in enumerate((5, 10, 5)):
            s = QSpinBox()
            s.setRange(1, 45)
            s.setValue(v)
            s.valueChanged.connect(self.redraw)
            gl.addWidget(s, 1, i)
            self.spSlices.append(s)
        self.chkVelVal = QCheckBox("Mostrar valores")
        self.chkVelVal.setChecked(True)
        self.chkVelVal.toggled.connect(self.redraw)
        gl.addWidget(self.chkVelVal, 2, 0, 1, 3)
        gb.toggled.connect(self.redraw)
        self.gbVel = gb
        self.side.addWidget(gb)
        self.lblInfo = QLabel()
        self.lblInfo.setWordWrap(True)
        self.lblInfo.setTextFormat(Qt.TextFormat.RichText)
        self.side.addWidget(self.lblInfo)
        self.cbRS.currentIndexChanged.connect(self._highlight)
        self.split.setSizes([230, 870])
        self.refresh()

    def _highlight(self, *_):
        r = self.reach()
        rs = self.cbRS.currentData()
        if r and rs is not None:
            self.main.highlight_xs(r, r.find(rs))

    def _draw_velocity(self, ax, xs, ws, q, vmax_hint=None):
        kc = 1.0 if self.project.units == "SI" else 1.486
        vd = xs.velocity_distribution(ws, q, kc, tuple(s.value() for s in self.spSlices))
        if not vd:
            return None
        cmap = get_cmap(VEL_CMAP)
        vmax = vmax_hint or max(r["v"] for r in vd) or 1.0
        from matplotlib.colors import Normalize
        norm = Normalize(0.0, vmax)
        for r in vd:
            ss = np.linspace(r["a"], r["b"], 12)
            zg = np.interp(ss, xs._x, xs._z)
            col = cmap(norm(r["v"])) if r["active"] else "#cfd8dc"
            ax.fill_between(ss, zg, ws, where=zg < ws, color=col, alpha=0.92 if r["active"] else 0.6,
                            lw=0, zorder=2, interpolate=True)
            ax.plot([r["a"], r["a"]], [np.interp(r["a"], xs._x, xs._z), ws], color="white",
                    lw=0.5, alpha=0.8, zorder=3)
        if self.chkVelVal.isChecked():
            x0, x1 = ax.get_xlim()
            wpx = max(ax.get_window_extent().width, 200)
            min_w = (x1 - x0) * 11.0 / wpx
            for r in vd:
                if not r["active"] or (r["b"] - r["a"]) < min_w:
                    continue
                zm = np.interp(0.5 * (r["a"] + r["b"]), xs._x, xs._z)
                ym = zm + 0.5 * (ws - zm)
                rgb = cmap(norm(r["v"]))
                lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
                ax.text(0.5 * (r["a"] + r["b"]), ym, "%.2f" % r["v"], rotation=90,
                        ha="center", va="center", fontsize=6.5, zorder=7,
                        color="white" if lum < 0.5 else "#1b1b1b")
        from matplotlib.cm import ScalarMappable
        sm = ScalarMappable(norm=norm, cmap=cmap)
        sm.set_array([])
        cb = ax.figure.colorbar(sm, ax=ax, pad=0.015, fraction=0.035, aspect=30)
        cb.set_label("Velocidad (%s/s)" % self.ulen(), fontsize=8, color=C_TEXT)
        cb.ax.tick_params(labelsize=7, colors="#52606d")
        cb.outline.set_visible(False)
        return vd

    def redraw(self, *_):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        r = self.reach()
        rs = self.cbRS.currentData() if self.cbRS is not None else None
        xs = r.find(rs) if (r and rs is not None) else None
        if not xs:
            self.plot.draw()
            return
        u = self.ulen()
        zlow = min(xs.elev)
        zbase = zlow - 0.08 * (max(xs.elev) - zlow + 1)
        gradient_fill(ax, xs._x, zbase, xs._z, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
        ax.plot(xs._x, xs._z, "-", color=C_GROUND, lw=1.6, label="Terreno", zorder=5,
                solid_joinstyle="round")
        ax.set_xlim(xs.sta[0] - 0.01 * (xs.sta[-1] - xs.sta[0]),
                    xs.sta[-1] + 0.01 * (xs.sta[-1] - xs.sta[0]))
        ax.plot([xs.bank_l, xs.bank_r], [xs.lob_elev, xs.rob_elev], "o", color=C_BANK,
                ms=6.5, mec="white", mew=1.2, label="Bancas", zorder=8)
        if xs.levee:
            for s, e in ((xs.levee["l_sta"], xs.levee["l_elev"]),
                         (xs.levee["r_sta"], xs.levee["r_elev"])):
                if s is not None and e is not None:
                    ax.plot([s], [e], "^", color=C_LEVEE, ms=9, mec="white", zorder=8)
        if xs.ineff:
            d = xs.ineff
            if d["l_sta"] is not None and d["l_elev"] is not None:
                ax.fill_between([xs.sta[0], d["l_sta"]], zlow, d["l_elev"], facecolor="none",
                                edgecolor=C_INEFF, hatch="///", lw=0, alpha=0.5, zorder=3)
                ax.plot([xs.sta[0], d["l_sta"], d["l_sta"]], [d["l_elev"]] * 2 + [zlow],
                        "--", color=C_INEFF, lw=1, zorder=4)
            if d["r_sta"] is not None and d["r_elev"] is not None:
                ax.fill_between([d["r_sta"], xs.sta[-1]], zlow, d["r_elev"], facecolor="none",
                                edgecolor=C_INEFF, hatch="///", lw=0, alpha=0.5, zorder=3)
                ax.plot([d["r_sta"], d["r_sta"], xs.sta[-1]], [zlow] + [d["r_elev"]] * 2,
                        "--", color=C_INEFF, lw=1, zorder=4)
        txt = []
        sel = self.selected_profiles()
        use_vel = self.gbVel.isChecked()
        for k, p in enumerate(sel):
            rec = self.project.result(r.key, p, xs.rs)
            if not rec:
                continue
            last = k == len(sel) - 1
            col = PROFILE_COLORS[p % len(PROFILE_COLORS)]
            pname = self.project.results["profiles"][p]
            ws = rec["ws"]
            s = np.array(xs._x)
            z = np.array(xs._z)
            _, _, _, _, dry = xs.local_point_info(s, ws)
            if last and use_vel:
                self._draw_velocity(ax, xs, ws, rec["q_total"])
            elif last:
                top = np.where((z < ws) & ~dry, ws, np.nan)
                ss = np.linspace(s[0], s[-1], 600)
                zz = np.interp(ss, s, z)
                _, _, _, _, dr = xs.local_point_info(ss, ws)
                wtop = np.where((zz < ws) & ~dr, ws, zz)
                gradient_fill(ax, ss, zz, wtop, C_WATER, C_WATER_DEEP, alpha=0.85, zorder=2)
                del top
            else:
                ax.fill_between(s, z, ws, where=(z < ws) & ~dry, color=col, alpha=0.10,
                                zorder=2, interpolate=True, lw=0)
            wl = rec["wet_l"] if rec["wet_l"] is not None else xs.sta[0]
            wr = rec["wet_r"] if rec["wet_r"] is not None else xs.sta[-1]
            ax.plot([wl, wr], [ws, ws], "-", color=col, lw=2.0, label="WS  %s" % pname,
                    zorder=6, solid_capstyle="round")
            if self.chkEG.isChecked():
                ax.plot([wl, wr], [rec["eg"]] * 2, "--", color=C_EG, lw=1.1,
                        label="EG  %s" % pname if last else None, zorder=6)
            if self.chkCrit.isChecked():
                ax.plot([wl, wr], [rec["crit_ws"]] * 2, ":", color=C_CRIT, lw=1.3,
                        label="Crit  %s" % pname if last else None, zorder=6)
            reg = "<span style='color:#c62828'>Supercrítico</span>" if rec["froude_chl"] > 1 \
                else "Subcrítico"
            rows = [("W.S.", fnum(ws, 3), u), ("E.G.", fnum(rec["eg"], 3), u),
                    ("Crítico", fnum(rec["crit_ws"], 3), u),
                    ("Q", fnum(rec["q_total"], 2), "m³/s" if self.project.units == "SI" else "cfs"),
                    ("V canal", fnum(rec["vel_chnl"], 3), u + "/s"),
                    ("V LOB / ROB", "%s / %s" % (fnum(rec["vel_left"], 2), fnum(rec["vel_right"], 2)),
                     u + "/s"),
                    ("Área", fnum(rec["flow_area"], 2), u + "²"),
                    ("Ancho sup.", fnum(rec["top_width"], 2), u),
                    ("Froude", fnum(rec["froude_chl"], 3), "")]
            html = "".join("<tr><td style='color:#607080'>%s</td><td align='right'><b>%s</b>"
                           "</td><td style='color:#90a0b0'>%s</td></tr>" % rw for rw in rows)
            txt.append("<div style='margin-top:4px'><span style='color:%s;font-size:11pt'>"
                       "&#9632;</span> <b>%s</b> &nbsp;<small>%s</small>"
                       "<table cellspacing='2'>%s</table>%s</div>" % (
                           col, pname, reg, html,
                           "<span style='color:#c62828'>Crítico asumido</span>"
                           if rec["crit_assumed"] else ""))
        pad = 6
        if self.chkN.isChecked():
            pad = draw_n_labels(ax, xs, color="#6a1b9a")
        self.lblInfo.setText("".join(txt))
        ax.set_xlabel("Estación (%s)" % u)
        ax.set_ylabel("Elevación (%s)" % u)
        style_axes(ax, "%s   ·   RS %s" % (r.label, xs.rs_label()), xs.desc or None)
        try:
            ax._set_title_offset_trans(float(pad))
        except Exception:
            pass
        style_legend(ax, "upper right")
        self.plot.draw()


# ----------------------------------------------------------------------
PROFILE_VARS = [
    ("elev", "Elevaciones (WS, EG, Crit, fondo)"),
    ("vel3", "Velocidades: LOB / Canal / ROB"),
    ("vel_chnl", "Velocidad en canal"), ("vel_total", "Velocidad media total"),
    ("froude_chl", "Froude canal"), ("flow_area", "Área de flujo"),
    ("top_width", "Ancho superficial"), ("q_chnl", "Caudal en canal"),
    ("eg_slope", "Pendiente de energía"), ("max_depth", "Profundidad máxima"),
    ("hydr_depth", "Profundidad hidráulica"), ("alpha", "Coeficiente alfa"),
]
VAR_UNITS = {"vel3": "/s", "vel_chnl": "/s", "vel_total": "/s", "flow_area": "²",
             "top_width": "", "max_depth": "", "hydr_depth": ""}


class ProfilePlotWindow(_ResultWindow):
    def __init__(self, main, parent=None):
        super().__init__(main, "Gráfico de Perfil Longitudinal", parent)
        self.bar.addWidget(QLabel("Variable:"))
        self.cbVar = QComboBox()
        for k, t in PROFILE_VARS:
            self.cbVar.addItem(t, k)
        self.bar.addWidget(self.cbVar)
        self.cbVar.currentIndexChanged.connect(self.redraw)
        self.chkEG = QCheckBox("Línea de energía")
        self.chkEG.setChecked(True)
        self.chkCrit = QCheckBox("Nivel crítico")
        self.chkBanks = QCheckBox("Bancas (LOB/ROB)")
        self.chkBanks.setChecked(True)
        self.chkLabels = QCheckBox("Etiquetas RS")
        self.chkStruct = QCheckBox("Estructuras y uniones")
        self.chkStruct.setChecked(True)
        self.chkPath = QCheckBox("Seguir aguas abajo por las uniones")
        self.chkPath.setToolTip("Dibuja el tramo elegido y los tramos que le siguen aguas "
                                "abajo a través de las uniones, como en HEC-RAS.")
        for c in (self.chkEG, self.chkCrit, self.chkBanks, self.chkLabels, self.chkStruct,
                  self.chkPath):
            self.side.addWidget(c)
            c.toggled.connect(self.redraw)
        self.refresh()

    def _chain(self):
        r = self.reach()
        if not r:
            return []
        chain, gaps = [r], []
        seen = {r.key}
        while self.chkPath.isChecked():
            j = self.project.junction_down_of(chain[-1].key)
            if not j or not j.get("dn"):
                break
            nxt = self.project.reach_by_key(j["dn"][0])
            if nxt is None or nxt.key in seen:
                break
            gaps.append((j, self.project.junction_length(j, chain[-1].key, nxt.key)))
            chain.append(nxt)
            seen.add(nxt.key)
        return list(zip(chain, [None] + gaps))

    def _segments(self):
        """[(tramo, distancias, unión_previa)], distancia medida desde aguas abajo
        del último tramo de la ruta."""
        chain = self._chain()
        segs = []
        offset = 0.0
        for idx in range(len(chain) - 1, -1, -1):
            r, _ = chain[idx]
            xs_list = r.xs
            dist = [0.0] * len(xs_list)
            for i in range(len(xs_list) - 2, -1, -1):
                dist[i] = dist[i + 1] + xs_list[i].len_c
            dist = [d + offset for d in dist]
            nxt_gap = chain[idx + 1][1] if idx + 1 < len(chain) else None
            segs.insert(0, (r, dist, nxt_gap))
            if idx > 0:
                gap = chain[idx][1][1] if chain[idx][1] else 0.0
                offset = dist[0] + gap
        return segs

    def redraw(self, *_):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        segs = self._segments()
        if not segs:
            self.plot.draw()
            return
        var = self.cbVar.currentData()
        u = self.ulen()
        allx = [d for _, dist, _ in segs for d in dist]
        bed_all = [x.ch_min for r, _, _ in segs for x in r.xs]
        zfloor = min(bed_all) - 0.06 * (max(bed_all) - min(bed_all) + 1)
        sel = self.selected_profiles()
        for si, (r, dist, gap) in enumerate(segs):
            xs_list = r.xs
            bed = [x.ch_min for x in xs_list]
            if var == "elev":
                gradient_fill(ax, dist, zfloor, bed, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
                ax.plot(dist, bed, "-", color=C_GROUND, lw=1.6,
                        label="Fondo del canal" if si == 0 else None, zorder=5)
                if self.chkBanks.isChecked():
                    ax.plot(dist, [x.lob_elev for x in xs_list], "-", color="#ad1457", lw=0.9,
                            alpha=0.8, label="Banca izq." if si == 0 else None, zorder=4)
                    ax.plot(dist, [x.rob_elev for x in xs_list], "-", color="#8d6e63", lw=0.9,
                            alpha=0.8, label="Banca der." if si == 0 else None, zorder=4)
            for k, p in enumerate(sel):
                res = (self.project.results or {}).get("data", {}).get(r.key)
                res = res[p] if res and p < len(res) else None
                if not res:
                    continue
                col = PROFILE_COLORS[p % len(PROFILE_COLORS)]
                pname = self.project.results["profiles"][p]
                lab = (lambda t: t if si == 0 else None)
                d = dist[:len(res)]
                if var == "elev":
                    ws = [rr["ws"] for rr in res]
                    if k == len(sel) - 1:
                        gradient_fill(ax, d, bed[:len(res)], ws, C_WATER, C_WATER_DEEP,
                                      alpha=0.75, zorder=2)
                    else:
                        ax.fill_between(d, bed[:len(res)], ws, color=col, alpha=0.08, lw=0,
                                        zorder=2)
                    ax.plot(d, ws, "-", color=col, lw=2.0, label=lab("WS  %s" % pname),
                            zorder=6, solid_capstyle="round")
                    if self.chkEG.isChecked():
                        ax.plot(d, [rr["eg"] for rr in res], "--", color=col, lw=1.0,
                                alpha=0.75, label=lab("EG  %s" % pname), zorder=6)
                    if self.chkCrit.isChecked():
                        ax.plot(d, [rr["crit_ws"] for rr in res], ":", color=C_CRIT, lw=1.2,
                                label=lab("Crit  %s" % pname), zorder=6)
                elif var == "vel3":
                    vc = [rr["vel_chnl"] for rr in res]
                    ax.fill_between(d, 0, vc, color=col, alpha=0.07, lw=0)
                    ax.plot(d, vc, "-o", color=col, lw=2.0, ms=3.5, mec="white", mew=0.6,
                            label=lab("Canal  %s" % pname), zorder=6)
                    ax.plot(d, [rr["vel_left"] for rr in res], "--", color=col, lw=1.1,
                            alpha=0.8, label=lab("LOB  %s" % pname), zorder=5)
                    ax.plot(d, [rr["vel_right"] for rr in res], ":", color=col, lw=1.4,
                            alpha=0.9, label=lab("ROB  %s" % pname), zorder=5)
                    imax = int(np.argmax(vc))
                    if si == 0 or len(segs) == 1:
                        ax.annotate("máx %.2f" % vc[imax], (d[imax], vc[imax]),
                                    xytext=(0, 8), textcoords="offset points", ha="center",
                                    fontsize=7, color=col,
                                    bbox=dict(boxstyle="round,pad=0.2", fc="white",
                                              ec=col, lw=0.6, alpha=0.9))
                else:
                    vals = [rr[var] for rr in res]
                    if var in ("vel_chnl", "vel_total", "q_chnl", "flow_area", "top_width"):
                        ax.fill_between(d, 0, vals, color=col, alpha=0.07, lw=0)
                    ax.plot(d, vals, "-o", ms=3.5, color=col, lw=1.8, mec="white", mew=0.6,
                            label=lab(pname), zorder=6)
            if var == "froude_chl" and si == 0:
                ax.axhline(1.0, color=C_CRIT, lw=0.9, ls="--", label="Fr = 1 (crítico)")
            if self.chkStruct.isChecked():
                self._draw_structures(ax, r, dist, var)
                if gap is not None and si + 1 < len(segs):
                    j, glen = gap
                    xj = 0.5 * (dist[-1] + segs[si + 1][1][0])
                    ax.axvline(xj, color="#455a64", lw=0.9, ls=(0, (4, 3)), zorder=3)
                    ax.annotate("Unión %s" % j.get("name", ""), (xj, 1.0),
                                xycoords=("data", "axes fraction"), xytext=(3, -12),
                                textcoords="offset points", fontsize=7, color="#455a64",
                                rotation=90, va="top")
            if self.chkLabels.isChecked():
                for x, dd in zip(xs_list, dist):
                    ax.axvline(dd, color="#cfd8dc", lw=0.5, zorder=0)
                    ax.annotate(x.rs_label(), (dd, 0.0), xycoords=("data", "axes fraction"),
                                xytext=(1, 2), textcoords="offset points", fontsize=6,
                                rotation=90, va="bottom", color="#78909c")
        if var == "elev":
            ax.plot(allx, [zfloor] * len(allx), alpha=0)
        ax.set_xlim(max(allx) + 0.01 * (max(allx) - min(allx) + 1),
                    min(allx) - 0.01 * (max(allx) - min(allx) + 1))   # aguas arriba a la izq.
        ax.set_xlabel("Distancia del canal principal desde aguas abajo (%s)" % u)
        yl = self.cbVar.currentText()
        if var in VAR_UNITS:
            yl += " (%s%s)" % (u, VAR_UNITS[var])
        elif var == "elev":
            yl = "Elevación (%s)" % u
        ax.set_ylabel(yl)
        title = "  →  ".join(r.label for r, _, _ in segs)
        style_axes(ax, title, self.cbVar.currentText())
        style_legend(ax, "best", 2 if len(sel) > 2 else 1)
        self.plot.draw()

    def _draw_structures(self, ax, r, dist, var):
        if not r.structures:
            return
        rs = [x.rs for x in r.xs]
        for st in r.structures:
            # posición interpolada entre las secciones vecinas
            for i in range(len(rs) - 1):
                if rs[i] > st.rs > rs[i + 1]:
                    f = (rs[i] - st.rs) / (rs[i] - rs[i + 1])
                    xd = dist[i] + f * (dist[i + 1] - dist[i])
                    break
            else:
                continue
            if var == "elev" and st.kind in ("bridge", "culvert"):
                bed = min(r.xs[i].ch_min, r.xs[i + 1].ch_min)
                w = max(abs(dist[0] - dist[-1]) * 0.012, st.width or 0.0)
                top = st.crest_max
                if st.kind == "bridge":
                    lo = st.low_chord_min
                    if lo is None:
                        continue
                    ax.add_patch(Rectangle((xd - w / 2, lo), w, (top or lo) - lo,
                                           facecolor=C_STRUCT, edgecolor="#263238", lw=0.8,
                                           zorder=7))
                    if st.piers:
                        ax.add_patch(Rectangle((xd - w * 0.15, bed - 0.3), w * 0.3,
                                               lo - bed + 0.3, facecolor="#90a4ae",
                                               edgecolor="#263238", lw=0.6, zorder=6))
                else:
                    top = top if top is not None else st.inv_up + st.rise
                    ax.add_patch(Rectangle((xd - w / 2, bed - 0.5), w, top - bed + 0.5,
                                           facecolor="#bcaaa4", edgecolor="#4e342e", lw=0.8,
                                           zorder=7))
                    ax.plot([xd - w / 2, xd + w / 2], [st.inv_up, st.inv_dn], color="#263238",
                            lw=0.6, zorder=8)
                    ax.fill_between([xd - w / 2, xd + w / 2], [st.inv_up, st.inv_dn],
                                    [st.inv_up + st.rise, st.inv_dn + st.rise],
                                    color="white", ec="#263238", lw=0.6, zorder=8)
                ax.annotate(st.name or ("Puente" if st.kind == "bridge" else "Alcantarilla"),
                            (xd, top), xytext=(0, 6), textcoords="offset points",
                            ha="center", fontsize=7, color="#263238", zorder=9,
                            bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="#90a4ae",
                                      lw=0.5, alpha=0.9))
            elif var == "elev":
                bed = min(r.xs[i].ch_min, r.xs[i + 1].ch_min)
                top = st.weir_crest if st.weir_crest is not None else bed
                w = max(abs(dist[0] - dist[-1]) * 0.012, st.width or 0.0)
                ax.add_patch(Rectangle((xd - w / 2, bed - 0.5), w, top - bed + 0.5,
                                       facecolor=C_STRUCT, edgecolor="#263238", lw=0.8,
                                       zorder=7))
                for g in st.gates:
                    ax.add_patch(Rectangle((xd - w / 2, g["invert"]), w,
                                           min(g["opening"], g["height"]),
                                           facecolor="#b3e5fc", edgecolor="#263238",
                                           lw=0.6, zorder=8))
                ax.annotate(st.name or "Estructura", (xd, top), xytext=(0, 6),
                            textcoords="offset points", ha="center", fontsize=7,
                            color="#263238", zorder=9,
                            bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="#90a4ae",
                                      lw=0.5, alpha=0.9))
            else:
                ax.axvline(xd, color=C_STRUCT, lw=1.2, alpha=0.7, zorder=3)


# ----------------------------------------------------------------------
class RatingCurveWindow(_ResultWindow):
    def __init__(self, main, parent=None):
        super().__init__(main, "Curva de Descarga (Rating Curve)", parent, with_rs=True)
        self.lstProf.setEnabled(False)
        self.side.addWidget(QLabel("<i>La curva usa todos los perfiles calculados\n"
                                   "y una curva continua por tanteo.</i>"))
        self.chkFull = QCheckBox("Curva continua (flujo normal local)")
        self.chkFull.setChecked(True)
        self.chkFull.toggled.connect(self.redraw)
        self.side.addWidget(self.chkFull)
        self.refresh()

    def redraw(self, *_):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        r = self.reach()
        rs = self.cbRS.currentData()
        xs = r.find(rs) if (r and rs is not None) else None
        if not xs:
            self.plot.draw()
            return
        pts = []
        res = self.project.results
        if res:
            for p in range(len(res["profiles"])):
                rec = self.project.result(r.key, p, rs)
                if rec:
                    pts.append((rec["q_total"], rec["ws"], res["profiles"][p]))
        pts.sort()
        if pts:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], "o", color=C_WS, ms=7,
                    mec="white", mew=1.2, label="W.S. de los perfiles", zorder=6)
            for q, w, n in pts:
                ax.annotate(n, (q, w), fontsize=7, xytext=(4, -10), textcoords="offset points")
        if self.chkFull.isChecked() and pts and len(pts) >= 1:
            # Pendiente de energía media de los perfiles calculados
            sf = np.mean([self.project.result(r.key, p, rs)["eg_slope"]
                          for p in range(len(res["profiles"]))])
            from ..engine.solver import SteadySolver
            s = SteadySolver(self.project.units)
            qmax = max(p[0] for p in pts) * 1.3
            qs = np.linspace(qmax / 40, qmax, 40)
            ws = [s.normal(xs, q, sf) for q in qs]
            ax.plot(qs, ws, "-", color="#00897b", lw=1.8, alpha=0.9,
                    label="Flujo normal local (Sf=%.5f)" % sf)
            ax.fill_betweenx(ws, 0, qs, color="#00897b", alpha=0.05)
        u = self.ulen()
        uq = "m³/s" if self.project.units == "SI" else "cfs"
        ax.set_xlabel("Caudal total (%s)" % uq)
        ax.set_ylabel("Elevación W.S. (%s)" % u)
        style_axes(ax, "%s   ·   RS %s" % (r.label, xs.rs_label()), "Curva de descarga")
        style_legend(ax, "lower right")
        self.plot.draw()


# ----------------------------------------------------------------------
class XYZWindow(_ResultWindow):
    PROJECTION = "3d"

    def __init__(self, main, parent=None):
        super().__init__(main, "Gráfico de Perspectiva X-Y-Z", parent, multi_profile=False)
        self.chkCoords = QCheckBox("Usar coordenadas reales (GIS)")
        self.chkCoords.setChecked(True)
        self.chkCoords.toggled.connect(self.redraw)
        self.side.addWidget(self.chkCoords)
        self.chkSurf = QCheckBox("Superficie de agua")
        self.chkSurf.setChecked(True)
        self.chkSurf.toggled.connect(self.redraw)
        self.side.addWidget(self.chkSurf)
        self.refresh()

    def _xy(self, xs, stations, use_coords, dist):
        s = np.asarray(stations, dtype=float)
        if use_coords and xs.coords and len(xs.coords) >= 2:
            from ..engine.project import xs_station_xy
            return xs_station_xy(xs, s)
        return s - 0.5 * (xs.bank_l + xs.bank_r), np.full(len(s), dist)

    def redraw(self, *_):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        r = self.reach()
        if not r or not r.xs:
            self.plot.draw()
            return
        use = self.chkCoords.isChecked() and all(x.coords for x in r.xs)
        dist = [0.0] * len(r.xs)
        for i in range(len(r.xs) - 2, -1, -1):
            dist[i] = dist[i + 1] + r.xs[i].len_c
        sel = self.selected_profiles()
        res = self.reach_results(sel[0]) if sel else None
        wsurf = []
        for i, xs in enumerate(r.xs):
            X, Y = self._xy(xs, xs.sta, use, dist[i])
            ax.plot(X, Y, xs.elev, color="#5a4a2a", lw=1)
            if res and i < len(res):
                rec = res[i]
                wl = rec["wet_l"] if rec["wet_l"] is not None else xs.sta[0]
                wr = rec["wet_r"] if rec["wet_r"] is not None else xs.sta[-1]
                X2, Y2 = self._xy(xs, [wl, wr], use, dist[i])
                ax.plot(X2, Y2, [rec["ws"]] * 2, color=C_WS, lw=1.5)
                wsurf.append((X2, Y2, rec["ws"]))
        if self.chkSurf.isChecked() and len(wsurf) >= 2:
            Xs = np.array([[w[0][0], w[0][1]] for w in wsurf])
            Ys = np.array([[w[1][0], w[1][1]] for w in wsurf])
            Zs = np.array([[w[2], w[2]] for w in wsurf])
            ax.plot_surface(Xs, Ys, Zs, color=C_WATER, alpha=0.5, linewidth=0)
        # eje del cauce (thalweg)
        tx, ty, tz = [], [], []
        for i, xs in enumerate(r.xs):
            k = int(np.argmin(xs.elev))
            X, Y = self._xy(xs, [xs.sta[k]], use, dist[i])
            tx.append(X[0])
            ty.append(Y[0])
            tz.append(xs.elev[k])
        ax.plot(tx, ty, tz, color="black", lw=0.8, ls="--")
        ax.set_xlabel("X")
        ax.set_ylabel("Y" if use else "Distancia")
        ax.set_zlabel("Elevación")
        ax.set_title(r.label + ("  –  " + self.project.results["profiles"][sel[0]]
                                if sel and self.project.results else ""), fontsize=9)
        self.plot.draw()


# ----------------------------------------------------------------------
TABLES = {
    "Tabla estándar 1": [
        ("Q Total", "q_total", 2), ("Min Ch El", "min_ch_el", 2), ("W.S. Elev", "ws", 2),
        ("Crit W.S.", "crit_ws", 2), ("E.G. Elev", "eg", 2), ("E.G. Slope", "eg_slope", 6),
        ("Vel Chnl", "vel_chnl", 2), ("Flow Area", "flow_area", 2),
        ("Top Width", "top_width", 2), ("Froude # Chl", "froude_chl", 2)],
    "Tabla estándar 2 (distribución)": [
        ("E.G. Elev", "eg", 2), ("W.S. Elev", "ws", 2), ("Vel Head", "vel_head", 3),
        ("Frctn Loss", "frctn_loss", 3), ("C & E Loss", "ce_loss", 3),
        ("Q Left", "q_left", 2), ("Q Channel", "q_chnl", 2), ("Q Right", "q_right", 2),
        ("Top W Left", "tw_left", 2), ("Top W Chnl", "tw_chnl", 2), ("Top W Right", "tw_right", 2)],
    "Velocidades y áreas": [
        ("Vel Left", "vel_left", 3), ("Vel Chnl", "vel_chnl", 3), ("Vel Right", "vel_right", 3),
        ("Vel Total", "vel_total", 3), ("Area Left", "area_left", 2),
        ("Area Chnl", "area_chnl", 2), ("Area Right", "area_right", 2),
        ("Alpha", "alpha", 3), ("Hydr Depth", "hydr_depth", 3), ("Max Chl Dpth", "max_depth", 3)],
    "Conveyance": [
        ("Conv. Total", "conv_total", 1), ("Conv. Left", "conv_left", 1),
        ("Conv. Chnl", "conv_chnl", 1), ("Conv. Right", "conv_right", 1),
        ("Wetted Per.", "wp_total", 2), ("Reach Len", "reach_len", 2),
        ("Spec Force", "spec_force", 2), ("Froude # XS", "froude_xs", 3)],
}


STRUCT_TABLE = "Estructuras en línea"
JUNCTION_TABLE = "Uniones entre tramos"


class TableWindow(QDialog):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Tabla de Resultados del Perfil")
        self.resize(1150, 600)
        v = QVBoxLayout(self)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Tabla:"))
        self.cbTable = QComboBox()
        self.cbTable.addItems(list(TABLES.keys()) + [STRUCT_TABLE, JUNCTION_TABLE,
                                                     "Errores, advertencias y notas"])
        hb.addWidget(self.cbTable)
        hb.addWidget(QLabel("Tramo:"))
        self.cbReach = QComboBox()
        hb.addWidget(self.cbReach, 1)
        hb.addWidget(QLabel("Perfil:"))
        self.cbProf = QComboBox()
        hb.addWidget(self.cbProf)
        b = QPushButton("Copiar")
        b.clicked.connect(lambda: copy_table_to_clipboard(self.tbl))
        hb.addWidget(b)
        b = QPushButton("Exportar CSV...")
        b.clicked.connect(self.export)
        hb.addWidget(b)
        v.addLayout(hb)
        self.tbl = QTableWidget()
        self.tbl.verticalHeader().setDefaultSectionSize(20)
        v.addWidget(self.tbl, 1)
        self.txt = QPlainTextEdit()
        self.txt.setReadOnly(True)
        self.txt.hide()
        v.addWidget(self.txt, 1)
        for c in (self.cbTable, self.cbReach, self.cbProf):
            c.currentIndexChanged.connect(self.fill)
        self.refresh()

    def refresh(self):
        p = self.main.project
        for c in (self.cbReach, self.cbProf):
            c.blockSignals(True)
        kr, kp = self.cbReach.currentData(), self.cbProf.currentData()
        self.cbReach.clear()
        self.cbReach.addItem("(todos)", None)
        for r in p.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbProf.clear()
        self.cbProf.addItem("(todos)", None)
        for j, n in enumerate((p.results or {}).get("profiles", [])):
            self.cbProf.addItem(n, j)
        self.cbReach.setCurrentIndex(max(self.cbReach.findData(kr), 0))
        self.cbProf.setCurrentIndex(max(self.cbProf.findData(kp), 0))
        for c in (self.cbReach, self.cbProf):
            c.blockSignals(False)
        self.fill()

    def fill(self, *_):
        p = self.main.project
        name = self.cbTable.currentText()
        if name in (STRUCT_TABLE, JUNCTION_TABLE):
            self.txt.hide()
            self.tbl.show()
            self._fill_special(name)
            return
        if name not in TABLES:
            self.tbl.hide()
            self.txt.show()
            msgs = (p.results or {}).get("messages", [])
            self.txt.setPlainText("\n".join(m[1] for m in msgs) or "Sin mensajes.")
            return
        self.txt.hide()
        self.tbl.show()
        cols = TABLES[name]
        self.tbl.clear()
        heads = ["Tramo", "River Sta", "Perfil"] + [c[0] for c in cols]
        self.tbl.setColumnCount(len(heads))
        self.tbl.setHorizontalHeaderLabels(heads)
        rows = []
        res = p.results
        if res:
            for r in p.reaches:
                if self.cbReach.currentData() not in (None, r.key):
                    continue
                data = res["data"].get(r.key, [])
                if not data:
                    continue
                for i in range(len(data[0])):
                    for j, prof in enumerate(res["profiles"]):
                        if self.cbProf.currentData() not in (None, j) or j >= len(data):
                            continue
                        rec = data[j][i]
                        rows.append((r.label, rec, prof))
        self.tbl.setRowCount(len(rows))
        for i, (lab, rec, prof) in enumerate(rows):
            self.tbl.setItem(i, 0, item(lab, False))
            self.tbl.setItem(i, 1, item(rec["rs_label"], False))
            self.tbl.setItem(i, 2, item(prof, False))
            for k, (_, key, dec) in enumerate(cols):
                it = item(fnum(rec.get(key), dec), False, True)
                if key == "ws" and rec.get("crit_assumed"):
                    it.setForeground(Qt.GlobalColor.red)
                    it.setToolTip("Profundidad crítica asumida")
                self.tbl.setItem(i, 3 + k, it)
        self.tbl.resizeColumnsToContents()

    def _fill_special(self, name):
        p = self.main.project
        res = p.results or {}
        kr = self.cbReach.currentData()
        kp = self.cbProf.currentData()
        pname = res.get("profiles", [None] * 999)[kp] if kp is not None else None
        rlabel = p.reach_by_key(kr).label if kr and p.reach_by_key(kr) else None
        if name == STRUCT_TABLE:
            heads = ["Tramo", "Estructura (RS)", "Perfil", "Q total", "W.S. aguas arriba",
                     "E.G. aguas arriba", "W.S. aguas abajo", "Cota cresta / calzada", "Q vertedero",
                     "Q compuertas / abertura", "Control", "Tipo de flujo"]
            rows = []
            for s in res.get("structures", []):
                if (rlabel and s.get("reach") != rlabel) or (pname and s.get("profile") != pname):
                    continue
                rows.append([s.get("reach"), s.get("label"), s.get("profile"),
                             fnum(s.get("q"), 2), fnum(s.get("hw"), 3), fnum(s.get("eg"), 3),
                             fnum(s.get("tw"), 3), fnum(s.get("crest"), 3),
                             fnum(s.get("q_weir"), 2), fnum(s.get("q_gates"), 2),
                             s.get("control", ""), s.get("mode", "")])
        else:
            heads = ["Unión", "Perfil", "Tramos aguas arriba", "Tramos aguas abajo",
                     "Longitudes", "Reparto de caudal (optimizado)"]
            rows = []
            opt = {(d["junction"], d["profile"]): d for d in res.get("junctions", [])}
            for j in p.junctions:
                for prof in (res.get("profiles") or [""]):
                    if pname and prof != pname:
                        continue
                    d = opt.get((j.get("name", ""), prof))
                    split = ""
                    if d:
                        split = ", ".join("%s: %s" % (p.reach_by_key(k).label if p.reach_by_key(k)
                                                        else k, fnum(q, 3))
                                          for k, q in d["split"].items())
                    lab = lambda k: p.reach_by_key(k).label if p.reach_by_key(k) else k
                    rows.append([j.get("name", ""), prof, "; ".join(lab(k) for k in j["up"]),
                                 "; ".join(lab(k) for k in j["dn"]),
                                 "; ".join("%s = %g" % (lab(k), v)
                                           for k, v in (j.get("lengths") or {}).items()),
                                 split or ("(no optimizado)" if len(j["dn"]) > 1 else "-")])
        self.tbl.clear()
        self.tbl.setColumnCount(len(heads))
        self.tbl.setHorizontalHeaderLabels(heads)
        self.tbl.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for c, v in enumerate(row):
                self.tbl.setItem(i, c, item(v, False, 3 <= c <= 9 and name == STRUCT_TABLE))
        self.tbl.resizeColumnsToContents()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Exportar tabla", "", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow([self.tbl.horizontalHeaderItem(c).text()
                        for c in range(self.tbl.columnCount())])
            for r in range(self.tbl.rowCount()):
                w.writerow([self.tbl.item(r, c).text() if self.tbl.item(r, c) else ""
                            for c in range(self.tbl.columnCount())])
