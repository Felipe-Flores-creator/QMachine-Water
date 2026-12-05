# -*- coding: utf-8 -*-
"""Ventanas de flujo no permanente: datos (condiciones de borde, caudales
laterales, opciones), cálculo e hidrogramas / animación de resultados."""
import copy
import csv

import numpy as np
from qgis.PyQt.QtCore import Qt, pyqtSignal, QTimer
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit, QPushButton,
    QComboBox, QTabWidget, QWidget, QTableWidget, QHeaderView, QGroupBox, QSpinBox,
    QPlainTextEdit, QProgressBar, QApplication, QCheckBox, QSlider, QFileDialog,
    QDoubleSpinBox, QAbstractItemView)

from ..engine.unsteady import UBC_LABELS, UBC_ALLOWED, time_label
from ..engine import debris as DEB
from .common import (PlotWidget, spin, item, warn, icon, parse_float, style_axes,
                     style_legend, gradient_fill, C_GROUND, C_GROUND_FILL, C_GROUND_DARK,
                     C_WS, C_WATER, C_WATER_DEEP, C_TEXT)

TABLE_HEADERS = {
    "flow_hydrograph": ("Tiempo (h)", "Caudal ({q})"),
    "stage_hydrograph": ("Tiempo (h)", "Nivel ({l})"),
    "rating": ("Caudal ({q})", "Nivel ({l})"),
    "lateral": ("Tiempo (h)", "Caudal ({q})"),
}


def _units(project):
    return ("m³/s", "m") if project.units == "SI" else ("cfs", "ft")


# =========================================================================
#  Editor de tablas (hidrogramas / curva de descarga)
# =========================================================================
class TableDialog(QDialog):
    """Tabla de dos columnas con pegado desde Excel (Ctrl+V) y gráfico."""

    def __init__(self, parent, title, kind, rows, project, note=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 520)
        self.kind = kind
        q, l = _units(project)
        heads = tuple(h.format(q=q, l=l) for h in TABLE_HEADERS[kind])
        v = QHBoxLayout(self)
        left = QVBoxLayout()
        lb = QLabel("Escriba los valores o péguelos desde Excel (Ctrl+V)." +
                    ("<br>" + note if note else ""))
        lb.setWordWrap(True)
        left.addWidget(lb)
        from .geometry_editor import StaElevTable
        self.tbl = StaElevTable(heads)
        self.tbl.set_rows(rows or [])
        left.addWidget(self.tbl, 1)
        g = QGridLayout()
        for i, (t, fn) in enumerate((("Insertar fila", lambda: self.tbl.insert_row()),
                                     ("Borrar filas", lambda: self.tbl.delete_rows()),
                                     ("Agregar 10", lambda: self.tbl.setRowCount(
                                         self.tbl.rowCount() + 10)),
                                     ("Graficar", self.preview))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        left.addLayout(g)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Aceptar")
        b.setDefault(True)
        b.clicked.connect(self.accept_rows)
        hb.addWidget(b)
        b = QPushButton("Cancelar")
        b.clicked.connect(self.reject)
        hb.addWidget(b)
        left.addLayout(hb)
        v.addLayout(left, 2)
        self.plot = PlotWidget(toolbar=False)
        self.plot.setMinimumWidth(380)
        v.addWidget(self.plot, 3)
        self.heads = heads
        self.rows = rows or []
        self.preview()

    def _read(self):
        rows = self.tbl.get_rows()
        if self.kind != "rating":
            rows.sort(key=lambda r: r[0])
            if any(b[0] == a[0] for a, b in zip(rows[:-1], rows[1:])):
                raise ValueError("Hay tiempos repetidos.")
        return rows

    def preview(self):
        try:
            rows = self._read()
        except ValueError as e:
            warn(self, str(e))
            return
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        if rows:
            a = np.asarray(rows, dtype=float)
            if self.kind == "rating":
                o = np.argsort(a[:, 0])
                ax.plot(a[o, 0], a[o, 1], "o-", color=C_WS, lw=1.8, ms=4)
            else:
                ax.plot(a[:, 0], a[:, 1], "o-", color=C_WS, lw=1.8, ms=4)
                ax.fill_between(a[:, 0], a[:, 1], min(0, a[:, 1].min()), color=C_WATER,
                                alpha=0.25)
        ax.set_xlabel(self.heads[0])
        ax.set_ylabel(self.heads[1])
        style_axes(ax, self.windowTitle())
        self.plot.draw()

    def accept_rows(self):
        try:
            rows = self._read()
        except ValueError as e:
            warn(self, str(e))
            return
        if not rows:
            warn(self, "La tabla está vacía.")
            return
        if self.kind == "rating" and len(rows) < 2:
            warn(self, "La curva de descarga necesita al menos 2 puntos.")
            return
        self.rows = rows
        self.accept()


# =========================================================================
#  Datos de flujo no permanente
# =========================================================================
class UnsteadyFlowEditor(QDialog):
    flowChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Datos de Flujo No Permanente")
        self.resize(980, 560)
        v = QVBoxLayout(self)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Título:"))
        self.edTitle = QLineEdit()
        hb.addWidget(self.edTitle, 1)
        v.addLayout(hb)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)

        # --- condiciones de borde
        w = QWidget()
        lv = QVBoxLayout(w)
        lb = QLabel("Una fila por cada extremo libre de un tramo. Los extremos conectados a "
                    "una unión no necesitan condición (allí el nivel es común y el caudal se "
                    "conserva).")
        lb.setWordWrap(True)
        lv.addWidget(lb)
        self.tblBC = QTableWidget(0, 5)
        self.tblBC.setHorizontalHeaderLabels(["Tramo", "Extremo", "Tipo de condición",
                                              "Datos", "Resumen"])
        hh = self.tblBC.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tblBC.verticalHeader().setDefaultSectionSize(28)
        self.tblBC.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        lv.addWidget(self.tblBC, 1)
        self.tabs.addTab(w, "Condiciones de borde")

        # --- caudales laterales
        w = QWidget()
        lv = QVBoxLayout(w)
        lb = QLabel("Hidrogramas que entran al río en una sección (afluentes no modelados, "
                    "descargas, quebradas). El caudal entra en el tramo que contiene la RS "
                    "indicada.")
        lb.setWordWrap(True)
        lv.addWidget(lb)
        self.tblLat = QTableWidget(0, 4)
        self.tblLat.setHorizontalHeaderLabels(["Tramo", "RS", "Hidrograma", "Resumen"])
        hh = self.tblLat.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tblLat.verticalHeader().setDefaultSectionSize(28)
        lv.addWidget(self.tblLat, 1)
        hb = QHBoxLayout()
        b = QPushButton("Agregar caudal lateral")
        b.clicked.connect(lambda: self._lat_row(None))
        hb.addWidget(b)
        b = QPushButton("Quitar seleccionado")
        b.clicked.connect(self._lat_del)
        hb.addWidget(b)
        hb.addStretch(1)
        lv.addLayout(hb)
        self.tabs.addTab(w, "Caudales laterales")

        # --- opciones
        w = QWidget()
        g = QGridLayout(w)
        r = 0
        g.addWidget(QLabel("Duración de la simulación (h):"), r, 0)
        self.spDur = spin(24, 0.01, 1e5, 2)
        g.addWidget(self.spDur, r, 1)
        r += 1
        g.addWidget(QLabel("Δt máximo de cálculo (s):"), r, 0)
        self.spDt = spin(60, 0.1, 86400, 1)
        g.addWidget(self.spDt, r, 1)
        g.addWidget(QLabel("<i>QMachine-Water lo reduce solo cuando el agua va rápida (Courant "
                           "≤ 0,9) o en un paso difícil.</i>"), r, 2)
        r += 1
        g.addWidget(QLabel("Intervalo de resultados (min):"), r, 0)
        self.spOut = spin(15, 0.1, 1e5, 1)
        g.addWidget(self.spOut, r, 1)
        g.addWidget(QLabel("<i>Hidrogramas y animación.</i>"), r, 2)
        r += 1
        g.addWidget(QLabel("Intervalo de instantes para mapas (min):"), r, 0)
        self.spMap = spin(60, 1, 1e5, 1)
        g.addWidget(self.spMap, r, 1)
        g.addWidget(QLabel("<i>Cada instante aparece como un perfil en gráficos, tablas y "
                           "RAS Mapper (máx. 48).</i>"), r, 2)
        r += 1
        g.addWidget(QLabel("Ponderación temporal θ (0,5–1):"), r, 0)
        self.spTheta = spin(1.0, 0.5, 1.0, 2, 0.05)
        g.addWidget(self.spTheta, r, 1)
        g.addWidget(QLabel("<i>1,0 = más robusto (recomendado, como HEC-RAS).</i>"), r, 2)
        r += 1
        g.addWidget(QLabel("Pasos de calentamiento:"), r, 0)
        self.spWarm = QSpinBox()
        self.spWarm.setRange(0, 1000)
        g.addWidget(self.spWarm, r, 1)
        g.addWidget(QLabel("<i>Con las condiciones de t = 0 fijas, para asentar la "
                           "condición inicial.</i>"), r, 2)
        r += 1
        gb = QGroupBox("Caudal inicial por tramo (opcional)")
        gl = QVBoxLayout(gb)
        lb = QLabel("La condición inicial es un cálculo de flujo permanente con los caudales "
                    "de t = 0. Deje vacío para usarlos automáticamente; escriba un valor si un "
                    "tramo empieza casi seco o tiene un nivel impuesto aguas arriba.")
        lb.setWordWrap(True)
        gl.addWidget(lb)
        self.tblQ0 = QTableWidget(0, 2)
        self.tblQ0.setHorizontalHeaderLabels(["Tramo", "Caudal inicial"])
        self.tblQ0.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tblQ0.verticalHeader().setDefaultSectionSize(22)
        gl.addWidget(self.tblQ0)
        g.addWidget(gb, r, 0, 1, 3)
        g.setRowStretch(r, 1)
        g.setColumnStretch(2, 1)
        self.tabs.addTab(w, "Opciones de cálculo")
        self._build_fluid_tab()

        hb = QHBoxLayout()
        self.btnApply = QPushButton("Aplicar datos")
        self.btnApply.setDefault(True)
        self.btnApply.clicked.connect(lambda: self.apply(True))
        hb.addWidget(self.btnApply)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)
        self.refresh()

    # ------------------------------------------------------- tipo de fluido
    def _build_fluid_tab(self):
        w = QWidget()
        g = QGridLayout(w)
        r = 0
        g.addWidget(QLabel("Fluido:"), r, 0)
        self.cbFluid = QComboBox()
        for k, t in DEB.RHEOLOGIES.items():
            self.cbFluid.addItem(t, k)
        g.addWidget(self.cbFluid, r, 1, 1, 2)
        r += 1
        self.lblFluid = QLabel()
        self.lblFluid.setWordWrap(True)
        g.addWidget(self.lblFluid, r, 0, 1, 3)
        r += 1
        # Bingham
        self.gbBing = QGroupBox("Barro o flujo hiperconcentrado (Bingham cuadrático)")
        gb = QGridLayout(self.gbBing)
        gb.addWidget(QLabel("Material (O'Brien y Julien, 1988):"), 0, 0)
        self.cbMat = QComboBox()
        for k, m in DEB.MATERIALS.items():
            self.cbMat.addItem(m[0], k)
        gb.addWidget(self.cbMat, 0, 1)
        gb.addWidget(QLabel("Concentración volumétrica Cv:"), 1, 0)
        self.spCv = spin(0.45, 0.01, 0.65, 2, 0.01)
        gb.addWidget(self.spCv, 1, 1)
        gb.addWidget(QLabel("Tensión de fluencia τy (Pa):"), 2, 0)
        self.spTau = spin(500, 0, 1e6, 1, 10)
        gb.addWidget(self.spTau, 2, 1)
        gb.addWidget(QLabel("Viscosidad η (Pa·s):"), 3, 0)
        self.spEta = spin(50, 0, 1e5, 2, 1)
        gb.addWidget(self.spEta, 3, 1)
        gb.addWidget(QLabel("Resistencia laminar K:"), 4, 0)
        self.spK = spin(24, 1, 1e5, 0, 10)
        gb.addWidget(self.spK, 4, 1)
        lb = QLabel("<i>τy y η salen del material y de Cv (elija “Valores propios” para "
                    "escribirlos). K = 24 en cauces lisos; hasta 2000 o más con vegetación. "
                    "El n de Manning de los transectos sigue aplicándose (término turbulento).</i>")
        lb.setWordWrap(True)
        gb.addWidget(lb, 5, 0, 1, 2)
        g.addWidget(self.gbBing, r, 0, 1, 3)
        r += 1
        # Voellmy
        self.gbVoel = QGroupBox("Detritos granulares (Voellmy)")
        gv = QGridLayout(self.gbVoel)
        gv.addWidget(QLabel("Fricción μ:"), 0, 0)
        self.spMu = spin(0.10, 0.0, 1.0, 3, 0.01)
        gv.addWidget(self.spMu, 0, 1)
        gv.addWidget(QLabel("Turbulencia ξ (m/s²):"), 1, 0)
        self.spXi = spin(500, 1, 1e5, 0, 50)
        gv.addWidget(self.spXi, 1, 1)
        gv.addWidget(QLabel("Concentración Cv (para la densidad):"), 2, 0)
        self.spCvV = spin(0.50, 0.0, 0.65, 2, 0.01)
        gv.addWidget(self.spCvV, 2, 1)
        lb = QLabel("<i>Valores usuales para flujos de detritos: μ = 0,05 a 0,20 y ξ = 200 a "
                    "1000 m/s². La masa se detiene donde la pendiente es menor que μ. Ajústelos "
                    "con un evento conocido (alcance y espesor del depósito).</i>")
        lb.setWordWrap(True)
        gv.addWidget(lb, 3, 0, 1, 2)
        g.addWidget(self.gbVoel, r, 0, 1, 3)
        r += 1
        g.addWidget(QLabel("Densidad relativa de los granos:"), r, 0)
        self.spSsF = spin(2.65, 1.5, 3.5, 2, 0.05)
        g.addWidget(self.spSsF, r, 1)
        r += 1
        self.chkBulk = QCheckBox("Los hidrogramas de caudal son de agua: sumar el sedimento "
                                 "(caudal × 1/(1 − Cv))")
        g.addWidget(self.chkBulk, r, 0, 1, 3)
        r += 1
        self.lblRheo = QLabel()
        self.lblRheo.setWordWrap(True)
        g.addWidget(self.lblRheo, r, 0, 1, 3)
        g.setRowStretch(r + 1, 1)
        g.setColumnStretch(2, 1)
        for wd in (self.cbFluid, self.cbMat):
            wd.currentIndexChanged.connect(self._fluid_changed)
        for wd in (self.spCv, self.spTau, self.spEta, self.spK, self.spMu, self.spXi,
                   self.spCvV, self.spSsF):
            wd.valueChanged.connect(self._fluid_changed)
        self.chkBulk.toggled.connect(self._fluid_changed)
        self.tabs.addTab(w, "Tipo de fluido")

    def _fluid_widgets(self):
        return (self.cbFluid, self.cbMat, self.spCv, self.spTau, self.spEta, self.spK,
                self.spMu, self.spXi, self.spCvV, self.spSsF, self.chkBulk)

    def _read_fluid(self):
        t = self.cbFluid.currentData()
        rh = DEB.default_rheology()
        rh.update(type=t, material=self.cbMat.currentData(), tau_y=self.spTau.value(),
                  eta=self.spEta.value(), K=self.spK.value(), mu=self.spMu.value(),
                  xi=self.spXi.value(), ss=self.spSsF.value(), bulk=self.chkBulk.isChecked(),
                  cv=self.spCvV.value() if t == "voellmy" else self.spCv.value())
        return rh

    def _fluid_changed(self, *_):
        t = self.cbFluid.currentData()
        self.gbBing.setVisible(t == "bingham")
        self.gbVoel.setVisible(t == "voellmy")
        self.spSsF.setEnabled(t != "water")
        self.chkBulk.setEnabled(t != "water")
        manual = self.cbMat.currentData() == "manual"
        self.spTau.setEnabled(manual)
        self.spEta.setEnabled(manual)
        self.lblFluid.setText({
            "water": "Agua con la fricción de Manning de los transectos (crecidas, roturas "
                     "de presa).",
            "bingham": "Barro, lodo o flujo hiperconcentrado (Cv 0,20 a 0,55): tiene tensión "
                       "de fluencia y se detiene dejando un depósito cuando la pendiente no "
                       "alcanza a vencerla. Es el modelo de FLO-2D.",
            "voellmy": "Flujo de detritos granular (bloques, gravas y barro): fricción de "
                       "Coulomb μ más una resistencia turbulenta ξ. Es el modelo de RAMMS."}
            .get(t, ""))
        rh = self._read_fluid()
        if t == "bingham" and not manual:
            tau, eta = DEB.material_props(rh["material"], rh["cv"])
            for sp, v in ((self.spTau, tau), (self.spEta, eta)):
                sp.blockSignals(True)
                sp.setValue(v)
                sp.blockSignals(False)
        errs = DEB.validate(rh)
        if errs:
            self.lblRheo.setText("<span style='color:#c62828'>%s</span>" % " ".join(errs))
        elif t == "water":
            self.lblRheo.setText("")
        else:
            self.lblRheo.setText("<b>Resumen:</b> " + DEB.Rheology(rh, self.project.units)
                                 .describe())

    def _fill_fluid(self, rh):
        rh = dict(DEB.default_rheology(), **(rh or {}))
        for wd in self._fluid_widgets():
            wd.blockSignals(True)
        self.cbFluid.setCurrentIndex(max(self.cbFluid.findData(rh["type"]), 0))
        self.cbMat.setCurrentIndex(max(self.cbMat.findData(rh["material"]), 0))
        cv = float(rh.get("cv") or 0.45)
        self.spCv.setValue(cv if rh["type"] != "voellmy" else 0.45)
        self.spCvV.setValue(cv if rh["type"] == "voellmy" else 0.50)
        self.spTau.setValue(float(rh["tau_y"]))
        self.spEta.setValue(float(rh["eta"]))
        self.spK.setValue(float(rh["K"]))
        self.spMu.setValue(float(rh["mu"]))
        self.spXi.setValue(float(rh["xi"]))
        self.spSsF.setValue(float(rh["ss"]))
        self.chkBulk.setChecked(bool(rh.get("bulk", True)))
        for wd in self._fluid_widgets():
            wd.blockSignals(False)
        self._fluid_changed()

    @property
    def project(self):
        return self.main.project

    # ------------------------------------------------------------ load
    def refresh(self):
        p = self.project
        p.sync_unsteady()
        U = p.unsteady
        self.bcs = copy.deepcopy(U["bcs"])
        self.lats = copy.deepcopy(U.get("lateral", []))
        self.edTitle.setText(U.get("title", ""))
        self.spDur.setValue(float(U.get("duration_h", 24)))
        self.spDt.setValue(float(U.get("dt_s", 60)))
        self.spOut.setValue(float(U.get("out_min", 15)))
        self.spMap.setValue(float(U.get("map_min", 60)))
        self.spTheta.setValue(float(U.get("theta", 1.0)))
        self.spWarm.setValue(int(U.get("warmup", 20)))
        self._fill_fluid(U.get("rheology"))
        self._fill_bc()
        self.tblLat.setRowCount(0)
        for lt in self.lats:
            self._lat_row(lt)
        self.tblQ0.setRowCount(len(p.reaches))
        for i, r in enumerate(p.reaches):
            self.tblQ0.setItem(i, 0, item(r.label, False))
            q0 = U.get("initial_q", {}).get(r.key)
            self.tblQ0.setItem(i, 1, item("" if not q0 else "%g" % q0, True, True))

    def _ends(self):
        p = self.project
        out = []
        for r in p.reaches:
            for side in ("up", "dn"):
                j = p.junction_up_of(r.key) if side == "up" else p.junction_down_of(r.key)
                if j is None:
                    out.append((r, side))
        return out

    def _fill_bc(self):
        ends = self._ends()
        self.tblBC.setRowCount(len(ends))
        self._bc_rows = ends
        for i, (r, side) in enumerate(ends):
            self.tblBC.setItem(i, 0, item(r.label, False))
            self.tblBC.setItem(i, 1, item("Aguas arriba" if side == "up" else "Aguas abajo",
                                          False))
            cb = QComboBox()
            for t in UBC_ALLOWED[side]:
                cb.addItem(UBC_LABELS[t], t)
            bc = (self.bcs.get(r.key) or {}).get(side) or {}
            cb.setCurrentIndex(max(cb.findData(bc.get("type")), 0))
            cb.currentIndexChanged.connect(lambda _i, row=i: self._bc_type_changed(row))
            self.tblBC.setCellWidget(i, 2, cb)
            self._bc_data_widget(i)

    def _bc(self, row):
        r, side = self._bc_rows[row]
        return self.bcs.setdefault(r.key, {"up": None, "dn": None}), r, side

    def _bc_type_changed(self, row):
        d, r, side = self._bc(row)
        t = self.tblBC.cellWidget(row, 2).currentData()
        old = d.get(side) or {}
        if old.get("type") != t:
            new = {"type": t}
            if t == "normal":
                new["value"] = 0.001
            elif t in ("flow_hydrograph", "stage_hydrograph"):
                v = 0.0
                if t == "flow_hydrograph":
                    try:
                        v = float(self.project.xs_flows(r, 0)[0 if side == "up" else -1])
                    except (IndexError, ValueError):
                        v = 1.0
                else:
                    xs = r.xs[0 if side == "up" else -1]
                    v = round(xs.ch_min + 1.0, 3)
                new["table"] = [[0.0, v], [self.spDur.value(), v]]
            else:
                new["table"] = []
            d[side] = new
        self._bc_data_widget(row)

    def _bc_data_widget(self, row):
        d, r, side = self._bc(row)
        bc = d.get(side) or {}
        t = bc.get("type") or self.tblBC.cellWidget(row, 2).currentData()
        if t == "normal":
            sp = QDoubleSpinBox()
            sp.setDecimals(6)
            sp.setRange(1e-7, 1.0)
            sp.setSingleStep(0.0005)
            sp.setValue(float(bc.get("value") or 0.001))
            sp.setPrefix("S = ")
            sp.valueChanged.connect(lambda val, row=row: self._set_slope(row, val))
            self.tblBC.setCellWidget(row, 3, sp)
            self.tblBC.setItem(row, 4, item("Pendiente de la línea de energía (m/m) para "
                                            "profundidad normal.", False))
        else:
            b = QPushButton("Editar tabla...")
            b.clicked.connect(lambda _=False, row=row: self._edit_bc_table(row))
            self.tblBC.setCellWidget(row, 3, b)
            self.tblBC.setItem(row, 4, item(self._summary(t, bc.get("table")), False))

    def _summary(self, t, tb):
        q, l = _units(self.project)
        if not tb:
            return "(sin datos)"
        a = np.asarray(tb, dtype=float)
        if t == "rating":
            return "%d puntos: Q %.4g–%.4g %s, nivel %.3f–%.3f %s" % (
                len(a), a[:, 0].min(), a[:, 0].max(), q, a[:, 1].min(), a[:, 1].max(), l)
        u = q if t in ("flow_hydrograph", "lateral") else l
        return "%d puntos, %.4g–%.4g h; mín %.4g, máx %.4g %s" % (
            len(a), a[:, 0].min(), a[:, 0].max(), a[:, 1].min(), a[:, 1].max(), u)

    def _set_slope(self, row, val):
        d, r, side = self._bc(row)
        d[side] = {"type": "normal", "value": float(val)}

    def _edit_bc_table(self, row):
        d, r, side = self._bc(row)
        bc = d.get(side) or {}
        t = bc.get("type") or self.tblBC.cellWidget(row, 2).currentData()
        note = {"flow_hydrograph": "Caudal que entra al río en función del tiempo.",
                "stage_hydrograph": "Nivel del agua (cota) impuesto en función del tiempo.",
                "rating": "Nivel del agua para cada caudal en la última sección (por ejemplo, "
                          "una curva de descarga medida o de una estación fluviométrica)."}[t]
        dlg = TableDialog(self, "%s – %s (%s)" % (UBC_LABELS[t], r.label,
                                                  "aguas arriba" if side == "up"
                                                  else "aguas abajo"),
                          t, bc.get("table") or [], self.project, note)
        if dlg.exec():
            d[side] = {"type": t, "table": dlg.rows}
            self.tblBC.setItem(row, 4, item(self._summary(t, dlg.rows), False))

    # ------------------------------------------------------------ laterales
    def _lat_row(self, lt):
        p = self.project
        if not p.reaches:
            return
        if lt is None:
            r0 = p.reaches[0]
            lt = {"reach": r0.key, "rs": r0.xs[len(r0.xs) // 2].rs if r0.xs else 0.0,
                  "table": [[0.0, 0.0], [self.spDur.value(), 0.0]]}
            self.lats.append(lt)
        i = self.tblLat.rowCount()
        self.tblLat.insertRow(i)
        cb = QComboBox()
        for r in p.reaches:
            cb.addItem(r.label, r.key)
        cb.setCurrentIndex(max(cb.findData(lt["reach"]), 0))
        self.tblLat.setCellWidget(i, 0, cb)
        cbrs = QComboBox()
        self.tblLat.setCellWidget(i, 1, cbrs)

        def fill_rs(_=None, cb=cb, cbrs=cbrs, lt=lt):
            r = p.reach_by_key(cb.currentData())
            cbrs.blockSignals(True)
            cbrs.clear()
            for xs in (r.xs if r else []):
                cbrs.addItem(xs.rs_label(), xs.rs)
            k = cbrs.findData(lt["rs"])
            cbrs.setCurrentIndex(k if k >= 0 else 0)
            cbrs.blockSignals(False)
            lt["reach"] = cb.currentData()
            if cbrs.count():
                lt["rs"] = cbrs.currentData()
        fill_rs()
        cb.currentIndexChanged.connect(fill_rs)
        cbrs.currentIndexChanged.connect(lambda _i, cbrs=cbrs, lt=lt: lt.update(
            rs=cbrs.currentData()))
        b = QPushButton("Editar hidrograma...")
        b.clicked.connect(lambda _=False, lt=lt, i=i: self._edit_lat(lt))
        self.tblLat.setCellWidget(i, 2, b)
        self.tblLat.setItem(i, 3, item(self._summary("lateral", lt.get("table")), False))

    def _lat_index(self, lt):
        for i, x in enumerate(self.lats):
            if x is lt:
                return i
        return -1

    def _edit_lat(self, lt):
        dlg = TableDialog(self, "Caudal lateral – RS %g" % lt["rs"], "lateral",
                          lt.get("table") or [], self.project,
                          "Caudal que entra (positivo) o sale (negativo) del río.")
        if dlg.exec():
            lt["table"] = dlg.rows
            i = self._lat_index(lt)
            if i >= 0:
                self.tblLat.setItem(i, 3, item(self._summary("lateral", dlg.rows), False))

    def _lat_del(self):
        i = self.tblLat.currentRow()
        if 0 <= i < len(self.lats):
            self.tblLat.removeRow(i)
            del self.lats[i]

    # ------------------------------------------------------------ apply
    def apply(self, explicit=False):
        p = self.project
        U = p.unsteady
        q0 = {}
        for i, r in enumerate(p.reaches):
            it = self.tblQ0.item(i, 1)
            try:
                v = parse_float(it.text()) if it else None
            except ValueError:
                warn(self, "Caudal inicial no numérico en el tramo %s." % r.label)
                return False
            if v:
                q0[r.key] = v
        for r, side in self._ends():
            bc = (self.bcs.get(r.key) or {}).get(side) or {}
            if bc.get("type") in ("flow_hydrograph", "stage_hydrograph", "rating") and \
                    not bc.get("table"):
                if explicit:
                    warn(self, "Falta la tabla de la condición de borde de %s (%s)."
                         % (r.label, "aguas arriba" if side == "up" else "aguas abajo"))
                return False
        U["title"] = self.edTitle.text() or "Flujo no permanente 1"
        U["duration_h"] = self.spDur.value()
        U["dt_s"] = self.spDt.value()
        U["out_min"] = self.spOut.value()
        U["map_min"] = self.spMap.value()
        U["theta"] = self.spTheta.value()
        U["warmup"] = self.spWarm.value()
        U["bcs"] = copy.deepcopy(self.bcs)
        U["lateral"] = copy.deepcopy(self.lats)
        U["initial_q"] = q0
        rh = self._read_fluid()
        errs = DEB.validate(rh)
        if errs:
            if explicit:
                warn(self, " ".join(errs))
            return False
        U["rheology"] = rh
        p.modified = True
        self.flowChanged.emit()
        if explicit:
            self.main.statusBar().showMessage("Datos de flujo no permanente aplicados", 4000)
        return True

    def closeEvent(self, ev):
        self.apply(False)
        super().closeEvent(ev)


# =========================================================================
#  Cálculo
# =========================================================================
class UnsteadyRunDialog(QDialog):
    computed = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Análisis de Flujo No Permanente")
        self.resize(760, 560)
        v = QVBoxLayout(self)
        g = QGridLayout()
        g.addWidget(QLabel("Geometría:"), 0, 0)
        self.lblGeom = QLabel()
        g.addWidget(self.lblGeom, 0, 1)
        g.addWidget(QLabel("Flujo no permanente:"), 1, 0)
        self.lblFlow = QLabel()
        g.addWidget(self.lblFlow, 1, 1)
        g.setColumnStretch(1, 1)
        v.addLayout(g)
        lb = QLabel("<i>Ecuaciones de Saint-Venant completas en malla alternada "
                    "semi-implícita (Stelling & Duinmeijer; Casulli): estable con pendientes "
                    "fuertes, resaltos, roturas de presa y cauces que se secan. El Δt se "
                    "ajusta solo.</i>")
        lb.setWordWrap(True)
        v.addWidget(lb)
        hb = QHBoxLayout()
        self.btn = QPushButton("  CALCULAR")
        self.btn.setIcon(icon("urun"))
        f = self.btn.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 2)
        self.btn.setFont(f)
        self.btn.setMinimumHeight(40)
        self.btn.clicked.connect(self.run)
        hb.addWidget(self.btn, 1)
        self.btnStop = QPushButton("Detener")
        self.btnStop.setEnabled(False)
        self.btnStop.setMinimumHeight(40)
        self.btnStop.clicked.connect(self._stop)
        hb.addWidget(self.btnStop)
        v.addLayout(hb)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        v.addWidget(self.progress)
        v.addWidget(QLabel("Mensajes de cálculo:"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        v.addWidget(self.log, 1)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)
        self._cancel = False
        self.refresh()

    def refresh(self):
        p = self.main.project
        p.sync_unsteady()
        U = p.unsteady
        self.lblGeom.setText("%s  (%d tramos, %d secciones)" %
                             (p.geom_title, len(p.reaches), p.all_xs_count()))
        self.lblFlow.setText("%s  –  %g h, Δt máx. %g s, resultados cada %g min" %
                             (U.get("title", ""), U.get("duration_h", 0), U.get("dt_s", 0),
                              U.get("out_min", 0)))

    def _stop(self):
        self._cancel = True

    def run(self):
        p = self.main.project
        self.log.clear()
        self.btn.setEnabled(False)
        self.btnStop.setEnabled(True)
        self._cancel = False
        self.progress.setValue(0)
        QApplication.processEvents()

        def say(t):
            self.log.appendPlainText(t)
            QApplication.processEvents()

        def prog(v):
            self.progress.setValue(v)
            QApplication.processEvents()
        try:
            ok, msgs = p.compute_unsteady(say, prog, lambda: self._cancel)
        except Exception as e:  # pragma: no cover
            import traceback
            say("ERROR inesperado: %s\n%s" % (e, traceback.format_exc()))
            ok = False
        self.btn.setEnabled(True)
        self.btnStop.setEnabled(False)
        if p.results and p.results.get("kind") == "unsteady":
            self.progress.setValue(100 if ok else self.progress.value())
            say("\nResultados disponibles: Ver → Hidrogramas y animación, o cualquier gráfico, "
                "tabla o RAS Mapper (perfil «Máximo» o un instante).")
            self.computed.emit()


# =========================================================================
#  Hidrogramas y animación
# =========================================================================
class HydrographWindow(QDialog):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Hidrogramas y animación – flujo no permanente")
        self.resize(1080, 680)
        v = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Tramo:"))
        self.cbReach = QComboBox()
        bar.addWidget(self.cbReach, 1)
        v.addLayout(bar)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)

        # --- hidrograma en una sección
        w = QWidget()
        lv = QVBoxLayout(w)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("RS:"))
        b = QPushButton("◀")
        b.setMaximumWidth(30)
        b.clicked.connect(lambda: self._step_rs(-1))
        hb.addWidget(b)
        self.cbRS = QComboBox()
        self.cbRS.setMinimumWidth(110)
        hb.addWidget(self.cbRS)
        b = QPushButton("▶")
        b.setMaximumWidth(30)
        b.clicked.connect(lambda: self._step_rs(1))
        hb.addWidget(b)
        self.chkQ = QCheckBox("Caudal")
        self.chkQ.setChecked(True)
        self.chkZ = QCheckBox("Nivel")
        self.chkZ.setChecked(True)
        self.chkIn = QCheckBox("Comparar con la primera sección del tramo")
        for c in (self.chkQ, self.chkZ, self.chkIn):
            hb.addWidget(c)
            c.toggled.connect(self.draw_hydro)
        hb.addStretch(1)
        b = QPushButton("Copiar tabla")
        b.clicked.connect(self.copy_table)
        hb.addWidget(b)
        b = QPushButton("Exportar CSV...")
        b.clicked.connect(self.export_csv)
        hb.addWidget(b)
        lv.addLayout(hb)
        self.plotH = PlotWidget()
        lv.addWidget(self.plotH, 1)
        self.lblStats = QLabel()
        lv.addWidget(self.lblStats)
        self.tabs.addTab(w, "Hidrograma en una sección")

        # --- animación del perfil
        w = QWidget()
        lv = QVBoxLayout(w)
        hb = QHBoxLayout()
        self.btnPlay = QPushButton("▶  Reproducir")
        self.btnPlay.setMinimumWidth(120)
        self.btnPlay.clicked.connect(self.toggle_play)
        hb.addWidget(self.btnPlay)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.draw_anim)
        hb.addWidget(self.slider, 1)
        self.lblT = QLabel("T+00:00 h")
        self.lblT.setMinimumWidth(90)
        hb.addWidget(self.lblT)
        hb.addWidget(QLabel("Velocidad:"))
        self.cbSpeed = QComboBox()
        for t, ms in (("lenta", 400), ("normal", 150), ("rápida", 50)):
            self.cbSpeed.addItem(t, ms)
        self.cbSpeed.setCurrentIndex(1)
        hb.addWidget(self.cbSpeed)
        self.chkEnv = QCheckBox("Mostrar envolvente máxima")
        self.chkEnv.setChecked(True)
        self.chkEnv.toggled.connect(self.draw_anim)
        hb.addWidget(self.chkEnv)
        lv.addLayout(hb)
        self.plotA = PlotWidget()
        lv.addWidget(self.plotA, 1)
        self.tabs.addTab(w, "Perfil en el tiempo (animación)")

        # --- flujo de detritos (solo si el fluido no es agua)
        self.wDeb = QWidget()
        lv = QVBoxLayout(self.wDeb)
        self.lblDeb = QLabel()
        self.lblDeb.setWordWrap(True)
        lv.addWidget(self.lblDeb)
        self.plotD = PlotWidget()
        lv.addWidget(self.plotD, 3)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Exportar CSV...")
        b.setObjectName("btnDebCsv")
        b.clicked.connect(self.export_debris_csv)
        hb.addWidget(b)
        lv.addLayout(hb)
        self.tblDeb = QTableWidget(0, 6)
        self.tblDeb.verticalHeader().setVisible(False)
        self.tblDeb.verticalHeader().setDefaultSectionSize(20)
        self.tblDeb.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lv.addWidget(self.tblDeb, 2)
        self.idxDeb = -1
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

        self.cbReach.currentIndexChanged.connect(self._reach_changed)
        self.cbRS.currentIndexChanged.connect(self.draw_hydro)
        self.tabs.currentChanged.connect(lambda _i: self._redraw())
        self.refresh()

    @property
    def project(self):
        return self.main.project

    def _U(self):
        res = self.project.results or {}
        return res.get("unsteady") if res.get("kind") == "unsteady" else None

    def refresh(self):
        keep = self.cbReach.currentData()
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in self.project.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.setCurrentIndex(max(self.cbReach.findData(keep), 0))
        self.cbReach.blockSignals(False)
        U = self._U()
        n = len(U["times_h"]) if U else 1
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(n - 1, 0))
        self.slider.blockSignals(False)
        has = self._D() is not None
        if has and self.idxDeb < 0:
            self.idxDeb = self.tabs.addTab(self.wDeb, "Flujo de detritos")
        elif not has and self.idxDeb >= 0:
            self.tabs.removeTab(self.idxDeb)
            self.idxDeb = -1
        self._reach_changed()

    def _reach_changed(self, *_):
        r = self.project.reach_by_key(self.cbReach.currentData())
        keep = self.cbRS.currentData()
        self.cbRS.blockSignals(True)
        self.cbRS.clear()
        for xs in (r.xs if r else []):
            self.cbRS.addItem(xs.rs_label(), xs.rs)
        k = self.cbRS.findData(keep)
        self.cbRS.setCurrentIndex(k if k >= 0 else max(self.cbRS.count() - 1, 0))
        self.cbRS.blockSignals(False)
        self._redraw()

    def _D(self):
        res = self.project.results or {}
        return res.get("debris") if res.get("kind") == "unsteady" else None

    def _redraw(self):
        i = self.tabs.currentIndex()
        if i == 0:
            self.draw_hydro()
        elif i == self.idxDeb:
            self.draw_debris()
        else:
            self.draw_anim()

    def _debris_rows(self):
        D = self._D()
        r = self.project.reach_by_key(self.cbReach.currentData())
        if D is None or r is None or r.key not in D["reaches"]:
            return None, None
        return D, D["reaches"][r.key]

    def draw_debris(self, *_):
        D, d = self._debris_rows()
        if d is None or not self.plotD.ok:
            return
        q, l = self._units()
        v = "m/s" if l == "m" else "ft/s"
        r = self.project.reach_by_key(self.cbReach.currentData())
        dist = [0.0]
        for xs in r.xs[:-1]:
            dist.append(dist[-1] + max(xs.len_c, 0.0))
        dist = np.array(dist)
        fig = self.plotD.figure
        fig.clear()
        ax1 = fig.add_subplot(211)
        ax2 = fig.add_subplot(212, sharex=ax1)
        ax1.fill_between(dist, 0, d["h_end"], color="#a1887f", alpha=0.75,
                         label="Espesor al final (depósito)", zorder=2)
        ax1.plot(dist, d["h_max"], color="#4e342e", lw=1.8, label="Profundidad máxima",
                 zorder=3)
        ax1.set_ylabel("Profundidad (%s)" % l)
        style_axes(ax1, "Profundidad máxima y espesor final (depósito)")
        style_legend(ax1, "upper right")
        ax2.plot(dist, d["p_max_kpa"], color="#c62828", lw=1.8, label="Presión de impacto ρ·v²")
        ax2.set_ylabel("Presión (kPa)")
        ax3 = ax2.twinx()
        ax3.plot(dist, d["v_max"], color="#1565c0", lw=1.2, ls="--", label="Velocidad máxima")
        ax3.set_ylabel("Velocidad (%s)" % v)
        ax2.set_xlabel("Distancia desde aguas arriba (%s)" % l)
        style_axes(ax2, "Presión de impacto y velocidad máximas")
        h1, l1 = ax2.get_legend_handles_labels()
        h2, l2 = ax3.get_legend_handles_labels()
        ax2.legend(h1 + h2, l1 + l2, loc="upper right", fontsize=8, frameon=True)
        fig.tight_layout()
        self.plotD.draw()
        hm, pm = max(d["h_max"]), max(d["p_max_kpa"])
        vol = ""
        if "v_left" in D:
            vol = ("<br>Volumen de la mezcla (todo el modelo): entró %.0f %s³, salió %.0f %s³ y "
                   "<b>quedó en los cauces %.0f %s³</b>." % (D["v_in"], l, D["v_out"], l,
                                                             D["v_left"], l))
        self.lblDeb.setText(
            "<b>%s</b><br>Profundidad máxima %.2f %s · presión de impacto máxima %.0f kPa · "
            "velocidad máxima %.2f %s.%s" % (D.get("describe", ""), hm, l, pm, max(d["v_max"]),
                                            v, vol))
        heads = ["RS", "Prof. máx. (%s)" % l, "Vel. máx. (%s)" % v, "h·v máx. (%s²/s)" % l,
                 "Presión máx. (kPa)", "Espesor final (%s)" % l]
        self.tblDeb.setHorizontalHeaderLabels(heads)
        n = len(d["rs"])
        self.tblDeb.setRowCount(n)
        for i in range(n):
            vals = [r.xs[i].rs_label(), "%.2f" % d["h_max"][i], "%.2f" % d["v_max"][i],
                    "%.2f" % d["hv_max"][i], "%.1f" % d["p_max_kpa"][i], "%.2f" % d["h_end"][i]]
            for j, t in enumerate(vals):
                self.tblDeb.setItem(i, j, item(t, False, j > 0))

    def export_debris_csv(self):
        D, d = self._debris_rows()
        if d is None:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Exportar resultados de detritos",
                                            "detritos.csv", "CSV (*.csv)")
        if not fn:
            return
        with open(fn, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["RS", "h_max", "v_max", "hv_max", "p_max_kPa", "h_final"])
            for i in range(len(d["rs"])):
                w.writerow([d["rs"][i], d["h_max"][i], d["v_max"][i], d["hv_max"][i],
                            d["p_max_kpa"][i], d["h_end"][i]])

    def _step_rs(self, d):
        i = self.cbRS.currentIndex() + d
        if 0 <= i < self.cbRS.count():
            self.cbRS.setCurrentIndex(i)

    def _series(self):
        U = self._U()
        key = self.cbReach.currentData()
        if not U or key not in U["series"]:
            return None, None
        return U, U["series"][key]

    def _units(self):
        return _units(self.project)

    def draw_hydro(self, *_):
        if not self.plotH.ok:
            return
        fig = self.plotH.figure
        fig.clear()
        ax = fig.add_subplot(111)
        U, s = self._series()
        if U is None:
            ax.text(0.5, 0.5, "No hay resultados de flujo no permanente.\nEjecute primero "
                    "Ejecutar → Análisis de flujo no permanente (F6).", ha="center",
                    va="center", transform=ax.transAxes, color=C_TEXT)
            ax.set_axis_off()
            self.lblStats.setText("")
            self.plotH.draw()
            return
        t = np.array(U["times_h"])
        i = self.cbRS.currentIndex()
        q, l = self._units()
        Q = np.array(s["q"])[:, i]
        Z = np.array(s["ws"])[:, i]
        lines = []
        if self.chkQ.isChecked():
            lines += ax.plot(t, Q, color=C_WS, lw=2.0, label="Caudal RS %s" % self.cbRS.currentText())
            ax.fill_between(t, Q, min(0, Q.min()), color=C_WATER, alpha=0.18)
            if self.chkIn.isChecked() and i > 0:
                lines += ax.plot(t, np.array(s["q"])[:, 0], color="#90a4ae", lw=1.4, ls="--",
                                 label="Caudal RS %s (entrada del tramo)" % self.cbRS.itemText(0))
            k = int(np.argmax(Q))
            ax.plot([t[k]], [Q[k]], "o", color="#c62828", ms=6, zorder=5)
            ax.annotate("Q máx %.4g %s\n%s" % (Q[k], q, time_label(t[k])), (t[k], Q[k]),
                        textcoords="offset points", xytext=(8, 6), fontsize=8, color="#c62828")
            ax.set_ylabel("Caudal (%s)" % q)
        ax.set_xlabel("Tiempo (h)")
        style_axes(ax, "%s · RS %s" % (self.cbReach.currentText(), self.cbRS.currentText()),
                   U.get("title", ""))
        if self.chkZ.isChecked():
            ax2 = ax.twinx() if self.chkQ.isChecked() else ax
            lines += ax2.plot(t, Z, color="#00897b", lw=1.8, label="Nivel del agua")
            if self.chkIn.isChecked() and i > 0 and not self.chkQ.isChecked():
                lines += ax2.plot(t, np.array(s["ws"])[:, 0], color="#80cbc4", lw=1.2, ls="--",
                                  label="Nivel RS %s" % self.cbRS.itemText(0))
            ax2.set_ylabel("Nivel (%s)" % l, color="#00897b")
            ax2.tick_params(axis="y", colors="#00897b", labelsize=8)
            if ax2 is not ax:
                ax2.spines["top"].set_visible(False)
        if lines:
            ax.legend(lines, [ln.get_label() for ln in lines], fontsize=7.5, loc="upper right",
                      framealpha=0.85)
        self.lblStats.setText(
            "Caudal máximo %.4g %s (%s)   ·   Nivel máximo %.3f %s (%s)   ·   Volumen que pasó "
            "%.4g %s³" % (Q.max(), q, time_label(t[int(np.argmax(Q))]), Z.max(), l,
                          time_label(t[int(np.argmax(Z))]),
                          float(np.trapz(Q, t * 3600.0)) if hasattr(np, "trapz")
                          else float(np.trapezoid(Q, t * 3600.0)), l))
        self.plotH.draw()

    def draw_anim(self, *_):
        if not self.plotA.ok:
            return
        ax = self.plotA.new_axes()
        U, s = self._series()
        r = self.project.reach_by_key(self.cbReach.currentData())
        if U is None or r is None:
            ax.text(0.5, 0.5, "No hay resultados de flujo no permanente.", ha="center",
                    va="center", transform=ax.transAxes)
            ax.set_axis_off()
            self.plotA.draw()
            return
        k = min(self.slider.value(), len(U["times_h"]) - 1)
        q, l = self._units()
        # distancia desde aguas abajo
        dist = [0.0]
        for xs in reversed(r.xs[:-1]):
            dist.append(dist[-1] + max(xs.len_c, 0.0))
        dist = np.array(dist[::-1])
        bed = np.array([xs.ch_min for xs in r.xs])
        ws = np.array(s["ws"][k])
        zb = bed.min() - 0.1 * (np.nanmax(np.array(s["ws"])) - bed.min() + 1)
        gradient_fill(ax, dist, zb, bed, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
        ax.plot(dist, bed, color=C_GROUND, lw=1.4, label="Fondo del cauce", zorder=4)
        mud = self._D() is not None
        gradient_fill(ax, dist, bed, np.maximum(ws, bed), "#bcaaa4" if mud else C_WATER,
                      "#6d4c41" if mud else C_WATER_DEEP, alpha=0.9, zorder=2)
        ax.plot(dist, ws, color="#4e342e" if mud else C_WS, lw=2.0,
                label="Superficie del flujo (barro / detritos)" if mud else "Nivel del agua",
                zorder=5)
        if self.chkEnv.isChecked():
            env = np.max(np.array(s["ws"]), axis=0)
            ax.plot(dist, env, color="#c62828", lw=1.0, ls="--", label="Envolvente máxima",
                    zorder=5)
        ax.set_xlim(dist.max(), dist.min())
        ax.set_ylim(zb, np.nanmax(np.array(s["ws"])) + 0.05 * (np.nanmax(np.array(s["ws"])) -
                                                                bed.min() + 1))
        qq = np.array(s["q"][k])
        qq = np.where(np.abs(qq) < 1e-6, 0.0, qq)
        ax.set_xlabel("Distancia desde aguas abajo (%s)" % l)
        ax.set_ylabel("Elevación (%s)" % l)
        style_axes(ax, "%s  ·  %s" % (r.label, time_label(U["times_h"][k])),
                   "Q entrada %.4g · Q salida %.4g %s" % (qq[0], qq[-1], q))
        style_legend(ax, "upper right")
        self.lblT.setText(time_label(U["times_h"][k]))
        self.plotA.draw()

    def toggle_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.btnPlay.setText("▶  Reproducir")
            return
        if self._U() is None:
            return
        if self.slider.value() >= self.slider.maximum():
            self.slider.setValue(0)
        self.timer.start(int(self.cbSpeed.currentData()))
        self.btnPlay.setText("❚❚  Pausa")

    def _tick(self):
        v = self.slider.value() + 1
        if v > self.slider.maximum():
            self.timer.stop()
            self.btnPlay.setText("▶  Reproducir")
            return
        self.timer.setInterval(int(self.cbSpeed.currentData()))
        self.slider.setValue(v)

    def _table_rows(self):
        U, s = self._series()
        if U is None:
            return None
        i = self.cbRS.currentIndex()
        q, l = self._units()
        rows = [["Tiempo (h)", "Caudal (%s)" % q, "Nivel (%s)" % l]]
        for k, t in enumerate(U["times_h"]):
            rows.append(["%.4f" % t, "%.4f" % s["q"][k][i], "%.4f" % s["ws"][k][i]])
        return rows

    def copy_table(self):
        rows = self._table_rows()
        if rows:
            QApplication.clipboard().setText("\n".join("\t".join(r) for r in rows))
            self.main.statusBar().showMessage("Hidrograma copiado al portapapeles", 4000)

    def export_csv(self):
        rows = self._table_rows()
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Exportar hidrograma",
                                              "hidrograma_RS_%s.csv" % self.cbRS.currentText(),
                                              "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            csv.writer(fh, delimiter=";").writerows(rows)

    def closeEvent(self, ev):
        self.timer.stop()
        super().closeEvent(ev)
