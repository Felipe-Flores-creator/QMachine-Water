# -*- coding: utf-8 -*-
"""Hidrología lluvia–caudal: tormenta de diseño y subcuencas (pérdidas SCS,
Green-Ampt o inicial/constante; hidrograma unitario del SCS; caudal base), con
envío de los hidrogramas al flujo no permanente."""
import copy

import numpy as np
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QListWidget,
    QPushButton, QLineEdit, QComboBox, QTabWidget, QWidget, QStackedWidget, QSplitter,
    QDialogButtonBox, QDoubleSpinBox, QFormLayout)

from ..engine import hydrology as HY
from .common import PlotWidget, spin, warn, info, style_axes, style_legend
from .geometry_editor import StaElevTable

C_RAIN = "#5c6bc0"
C_LOSS = "#bdbdbd"
C_Q = "#1565c0"
C_QB = "#8d6e63"


def _u(project):
    """(lámina, área, caudal)"""
    return ("mm", "km²", "m³/s") if project.units == "SI" else ("in", "mi²", "cfs")


class TcDialog(QDialog):
    """Estimación del tiempo de concentración (Kirpich o California)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Estimar el tiempo de concentración")
        v = QVBoxLayout(self)
        f = QFormLayout()
        self.cb = QComboBox()
        self.cb.addItem("California (Chile, MOP): Tc = 0,95·(L³/H)^0,385", "cal")
        self.cb.addItem("Kirpich: Tc = 0,0195·L^0,77·S^−0,385 (min)", "kir")
        f.addRow("Fórmula:", self.cb)
        self.spL = spin(5.0, 0.01, 1e4, 3)
        self.spL.setSuffix(" km")
        f.addRow("Largo del cauce principal L:", self.spL)
        self.spH = spin(200.0, 0.01, 1e5, 2)
        self.spH.setSuffix(" m")
        f.addRow("Desnivel del cauce H:", self.spH)
        v.addLayout(f)
        self.lbl = QLabel()
        v.addWidget(self.lbl)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        for w in (self.cb, self.spL, self.spH):
            sig = w.currentIndexChanged if w is self.cb else w.valueChanged
            sig.connect(self.update)
        self.update()

    def value(self):
        L, H = self.spL.value(), self.spH.value()
        if self.cb.currentData() == "cal":
            return HY.california_tc(L, H)
        return HY.kirpich_tc(L * 1000.0, H / (L * 1000.0))

    def update(self, *_):
        tc = self.value()
        self.lbl.setText("<b>Tc = %.2f h</b> (%.0f min); pendiente media %.4f m/m"
                         % (tc, tc * 60, self.spH.value() / (self.spL.value() * 1000.0)))


class HydrologyDialog(QDialog):
    flowChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Hidrología (lluvia–caudal)")
        self.resize(1250, 720)
        self.H = None
        self.cur = None
        self._loading = False
        v = QVBoxLayout(self)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Intervalo de cálculo Δt:"))
        self.spDt = spin(10, 1, 1440, 1)
        self.spDt.setSuffix(" min")
        hb.addWidget(self.spDt)
        hb.addWidget(QLabel("   Largo de los hidrogramas:"))
        self.spDur = spin(24, 0.5, 2000, 2)
        self.spDur.setSuffix(" h")
        hb.addWidget(self.spDur)
        hb.addStretch(1)
        v.addLayout(hb)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._storm_tab(), "1. Tormenta")
        self.tabs.addTab(self._basin_tab(), "2. Subcuencas")
        v.addWidget(self.tabs, 1)
        hb = QHBoxLayout()
        b = QPushButton("Calcular y graficar")
        b.clicked.connect(self.compute)
        hb.addWidget(b)
        self.btnSend = QPushButton("Enviar al flujo no permanente")
        self.btnSend.setToolTip("Escribe los hidrogramas de las subcuencas conectadas como "
                                "condición de borde aguas arriba o caudal lateral")
        self.btnSend.clicked.connect(self.send)
        hb.addWidget(self.btnSend)
        hb.addStretch(1)
        b = QPushButton("Aplicar datos")
        b.clicked.connect(lambda: self.commit(True))
        hb.addWidget(b)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)
        for sb in self.findChildren(QDoubleSpinBox):
            sb.setMinimumWidth(90)
        self.tabs.currentChanged.connect(lambda *_: self.compute(quiet=True))
        self.refresh()

    @property
    def project(self):
        return self.main.project

    # ------------------------------------------------------------ tormenta
    def _storm_tab(self):
        w = QWidget()
        h = QHBoxLayout(w)
        left = QWidget()
        lv = QVBoxLayout(left)
        f = QFormLayout()
        self.cbStorm = QComboBox()
        for k, t in HY.STORM_METHODS.items():
            self.cbStorm.addItem(t, k)
        self.cbStorm.currentIndexChanged.connect(self._storm_changed)
        f.addRow("Método:", self.cbStorm)
        lv.addLayout(f)
        self.stStorm = QStackedWidget()
        # tabla
        pg = QWidget()
        pv = QVBoxLayout(pg)
        pv.setContentsMargins(0, 0, 0, 0)
        self.tblRain = StaElevTable(("Fin del intervalo (h)", "Lluvia del intervalo"))
        pv.addWidget(self.tblRain)
        pv.addWidget(QLabel("<i>Pegue desde Excel con Ctrl+V. Ejemplo: 1 | 5 significa 5 de "
                            "lluvia entre la hora 0 y la 1.</i>"))
        self.stStorm.addWidget(pg)
        # SCS tipo II
        pg = QWidget()
        pf = QFormLayout(pg)
        self.spTotal = spin(80, 0, 1e4, 2)
        pf.addRow("Lluvia total:", self.spTotal)
        self.spSDur = spin(24, 0.5, 240, 2)
        self.spSDur.setSuffix(" h")
        pf.addRow("Duración:", self.spSDur)
        lb = QLabel("<i>Distribución acumulada SCS tipo II (TR-55), la más usada para "
                    "tormentas convectivas: concentra casi la mitad de la lluvia en la hora "
                    "central. Con otra duración, la curva se escala en el tiempo.</i>")
        lb.setWordWrap(True)
        pf.addRow(lb)
        self.stStorm.addWidget(pg)
        # IDF
        pg = QWidget()
        pf = QFormLayout(pg)
        self.spA = spin(1000, 0.001, 1e7, 3)
        pf.addRow("a:", self.spA)
        self.spB = spin(10, 0, 1e4, 3)
        pf.addRow("b (min):", self.spB)
        self.spC = spin(0.75, 0.01, 3, 4, 0.05)
        pf.addRow("c:", self.spC)
        self.spIDur = spin(6, 0.25, 240, 2)
        self.spIDur.setSuffix(" h")
        pf.addRow("Duración de la tormenta:", self.spIDur)
        self.spBlock = spin(10, 1, 720, 1)
        self.spBlock.setSuffix(" min")
        pf.addRow("Largo de cada bloque:", self.spBlock)
        self.spPeak = spin(0.5, 0, 1, 2, 0.05)
        pf.addRow("Posición del bloque mayor (0–1):", self.spPeak)
        lb = QLabel("<i>Curva IDF de su estación para el período de retorno elegido: "
                    "i = a / (d + b)<sup>c</sup>, con i en mm/h (in/h) y d en minutos. Los "
                    "bloques se ordenan alternados alrededor del mayor.</i>")
        lb.setWordWrap(True)
        pf.addRow(lb)
        self.stStorm.addWidget(pg)
        lv.addWidget(self.stStorm, 1)
        b = QPushButton("Graficar tormenta")
        b.clicked.connect(self.draw_storm)
        lv.addWidget(b)
        h.addWidget(left, 2)
        self.plotS = PlotWidget()
        h.addWidget(self.plotS, 3)
        return w

    def _storm_changed(self, *_):
        self.stStorm.setCurrentIndex(list(HY.STORM_METHODS).index(self.cbStorm.currentData()))
        if not self._loading:
            self.draw_storm()

    # ----------------------------------------------------------- subcuencas
    def _basin_tab(self):
        w = QWidget()
        h = QHBoxLayout(w)
        split = QSplitter(Qt.Orientation.Horizontal)
        h.addWidget(split)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel("Subcuencas:"))
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(self.on_select)
        lv.addWidget(self.lst, 1)
        g = QGridLayout()
        for i, (t, fn) in enumerate((("Nueva", self.new_basin), ("Eliminar", self.del_basin),
                                     ("Duplicar", self.dup_basin))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        lv.addLayout(g)
        split.addWidget(left)

        mid = QWidget()
        mv = QVBoxLayout(mid)
        gb = QGroupBox("Cuenca")
        f = QGridLayout(gb)
        f.addWidget(QLabel("Nombre:"), 0, 0)
        self.edName = QLineEdit()
        f.addWidget(self.edName, 0, 1, 1, 3)
        self.lblArea = QLabel("Área:")
        f.addWidget(self.lblArea, 1, 0)
        self.spArea = spin(10, 0.0001, 1e6, 4)
        f.addWidget(self.spArea, 1, 1)
        f.addWidget(QLabel("Impermeable (%):"), 1, 2)
        self.spImp = spin(0, 0, 100, 1)
        f.addWidget(self.spImp, 1, 3)
        f.addWidget(QLabel("Tiempo de concentración:"), 2, 0)
        self.spTc = spin(2, 0.01, 500, 3, 0.1)
        self.spTc.setSuffix(" h")
        f.addWidget(self.spTc, 2, 1)
        self.btnTc = QPushButton("Estimar Tc...")
        self.btnTc.clicked.connect(self.estimate_tc)
        f.addWidget(self.btnTc, 2, 2, 1, 2)
        mv.addWidget(gb)

        gb = QGroupBox("Pérdidas (infiltración)")
        gl = QVBoxLayout(gb)
        self.cbLoss = QComboBox()
        for k, t in HY.LOSS_METHODS.items():
            self.cbLoss.addItem(t, k)
        self.cbLoss.currentIndexChanged.connect(
            lambda i: self.stLoss.setCurrentIndex(i))
        gl.addWidget(self.cbLoss)
        self.stLoss = QStackedWidget()
        pg = QWidget()
        pf = QFormLayout(pg)
        self.spCN = spin(75, 30, 100, 1)
        pf.addRow("Número de curva CN:", self.spCN)
        self.spLam = spin(0.2, 0.0, 0.3, 3, 0.05)
        pf.addRow("λ (Ia = λ·S):", self.spLam)
        self.stLoss.addWidget(pg)
        pg = QWidget()
        pf = QFormLayout(pg)
        self.cbSoil = QComboBox()
        self.cbSoil.addItem("(valores propios)", None)
        for k in HY.GA_SOILS:
            self.cbSoil.addItem(k, k)
        self.cbSoil.currentIndexChanged.connect(self._soil_changed)
        pf.addRow("Textura (Rawls et al., 1983):", self.cbSoil)
        self.spKs = spin(3.4, 0.001, 1e4, 3)
        pf.addRow("Conductividad Ks (/h):", self.spKs)
        self.spPsi = spin(88.9, 0.1, 1e5, 1)
        pf.addRow("Succión en el frente ψ:", self.spPsi)
        self.spDth = spin(0.3, 0.001, 0.6, 3, 0.02)
        pf.addRow("Déficit de humedad Δθ:", self.spDth)
        self.stLoss.addWidget(pg)
        pg = QWidget()
        pf = QFormLayout(pg)
        self.spIa = spin(10, 0, 1e4, 2)
        pf.addRow("Pérdida inicial:", self.spIa)
        self.spRate = spin(2, 0, 1e4, 3)
        pf.addRow("Tasa constante (/h):", self.spRate)
        self.stLoss.addWidget(pg)
        gl.addWidget(self.stLoss)
        mv.addWidget(gb)

        gb = QGroupBox("Caudal base")
        f = QGridLayout(gb)
        self.cbBase = QComboBox()
        for k, t in HY.BASE_METHODS.items():
            self.cbBase.addItem(t, k)
        f.addWidget(self.cbBase, 0, 0, 1, 2)
        self.lblQ0 = QLabel("Q inicial:")
        f.addWidget(self.lblQ0, 1, 0)
        self.spQ0 = spin(0, 0, 1e6, 3)
        f.addWidget(self.spQ0, 1, 1)
        f.addWidget(QLabel("Constante de recesión k (por día):"), 2, 0)
        self.spK = spin(0.9, 0.01, 1, 3, 0.05)
        f.addWidget(self.spK, 2, 1)
        mv.addWidget(gb)

        gb = QGroupBox("Dónde entra el agua al río")
        f = QGridLayout(gb)
        self.cbTarget = QComboBox()
        self.cbTarget.addItem("No conectar", "none")
        self.cbTarget.addItem("Aguas arriba del tramo (condición de borde)", "up")
        self.cbTarget.addItem("Caudal lateral en una RS", "lateral")
        self.cbTarget.currentIndexChanged.connect(self._target_changed)
        f.addWidget(self.cbTarget, 0, 0, 1, 2)
        f.addWidget(QLabel("Tramo:"), 1, 0)
        self.cbReach = QComboBox()
        f.addWidget(self.cbReach, 1, 1)
        f.addWidget(QLabel("RS:"), 2, 0)
        self.cbRS = QComboBox()
        f.addWidget(self.cbRS, 2, 1)
        self.cbReach.currentIndexChanged.connect(self._fill_rs)
        mv.addWidget(gb)
        mv.addStretch(1)
        split.addWidget(mid)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.plotB = PlotWidget()
        rv.addWidget(self.plotB, 1)
        self.lblRes = QLabel()
        self.lblRes.setWordWrap(True)
        rv.addWidget(self.lblRes)
        split.addWidget(right)
        split.setSizes([200, 430, 560])
        return w

    def _soil_changed(self, *_):
        k = self.cbSoil.currentData()
        if self._loading or not k:
            return
        ks, psi, por = HY.GA_SOILS[k]
        f = 1.0 if self.project.units == "SI" else 1.0 / HY.MM_PER_IN
        self.spKs.setValue(ks * f)
        self.spPsi.setValue(psi * f)
        self.spDth.setValue(round(0.6 * por, 3))     # suelo con humedad media

    def _target_changed(self, *_):
        k = self.cbTarget.currentData()
        self.cbReach.setEnabled(k != "none")
        self.cbRS.setEnabled(k == "lateral")

    def _fill_rs(self, *_):
        keep = self.cbRS.currentData()
        self.cbRS.clear()
        r = self.project.reach_by_key(self.cbReach.currentData())
        if r:
            r.sort()
            for x in r.xs:
                self.cbRS.addItem(x.rs_label(), x.rs)
        if keep is not None:
            i = self.cbRS.findData(keep)
            if i >= 0:
                self.cbRS.setCurrentIndex(i)

    def estimate_tc(self):
        d = TcDialog(self)
        if d.exec():
            self.spTc.setValue(round(d.value(), 3))

    # ------------------------------------------------------------ cargar
    def refresh(self):
        self._loading = True
        p = self.project
        self.H = copy.deepcopy(p.hydrology)
        H = self.H
        dl, da, dq = _u(p)
        self.spDt.setValue(float(H.get("dt_min", 10)))
        self.spDur.setValue(float(H.get("duration_h", 24)))
        s = H["storm"]
        self.cbStorm.setCurrentIndex(max(self.cbStorm.findData(s.get("method", "scs2")), 0))
        self.stStorm.setCurrentIndex(self.cbStorm.currentIndex())
        self.tblRain.set_rows(s.get("table") or [])
        self.spTotal.setValue(float(s.get("total", 80)))
        self.spTotal.setSuffix(" " + dl)
        self.spSDur.setValue(float(s.get("duration_h", 24)))
        self.spIDur.setValue(float(s.get("duration_h", 6)))
        self.spA.setValue(float(s.get("a", 1000)))
        self.spB.setValue(float(s.get("b", 10)))
        self.spC.setValue(float(s.get("c", 0.75)))
        self.spBlock.setValue(float(s.get("block_min", 10)))
        self.spPeak.setValue(float(s.get("peak", 0.5)))
        self.lblArea.setText("Área (%s):" % da)
        for sb in (self.spIa, self.spPsi):
            sb.setSuffix(" " + dl)
        for sb in (self.spKs, self.spRate):
            sb.setSuffix(" " + dl)
        self.lblQ0.setText("Q inicial (%s):" % dq)
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in p.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.blockSignals(False)
        self._fill_rs()
        self.cur = None
        self.lst.blockSignals(True)
        self.lst.clear()
        for b in H["basins"]:
            self.lst.addItem(b["name"])
        self.lst.blockSignals(False)
        self._loading = False
        if H["basins"]:
            self.lst.setCurrentRow(0)
            self.on_select(0)
        else:
            self.load_basin(None)
        self.draw_storm()

    def on_select(self, row):
        if self._loading:
            return
        self.read_basin()
        self.load_basin(self.H["basins"][row] if 0 <= row < len(self.H["basins"]) else None)
        self.compute(quiet=True)

    def load_basin(self, b):
        self._loading = True
        self.cur = b
        for wdg in (self.edName, self.spArea, self.spImp, self.spTc, self.btnTc, self.cbLoss,
                    self.stLoss, self.cbBase, self.spQ0, self.spK, self.cbTarget,
                    self.cbReach, self.cbRS):
            wdg.setEnabled(b is not None)
        if b is None:
            self._loading = False
            return
        self.edName.setText(b["name"])
        self.spArea.setValue(float(b["area"]))
        self.spImp.setValue(float(b.get("impervious", 0)))
        self.spTc.setValue(float(b.get("tc_h", 2)))
        L = b["loss"]
        self.cbLoss.setCurrentIndex(max(self.cbLoss.findData(L.get("method", "scs")), 0))
        self.stLoss.setCurrentIndex(self.cbLoss.currentIndex())
        self.spCN.setValue(float(L.get("cn", 75)))
        self.spLam.setValue(float(L.get("lambda", 0.2)))
        self.cbSoil.setCurrentIndex(max(self.cbSoil.findData(L.get("soil")), 0))
        self.spKs.setValue(float(L.get("ks", 3.4)))
        self.spPsi.setValue(float(L.get("psi", 88.9)))
        self.spDth.setValue(float(L.get("dtheta", 0.3)))
        self.spIa.setValue(float(L.get("ia", 10)))
        self.spRate.setValue(float(L.get("rate", 2)))
        B = b["base"]
        self.cbBase.setCurrentIndex(max(self.cbBase.findData(B.get("method", "none")), 0))
        self.spQ0.setValue(float(B.get("q0", 0)))
        self.spK.setValue(float(B.get("k", 0.9)))
        T = b.get("target") or {}
        self.cbTarget.setCurrentIndex(max(self.cbTarget.findData(T.get("kind", "none")), 0))
        if T.get("reach"):
            i = self.cbReach.findData(T["reach"])
            if i >= 0:
                self.cbReach.setCurrentIndex(i)
        self._fill_rs()
        if T.get("rs") is not None:
            i = self.cbRS.findData(float(T["rs"]))
            if i >= 0:
                self.cbRS.setCurrentIndex(i)
        self._target_changed()
        self._loading = False

    # ------------------------------------------------------------ leer
    def read_storm(self):
        s = self.H["storm"]
        m = self.cbStorm.currentData()
        s["method"] = m
        s["table"] = self.tblRain.get_rows()
        s["total"] = self.spTotal.value()
        s["duration_h"] = self.spSDur.value() if m == "scs2" else self.spIDur.value()
        s.update(a=self.spA.value(), b=self.spB.value(), c=self.spC.value(),
                 block_min=self.spBlock.value(), peak=self.spPeak.value())
        if m == "table" and not s["table"]:
            raise ValueError("Escriba la tabla de lluvia (fin del intervalo y lluvia).")
        self.H["dt_min"] = self.spDt.value()
        self.H["duration_h"] = self.spDur.value()

    def read_basin(self):
        b = self.cur
        if b is None or self._loading:
            return
        b["name"] = self.edName.text().strip() or b["name"]
        b["area"] = self.spArea.value()
        b["impervious"] = self.spImp.value()
        b["tc_h"] = self.spTc.value()
        b["loss"] = {"method": self.cbLoss.currentData(), "cn": self.spCN.value(),
                     "lambda": self.spLam.value(), "soil": self.cbSoil.currentData(),
                     "ks": self.spKs.value(), "psi": self.spPsi.value(),
                     "dtheta": self.spDth.value(), "ia": self.spIa.value(),
                     "rate": self.spRate.value()}
        b["base"] = {"method": self.cbBase.currentData(), "q0": self.spQ0.value(),
                     "k": self.spK.value()}
        kind = self.cbTarget.currentData()
        b["target"] = {"kind": kind,
                       "reach": self.cbReach.currentData() if kind != "none" else None,
                       "rs": self.cbRS.currentData() if kind == "lateral" else None}
        row = self.H["basins"].index(b)
        it = self.lst.item(row)
        if it is not None and it.text() != b["name"]:
            it.setText(b["name"])

    def commit(self, explicit=False):
        try:
            self.read_storm()
            self.read_basin()
        except ValueError as e:
            warn(self, str(e))
            return False
        names = [b["name"] for b in self.H["basins"]]
        if len(set(names)) != len(names):
            warn(self, "Dos subcuencas tienen el mismo nombre.")
            return False
        if self.H != self.project.hydrology:
            self.project.hydrology = copy.deepcopy(self.H)
            self.project.modified = True
        if explicit:
            self.main.update_info()
        return True

    # ---------------------------------------------------------- acciones
    def new_basin(self):
        self.read_basin()
        n = len(self.H["basins"]) + 1
        names = {b["name"] for b in self.H["basins"]}
        while "Subcuenca %d" % n in names:
            n += 1
        b = HY.default_basin("Subcuenca %d" % n)
        if self.project.units == "US":
            b["area"] = 4.0
        if self.project.reaches:
            b["target"] = {"kind": "up" if not self.H["basins"] else "lateral",
                           "reach": self.project.reaches[0].key,
                           "rs": self.project.reaches[0].xs[len(self.project.reaches[0].xs)
                                                           // 2].rs
                           if self.project.reaches[0].xs else None}
        self.H["basins"].append(b)
        self.lst.addItem(b["name"])
        self.lst.setCurrentRow(len(self.H["basins"]) - 1)

    def dup_basin(self):
        if self.cur is None:
            return
        self.read_basin()
        b = copy.deepcopy(self.cur)
        b["name"] += " (copia)"
        self.H["basins"].append(b)
        self.lst.addItem(b["name"])
        self.lst.setCurrentRow(len(self.H["basins"]) - 1)

    def del_basin(self):
        if self.cur is None:
            return
        row = self.H["basins"].index(self.cur)
        self.cur = None
        del self.H["basins"][row]
        self.lst.blockSignals(True)
        self.lst.takeItem(row)
        self.lst.blockSignals(False)
        r = min(row, len(self.H["basins"]) - 1)
        if r >= 0:
            self.lst.setCurrentRow(r)
            self.load_basin(self.H["basins"][r])
        else:
            self.load_basin(None)

    def compute(self, *_, quiet=False):
        try:
            self.read_storm()
            self.read_basin()
        except ValueError as e:
            if not quiet:
                warn(self, str(e))
            return None
        self.draw_storm()
        if self.cur is None:
            return None
        try:
            res = HY.basin_hydrograph(self.cur, self.H, self.project.units)
        except ValueError as e:
            if not quiet:
                warn(self, str(e))
            return None
        self.draw_basin(res)
        return res

    def send(self):
        if not self.commit(False):
            return
        if not any((b.get("target") or {}).get("kind", "none") != "none"
                   for b in self.project.hydrology["basins"]):
            warn(self, "Ninguna subcuenca está conectada al río: elija “Aguas arriba del "
                       "tramo” o “Caudal lateral” en “Dónde entra el agua al río”.")
            return
        try:
            msgs = HY.apply_to_unsteady(self.project)
        except ValueError as e:
            warn(self, str(e))
            return
        self.project.modified = True
        self.flowChanged.emit()
        self.main.update_info()
        info(self, "Hidrogramas enviados a los datos de flujo no permanente:\n\n" +
             "\n".join(msgs) + "\n\nRevise en Editar → Datos de flujo no permanente y "
             "calcule con F6.")

    # ---------------------------------------------------------- gráficos
    def draw_storm(self):
        if not self.plotS.ok or self.H is None:
            return
        ax = self.plotS.new_axes()
        dl = _u(self.project)[0]
        try:
            self.read_storm()
            dt = self.H["dt_min"] / 60.0
            n = int(np.ceil(self.H["duration_h"] / dt - 1e-9))
            rain = HY.hyetograph(self.H["storm"], dt, n, self.project.units)
        except (ValueError, KeyError) as e:
            ax.text(0.5, 0.5, str(e), ha="center", transform=ax.transAxes)
            self.plotS.draw()
            return
        if self.project.units == "US":
            rain = rain / HY.MM_PER_IN
        t = np.arange(n) * dt
        ax.bar(t, rain / dt, width=dt, align="edge", color=C_RAIN, alpha=0.85,
               label="Intensidad (%s/h)" % dl)
        wet = np.nonzero(rain > 0)[0]
        if len(wet):                       # acotar el eje a la tormenta
            ax.set_xlim(0, min(n * dt, (wet[-1] + 1) * dt * 1.15 + dt))
        ax.set_xlabel("Tiempo (h)")
        ax.set_ylabel("Intensidad (%s/h)" % dl)
        ax2 = ax.twinx()
        ax2.plot(np.arange(n + 1) * dt, np.concatenate([[0], np.cumsum(rain)]), color="#c62828",
                 lw=1.6, label="Acumulada (%s)" % dl)
        ax2.set_ylabel("Lluvia acumulada (%s)" % dl)
        ax2.spines["top"].set_visible(False)
        style_axes(ax, "Tormenta", "total %.1f %s, máx. %.1f %s/h"
                   % (rain.sum(), dl, (rain / dt).max() if len(rain) else 0, dl))
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="center right", fontsize=8, frameon=False)
        self.plotS.draw()

    def draw_basin(self, res):
        if not self.plotB.ok:
            return
        dl, da, dq = _u(self.project)
        fig = self.plotB.figure
        fig.clear()
        gs = fig.add_gridspec(2, 1, height_ratios=[1, 2.6], hspace=0.08)
        a1 = fig.add_subplot(gs[0])
        a2 = fig.add_subplot(gs[1], sharex=a1)
        t = res["t_h"]
        dt = res["dt_h"]
        tb = t[:-1]
        a1.bar(tb, res["rain"], width=dt, align="edge", color=C_LOSS, label="Pérdidas")
        a1.bar(tb, res["excess"], width=dt, align="edge", color=C_RAIN, label="Lluvia efectiva")
        a1.invert_yaxis()
        a1.set_ylabel("Lluvia (%s)" % dl)
        a1.tick_params(labelbottom=False)
        style_axes(a1, self.cur["name"], "%s, Δt = %g min"
                   % (HY.LOSS_METHODS[self.cur["loss"]["method"]], self.H["dt_min"]))
        a1.legend(loc="lower right", fontsize=7, frameon=False)
        a2.fill_between(t, 0, res["q_base"], color=C_QB, alpha=0.35, lw=0, label="Caudal base")
        a2.plot(t, res["q"], color=C_Q, lw=2.0, label="Caudal total")
        a2.plot([res["t_peak"]], [res["q_peak"]], "o", color="#c62828", ms=5)
        a2.annotate("Qmáx %.2f %s\n%.2f h" % (res["q_peak"], dq, res["t_peak"]),
                    (res["t_peak"], res["q_peak"]), xytext=(8, -4), textcoords="offset points",
                    fontsize=8, va="top")
        a2.set_xlabel("Tiempo (h)")
        a2.set_ylabel("Caudal (%s)" % dq)
        a2.set_ylim(bottom=0)
        style_axes(a2)
        style_legend(a2, "upper right")
        self.plotB.ax = a2
        self.plotB.draw()
        vol = res["volume"]
        vu = "m³" if self.project.units == "SI" else "ft³"
        self.lblRes.setText(
            "<b>Lluvia</b> %.1f %s &nbsp; <b>Pérdidas</b> %.1f %s &nbsp; <b>Efectiva</b> %.1f "
            "%s (%.0f %%) &nbsp; <b>Qmáx</b> %.2f %s a las %.2f h &nbsp; <b>Volumen directo</b> "
            "%.4g %s%s"
            % (res["P"], dl, res["loss"], dl, res["Pe"], dl,
               100 * res["Pe"] / res["P"] if res["P"] > 0 else 0, res["q_peak"], dq,
               res["t_peak"], vol, vu,
               "<br><font color='#c62828'>Parte de la escorrentía sale después del final: "
               "alargue los hidrogramas.</font>" if res["volume_beyond"] > 0.02 * max(
                   res["Pe"] * 1.0, 1e-9) * 1e3 * max(self.cur["area"], 1e-9) else ""))

    def closeEvent(self, ev):
        if not self.commit(False):
            ev.ignore()
            return
        super().closeEvent(ev)
