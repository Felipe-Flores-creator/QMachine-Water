# -*- coding: utf-8 -*-
"""Herramientas de diseño hidráulico (equivalente a "Hydraulic Design
Functions" de HEC-RAS): socavación en puentes, canal uniforme y transporte de
sedimentos."""
import math

import numpy as np
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QComboBox,
    QPushButton, QTabWidget, QWidget, QLineEdit, QTableWidget, QHeaderView, QSplitter,
    QTextBrowser, QCheckBox)

from ..engine import design
from .common import (PlotWidget, spin, item, fnum, warn, parse_float, copy_table_to_clipboard,
                     style_axes, style_legend, gradient_fill, C_GROUND, C_GROUND_FILL,
                     C_GROUND_DARK, C_WATER, C_WATER_DEEP, C_WS, PROFILE_COLORS)


class _SourcePicker(QGroupBox):
    """Selector de tramo / RS / perfil para tomar datos de los resultados."""

    def __init__(self, main, title="Tomar datos de los resultados", with_rs=True,
                 second_rs=None, parent=None):
        super().__init__(title, parent)
        self.main = main
        g = QGridLayout(self)
        g.addWidget(QLabel("Tramo:"), 0, 0)
        self.cbReach = QComboBox()
        g.addWidget(self.cbReach, 0, 1, 1, 3)
        g.addWidget(QLabel("Perfil:"), 1, 0)
        self.cbProf = QComboBox()
        g.addWidget(self.cbProf, 1, 1)
        self.cbRS = self.cbRS2 = None
        if with_rs:
            g.addWidget(QLabel(second_rs and "RS puente:" or "RS:"), 1, 2)
            self.cbRS = QComboBox()
            g.addWidget(self.cbRS, 1, 3)
        if second_rs:
            g.addWidget(QLabel(second_rs), 2, 2)
            self.cbRS2 = QComboBox()
            g.addWidget(self.cbRS2, 2, 3)
        self.btn = QPushButton("Tomar de los resultados")
        g.addWidget(self.btn, 2, 0, 1, 2)
        self.cbReach.currentIndexChanged.connect(self._fill_rs)
        self.refresh()

    def refresh(self):
        p = self.main.project
        keep = self.cbReach.currentData()
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in p.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.setCurrentIndex(max(self.cbReach.findData(keep), 0))
        self.cbReach.blockSignals(False)
        kp = self.cbProf.currentIndex()
        self.cbProf.clear()
        for j, n in enumerate((p.results or {}).get("profiles", [])):
            self.cbProf.addItem(n, j)
        self.cbProf.setCurrentIndex(kp if 0 <= kp < self.cbProf.count() else
                                    self.cbProf.count() - 1)
        self._fill_rs()

    def _fill_rs(self, *_):
        r = self.reach()
        for k, cb in enumerate((self.cbRS, self.cbRS2)):
            if cb is None:
                continue
            keep = cb.currentData()
            cb.clear()
            if r:
                for xs in r.xs:
                    cb.addItem(xs.rs_label(), xs.rs)
            i = cb.findData(keep)
            if i < 0 and r and len(r.xs) > 1:
                i = len(r.xs) // 2 + (0 if k == 0 else -1)
            cb.setCurrentIndex(max(i, 0))

    def reach(self):
        return self.main.project.reach_by_key(self.cbReach.currentData())

    def record(self, second=False):
        p = self.main.project
        cb = self.cbRS2 if second else self.cbRS
        r = self.reach()
        if not p.results or r is None or self.cbProf.currentData() is None:
            return None
        if cb is None:
            return None
        return p.result(r.key, self.cbProf.currentData(), cb.currentData())


def _fields(grid, spec, row0=0, cols=2):
    """Crea campos numéricos. spec: [(clave, etiqueta, valor, dec)]"""
    out = {}
    for i, (k, lab, val, dec) in enumerate(spec):
        r, c = row0 + i // cols, (i % cols) * 2
        grid.addWidget(QLabel(lab), r, c)
        s = spin(val, -1e9, 1e9, dec)
        s.setMinimumWidth(80)
        grid.addWidget(s, r, c + 1)
        out[k] = s
    return out


# ======================================================================
class BridgeScourTab(QWidget):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        u = main.ulen()
        h = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        h.addWidget(split)
        left = QWidget()
        v = QVBoxLayout(left)
        self.src = _SourcePicker(main, second_rs="RS aproximación:")
        self.src.btn.clicked.connect(self.take)
        v.addWidget(self.src)

        gb = QGroupBox("Socavación por contracción (Laursen)")
        g = QGridLayout(gb)
        self.fc = _fields(g, [
            ("q1", "Q1 aproximación:", 100, 3), ("w1", "W1 aproximación (%s):" % u, 40, 2),
            ("y1", "y1 aproximación (%s):" % u, 2, 3), ("v1", "V1 aproximación (%s/s):" % u, 1.5, 3),
            ("q2", "Q2 en el puente:", 100, 3), ("w2", "W2 en el puente (%s):" % u, 30, 2),
            ("y0", "y0 en el puente (%s):" % u, 2, 3), ("s1", "Pendiente energía S1:", 0.001, 6),
            ("d50", "D50 (%s):" % ("mm" if main.project.units == "SI" else "in"), 2.0, 3)])
        v.addWidget(gb)

        gb = QGroupBox("Socavación en pilas (CSU / HEC-18)")
        g = QGridLayout(gb)
        self.fp = _fields(g, [
            ("a", "Ancho de pila a (%s):" % u, 1.2, 3), ("L", "Largo de pila (%s):" % u, 8, 2),
            ("y1", "y1 frente a la pila (%s):" % u, 2.5, 3), ("v1", "V1 frente a la pila:", 1.8, 3),
            ("angle", "Ángulo de ataque (°):", 0, 1), ("k4", "K4 (acorazamiento):", 1.0, 2)])
        g.addWidget(QLabel("Forma:"), 3, 0)
        self.cbShape = QComboBox()
        for k, (t, _) in design.PIER_SHAPES.items():
            self.cbShape.addItem(t, k)
        self.cbShape.setCurrentIndex(1)
        g.addWidget(self.cbShape, 3, 1)
        g.addWidget(QLabel("Lecho:"), 3, 2)
        self.cbBed = QComboBox()
        for k, (t, _) in design.BED_CONDITIONS.items():
            self.cbBed.addItem(t, k)
        g.addWidget(self.cbBed, 3, 3)
        g.addWidget(QLabel("Estaciones de pilas:"), 4, 0)
        self.edPiers = QLineEdit("")
        self.edPiers.setPlaceholderText("p. ej. 95, 115 (para el dibujo)")
        g.addWidget(self.edPiers, 4, 1, 1, 3)
        v.addWidget(gb)

        gb = QGroupBox("Socavación en estribos (izquierdo / derecho)")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Método:"), 0, 0)
        self.cbAbM = QComboBox()
        self.cbAbM.addItem("Froehlich", "froehlich")
        self.cbAbM.addItem("HIRE", "hire")
        g.addWidget(self.cbAbM, 0, 1)
        g.addWidget(QLabel("Tipo:"), 0, 2)
        self.cbAbT = QComboBox()
        for k, (t, _) in design.ABUTMENT_TYPES.items():
            self.cbAbT.addItem(t, k)
        self.cbAbT.setCurrentIndex(2)
        g.addWidget(self.cbAbT, 0, 3)
        g.addWidget(QLabel(""), 1, 0)
        g.addWidget(QLabel("<b>Izquierdo</b>"), 1, 1)
        g.addWidget(QLabel("<b>Derecho</b>"), 1, 3)
        self.fa = {}
        for r_, (k, lab, val, dec) in enumerate((
                ("L", "L' obstruido (%s):" % u, 30, 2), ("ya", "Profundidad ya (%s):" % u, 1.0, 3),
                ("fr", "Froude:", 0.3, 3), ("angle", "Ángulo terraplén (°):", 90, 1))):
            g.addWidget(QLabel(lab), 2 + r_, 0)
            for side, col in (("l", 1), ("r", 3)):
                s = spin(val, -1e9, 1e9, dec)
                g.addWidget(s, 2 + r_, col)
                self.fa[(side, k)] = s
        v.addWidget(gb)
        b = QPushButton("Calcular socavación")
        b.setMinimumHeight(32)
        f = b.font()
        f.setBold(True)
        b.setFont(f)
        b.clicked.connect(self.compute)
        v.addWidget(b)
        v.addStretch(1)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.out = QTextBrowser()
        self.out.setMaximumHeight(230)
        rv.addWidget(self.out)
        self.plot = PlotWidget()
        rv.addWidget(self.plot, 1)
        split.addWidget(right)
        split.setSizes([520, 620])

    def take(self):
        bri = self.src.record()
        app = self.src.record(second=True)
        if not bri or not app:
            warn(self, "No hay resultados para ese tramo/perfil. Calcule primero.")
            return
        g = design._g(self.main.project.units)

        def dep(a, t):
            return a / t if t > 0 else 0.0
        self.fc["q1"].setValue(app["q_chnl"])
        self.fc["w1"].setValue(app["tw_chnl"])
        self.fc["y1"].setValue(dep(app["area_chnl"], app["tw_chnl"]))
        self.fc["v1"].setValue(app["vel_chnl"])
        self.fc["q2"].setValue(bri["q_chnl"])
        self.fc["w2"].setValue(bri["tw_chnl"])
        self.fc["y0"].setValue(dep(bri["area_chnl"], bri["tw_chnl"]))
        self.fc["s1"].setValue(app["eg_slope"])
        self.fp["y1"].setValue(app["max_depth"])
        self.fp["v1"].setValue(app["vel_chnl"])
        for side, kq, ka, kt, kv in (("l", "q_left", "area_left", "tw_left", "vel_left"),
                                     ("r", "q_right", "area_right", "tw_right", "vel_right")):
            ya = dep(app[ka], app[kt])
            self.fa[(side, "L")].setValue(app[kt])
            self.fa[(side, "ya")].setValue(ya)
            self.fa[(side, "fr")].setValue(app[kv] / math.sqrt(g * ya) if ya > 0 else 0.0)

    def compute(self):
        un = self.main.project.units
        u = self.main.ulen()
        F = {k: s.value() for k, s in self.fc.items()}
        d50 = F["d50"] / (1000.0 if un == "SI" else 12.0)
        try:
            c = design.contraction_scour(F["q1"], F["q2"], F["w1"], F["w2"], F["y1"], F["y0"],
                                         F["v1"], d50, F["s1"], un)
            P = {k: s.value() for k, s in self.fp.items()}
            pr = design.pier_scour(P["a"], P["y1"], P["v1"], self.cbShape.currentData(),
                                   P["L"], P["angle"], self.cbBed.currentData(), P["k4"], un)
            ab = {}
            for side in ("l", "r"):
                A = {k: self.fa[(side, k)].value() for k in ("L", "ya", "fr", "angle")}
                if A["L"] <= 0 or A["ya"] <= 0:
                    ab[side] = None
                    continue
                if self.cbAbM.currentData() == "hire":
                    ab[side] = design.abutment_scour_hire(A["ya"], A["fr"],
                                                          self.cbAbT.currentData(), A["angle"])
                else:
                    ab[side] = design.abutment_scour_froehlich(A["L"], A["ya"], A["fr"],
                                                               self.cbAbT.currentData(),
                                                               A["angle"])
        except (ValueError, ZeroDivisionError) as e:
            warn(self, "Datos inválidos: %s" % e)
            return
        rows = [("Contracción – condición", c["condition"], ""),
                ("Velocidad crítica Vc", fnum(c["vc"], 3), u + "/s"),
                ("Profundidad tras socavar y2", fnum(c["y2"], 3), u),
                ("<b>Socavación por contracción ys</b>", "<b>%s</b>" % fnum(c["ys"], 3), u),
                ("Pila – Froude / K1 / K2 / K3", "%s / %s / %s / %s" % (
                    fnum(pr["fr"], 3), fnum(pr["k1"], 2), fnum(pr["k2"], 3), fnum(pr["k3"], 2)), ""),
                ("<b>Socavación local en pila ys</b>", "<b>%s</b>%s" % (
                    fnum(pr["ys"], 3), " (limitada a %s)" % fnum(pr["limit"], 2)
                    if pr["capped"] else ""), u)]
        for side, nm in (("l", "izquierdo"), ("r", "derecho")):
            if ab[side]:
                rows.append(("<b>Estribo %s ys</b> (%s)" % (nm, ab[side]["method"]),
                             "<b>%s</b>" % fnum(ab[side]["ys"], 3), u))
        tot_p = c["ys"] + pr["ys"]
        rows.append(("<b>Total en pila (contracción + local)</b>",
                     "<b style='color:#c62828'>%s</b>" % fnum(tot_p, 3), u))
        html = "<table cellspacing='3'>" + "".join(
            "<tr><td>%s</td><td align='right'>%s</td><td style='color:#78909c'>%s</td></tr>" % r
            for r in rows) + "</table><p style='color:#78909c'><small>HEC-18. Verifique los " \
                             "rangos de validez y use juicio de ingeniería.</small></p>"
        self.out.setHtml(html)
        self.draw(c, pr, ab)

    def draw(self, c, pr, ab):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        r = self.src.reach()
        xs = r.find(self.src.cbRS.currentData()) if r and self.src.cbRS.currentData() is not None \
            else None
        if xs is None:
            self.plot.draw()
            return
        u = self.main.ulen()
        x, z = np.array(xs._x), np.array(xs._z)
        zb = z.min() - c["ys"] - pr["ys"] - 1.0
        gradient_fill(ax, x, zb, z, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
        ax.plot(x, z, "-", color=C_GROUND, lw=1.5, label="Terreno actual", zorder=5)
        rec = self.src.record()
        if rec:
            ss = np.linspace(x[0], x[-1], 400)
            zz = np.interp(ss, x, z)
            gradient_fill(ax, ss, zz, np.maximum(zz, rec["ws"]), C_WATER, C_WATER_DEEP,
                          alpha=0.6, zorder=2)
            ax.axhline(rec["ws"], color=C_WS, lw=1.4, label="W.S.", zorder=6)
        # prisma de socavación
        zs = z.copy()
        inch = (x >= xs.bank_l) & (x <= xs.bank_r)
        zs[inch] -= c["ys"]
        try:
            piers = [parse_float(t) for t in self.edPiers.text().split(",") if t.strip()]
        except ValueError:
            piers = []
        ss = np.linspace(x[0], x[-1], 800)
        zline = np.interp(ss, x, zs)
        theta = math.radians(30.0)        # talud del cono de socavación
        for ps in piers:
            depth = pr["ys"]
            half = depth / math.tan(theta) + self.fp["a"].value() / 2
            m = np.abs(ss - ps) <= half
            cone = np.interp(ps, x, zs) - depth + np.abs(ss[m] - ps) * math.tan(theta) - 0 * half
            zline[m] = np.minimum(zline[m], cone)
        wl = rec["wet_l"] if rec and rec.get("wet_l") is not None else xs.bank_l
        wr = rec["wet_r"] if rec and rec.get("wet_r") is not None else xs.bank_r
        for side, sta in (("l", wl), ("r", wr)):
            if ab.get(side):
                depth = ab[side]["ys"]
                half = depth / math.tan(theta)
                m = np.abs(ss - sta) <= half
                cone = np.interp(sta, x, zs) - depth + np.abs(ss[m] - sta) * math.tan(theta)
                zline[m] = np.minimum(zline[m], cone)
        ax.fill_between(ss, zline, np.interp(ss, x, z), where=zline < np.interp(ss, x, z),
                        color="#ef5350", alpha=0.35, lw=0, zorder=3, label="Socavación")
        ax.plot(ss, zline, "-", color="#c62828", lw=1.3, zorder=6, label="Fondo socavado")
        for ps in piers:
            a = self.fp["a"].value()
            top = rec["ws"] + 1.0 if rec else z.max()
            ax.fill_between([ps - a / 2, ps + a / 2], np.interp(ps, x, zs) - pr["ys"] - 0.5, top,
                            color="#546e7a", zorder=7)
        ax.set_xlabel("Estación (%s)" % u)
        ax.set_ylabel("Elevación (%s)" % u)
        style_axes(ax, "Socavación – RS %s" % xs.rs_label(), "contracción + pilas + estribos")
        style_legend(ax, "lower right")
        self.plot.draw()


# ======================================================================
class UniformChannelTab(QWidget):
    SOLVE = (("y", "Profundidad normal y"), ("b", "Ancho de fondo b"),
             ("S", "Pendiente S"), ("Q", "Caudal Q"))

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        u = main.ulen()
        h = QHBoxLayout(self)
        left = QVBoxLayout()
        gb = QGroupBox("Canal trapecial (rectangular: z = 0; triangular: b = 0)")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Calcular:"), 0, 0)
        self.cbSolve = QComboBox()
        for k, t in self.SOLVE:
            self.cbSolve.addItem(t, k)
        g.addWidget(self.cbSolve, 0, 1, 1, 3)
        self.f = _fields(g, [
            ("Q", "Caudal Q:", 25.0, 3), ("y", "Profundidad y (%s):" % u, 1.5, 3),
            ("b", "Ancho de fondo b (%s):" % u, 4.0, 3), ("S", "Pendiente S:", 0.001, 6),
            ("z1", "Talud izq. z1 (H:V):", 1.5, 2), ("z2", "Talud der. z2 (H:V):", 1.5, 2),
            ("n", "n de Manning:", 0.025, 4), ("fb", "Revancha (%s):" % u, 0.3, 2)], row0=1)
        self.cbSolve.currentIndexChanged.connect(self._lock)
        left.addWidget(gb)
        b = QPushButton("Calcular")
        b.setMinimumHeight(30)
        b.clicked.connect(self.compute)
        left.addWidget(b)
        self.out = QTextBrowser()
        left.addWidget(self.out, 1)
        h.addLayout(left, 1)
        self.plot = PlotWidget()
        h.addWidget(self.plot, 1)
        self._lock()

    def _lock(self, *_):
        k = self.cbSolve.currentData()
        for key in ("Q", "y", "b", "S"):
            self.f[key].setEnabled(key != k)

    def compute(self):
        un = self.main.project.units
        u = self.main.ulen()
        F = {k: s.value() for k, s in self.f.items()}
        k = self.cbSolve.currentData()
        try:
            if k == "Q":
                r = design.channel_props(F["y"], F["b"], F["z1"], F["z2"], F["n"], F["S"], un)
                r.update({"b": F["b"], "S": F["S"], "z1": F["z1"], "z2": F["z2"]})
                rr = design.uniform_channel("y", Q=r["Q"], b=F["b"], z1=F["z1"], z2=F["z2"],
                                            n=F["n"], S=F["S"], units=un)
                r["yc"], r["regime"] = rr["yc"], rr["regime"]
            else:
                r = design.uniform_channel(k, Q=F["Q"], y=F["y"], b=F["b"], z1=F["z1"],
                                           z2=F["z2"], n=F["n"], S=F["S"], units=un)
        except (ValueError, ZeroDivisionError, OverflowError) as e:
            warn(self, "No se pudo resolver: %s" % e)
            return
        for key in ("Q", "y", "b", "S"):
            self.f[key].setValue(r[key])
        uq = "m³/s" if un == "SI" else "cfs"
        ut = "N/m²" if un == "SI" else "lb/ft²"
        rows = [("Caudal Q", fnum(r["Q"], 3), uq), ("Profundidad normal y", fnum(r["y"], 3), u),
                ("Profundidad crítica yc", fnum(r["yc"], 3), u),
                ("Ancho de fondo b", fnum(r["b"], 3), u), ("Pendiente S", fnum(r["S"], 6), ""),
                ("Área A", fnum(r["A"], 3), u + "²"), ("Perímetro P", fnum(r["P"], 3), u),
                ("Radio hidráulico R", fnum(r["R"], 3), u), ("Ancho superficial T", fnum(r["T"], 3), u),
                ("Velocidad V", fnum(r["V"], 3), u + "/s"), ("Froude", fnum(r["Fr"], 3), r["regime"]),
                ("Esfuerzo de corte medio τ", fnum(r["tau"], 2), ut),
                ("Altura total con revancha", fnum(r["y"] + F["fb"], 3), u)]
        self.out.setHtml("<table cellspacing='3'>" + "".join(
            "<tr><td>%s</td><td align='right'><b>%s</b></td><td style='color:#78909c'>%s</td></tr>"
            % rw for rw in rows) + "</table>")
        self.draw(r, F["fb"])

    def draw(self, r, fb):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        y, b, z1, z2 = r["y"], r["b"], r["z1"], r["z2"]
        H = y + fb
        xs = [-z1 * H - 0.15 * (b + 1), -z1 * H, 0, b, b + z2 * H, b + z2 * H + 0.15 * (b + 1)]
        zs = [H, H, 0, 0, H, H]
        ax.fill_between(xs, -0.25 * H, zs, color=C_GROUND_FILL, alpha=0.9, lw=0)
        ax.plot(xs, zs, "-", color=C_GROUND, lw=1.8)
        wx = [-z1 * y, 0, b, b + z2 * y]
        wz = [y, 0, 0, y]
        gradient_fill(ax, np.array(wx), np.array(wz), y, C_WATER, C_WATER_DEEP, zorder=2)
        ax.plot([-z1 * y, b + z2 * y], [y, y], color=C_WS, lw=2, label="Profundidad normal")
        ax.plot([-z1 * r["yc"], b + z2 * r["yc"]], [r["yc"]] * 2, ":", color="#c62828", lw=1.3,
                label="Profundidad crítica")
        ax.plot([-z1 * H, b + z2 * H], [H, H], "--", color="#78909c", lw=0.9, label="Revancha")
        ax.set_aspect("auto")
        u = self.main.ulen()
        ax.set_xlabel("(%s)" % u)
        ax.set_ylabel("Altura (%s)" % u)
        style_axes(ax, "Canal uniforme", "V = %.2f %s/s · Fr = %.2f" % (r["V"], u, r["Fr"]))
        style_legend(ax, "upper center", 3)
        self.plot.draw()


# ======================================================================
class SedimentTab(QWidget):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        un = main.project.units
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.src = _SourcePicker(main, "Tramo y perfil", with_rs=False)
        self.src.btn.setText("Calcular a lo largo del tramo")
        self.src.btn.clicked.connect(self.compute)
        top.addWidget(self.src, 2)
        gb = QGroupBox("Sedimento")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Método:"), 0, 0)
        self.cbM = QComboBox()
        self.cbM.addItem("Meyer-Peter & Müller (gravas, carga de fondo)", "mpm")
        self.cbM.addItem("Engelund-Hansen (arenas, carga total)", "eh")
        g.addWidget(self.cbM, 0, 1, 1, 3)
        self.f = _fields(g, [("d50", "D50 (%s):" % ("mm" if un == "SI" else "in"), 20.0, 3),
                             ("ss", "Peso específico relativo:", 2.65, 3)], row0=1)
        top.addWidget(gb, 2)
        v.addLayout(top)
        split = QSplitter(Qt.Orientation.Vertical)
        self.tbl = QTableWidget()
        self.tbl.verticalHeader().setDefaultSectionSize(20)
        split.addWidget(self.tbl)
        self.plot = PlotWidget()
        split.addWidget(self.plot)
        split.setSizes([220, 380])
        v.addWidget(split, 1)
        hb = QHBoxLayout()
        b = QPushButton("Copiar tabla")
        b.clicked.connect(lambda: copy_table_to_clipboard(self.tbl))
        hb.addWidget(b)
        hb.addStretch(1)
        v.addLayout(hb)

    def compute(self):
        p = self.main.project
        r = self.src.reach()
        j = self.src.cbProf.currentData()
        if not p.results or r is None or j is None:
            warn(self, "No hay resultados. Calcule primero el flujo permanente.")
            return
        un = p.units
        d50 = self.f["d50"].value() / (1000.0 if un == "SI" else 12.0)
        ss = self.f["ss"].value()
        recs = p.results["data"].get(r.key, [])[j]
        rows = []
        for rec in recs:
            R = rec["area_chnl"] / rec["wp_chnl"] if rec.get("wp_chnl") else 0.0
            s = design.sediment_capacity(rec["q_chnl"], rec["vel_chnl"], R, rec["eg_slope"],
                                         rec["tw_chnl"], d50, self.cbM.currentData(), un, ss)
            rows.append((rec, R, s))
        heads = ["River Sta", "Q canal", "V canal", "R", "S energía", "τ", "τ*", "qs (por m)",
                 "Qs total", "t/día"]
        self.tbl.clear()
        self.tbl.setColumnCount(len(heads))
        self.tbl.setHorizontalHeaderLabels(heads)
        self.tbl.setRowCount(len(rows))
        for i, (rec, R, s) in enumerate(rows):
            vals = [rec["rs_label"], fnum(rec["q_chnl"], 2), fnum(rec["vel_chnl"], 3),
                    fnum(R, 3), fnum(rec["eg_slope"], 6), fnum(s["tau"], 2),
                    fnum(s["tau_star"], 4), "%.3e" % s["qs_unit"], "%.3e" % s["qs"],
                    fnum(s["t_day"], 1)]
            for c, val in enumerate(vals):
                self.tbl.setItem(i, c, item(val, False, c > 0))
        self.tbl.resizeColumnsToContents()
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        dist = [0.0] * len(r.xs)
        for i in range(len(r.xs) - 2, -1, -1):
            dist[i] = dist[i + 1] + r.xs[i].len_c
        d = dist[:len(rows)]
        t = [s["t_day"] for _, _, s in rows]
        ax.fill_between(d, 0, t, color=PROFILE_COLORS[1], alpha=0.12, lw=0)
        ax.plot(d, t, "-o", color=PROFILE_COLORS[1], lw=1.8, ms=3.5, mec="white",
                label="Capacidad de transporte")
        ax2 = ax.twinx()
        ax2.plot(d, [s["tau_star"] for _, _, s in rows], "--", color="#ef6c00", lw=1.1,
                 label="τ* (Shields)")
        if self.cbM.currentData() == "mpm":
            ax2.axhline(0.047, color="#ef6c00", lw=0.8, ls=":", label="τ*c = 0.047")
        ax2.set_ylabel("τ* (adimensional)", fontsize=9, color="#ef6c00")
        ax2.tick_params(labelsize=8, colors="#ef6c00")
        for sp in ("top",):
            ax2.spines[sp].set_visible(False)
        ax.set_xlim(max(d) if d else 1, min(d) if d else 0)
        ax.set_xlabel("Distancia desde aguas abajo (%s)" % self.main.ulen())
        ax.set_ylabel("Capacidad (t/día)")
        style_axes(ax, "%s – %s" % (r.label, self.src.cbProf.currentText()),
                   self.cbM.currentText().split(" (")[0])
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, fontsize=7.5, loc="upper left", framealpha=0.85,
                  edgecolor="#d0d7de")
        self.plot.draw()


# ======================================================================
class DesignToolsWindow(QDialog):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Herramientas de diseño hidráulico")
        self.resize(1250, 760)
        v = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.scour = BridgeScourTab(main)
        self.channel = UniformChannelTab(main)
        self.sed = SedimentTab(main)
        self.tabs.addTab(self.scour, "Socavación en puentes")
        self.tabs.addTab(self.channel, "Canal uniforme")
        self.tabs.addTab(self.sed, "Transporte de sedimentos")
        v.addWidget(self.tabs, 1)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)

    def refresh(self):
        self.scour.src.refresh()
        self.sed.src.refresh()
