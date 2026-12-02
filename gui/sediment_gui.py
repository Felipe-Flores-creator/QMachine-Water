# -*- coding: utf-8 -*-
"""Transporte de sedimentos con lecho móvil (Exner): datos, cálculo y
resultados (perfil del lecho, cambio del lecho, volúmenes, caudal sólido y
acorazamiento)."""
import copy
import csv

import numpy as np
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QPushButton,
    QComboBox, QTableWidget, QHeaderView, QPlainTextEdit, QSplitter, QWidget, QCheckBox,
    QFileDialog, QApplication, QTabWidget, QDoubleSpinBox, QProgressBar, QSlider,
    QScrollArea)

from ..engine import sediment as SED
from .common import (PlotWidget, spin, item, warn, ask, info, parse_float, style_axes,
                     style_legend, fnum, C_GROUND, C_GROUND_FILL, C_WS)
from .geometry_editor import StaElevTable

C_DEP = "#2e7d32"
C_ERO = "#c62828"


def _free_reaches(project):
    return [r for r in project.reaches if project.junction_up_of(r.key) is None]


class SedimentDialog(QDialog):
    geometryChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Transporte de sedimentos (lecho móvil)")
        self.resize(1320, 800)
        self._cancel = False
        self._loading = False
        root = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        # ---------------------------------------------------------- datos
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 4, 0)

        gb = QGroupBox("1. Material del lecho")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Función de transporte:"), 0, 0)
        self.cbMethod = QComboBox()
        for k, t in SED.METHODS.items():
            self.cbMethod.addItem(t, k)
        self.cbMethod.setMinimumContentsLength(18)
        g.addWidget(self.cbMethod, 0, 1, 1, 3)
        lb = QLabel("Curva granulométrica del lecho (muestra del cauce). Una sola fila = "
                    "un solo tamaño (D50). Pegue desde Excel con Ctrl+V.")
        lb.setWordWrap(True)
        g.addWidget(lb, 1, 0, 1, 4)
        self.tblGrad = StaElevTable(("Diámetro (mm)", "% que pasa"))
        self.tblGrad.setMinimumHeight(150)
        g.addWidget(self.tblGrad, 2, 0, 1, 4)
        self.tblGrad.itemChanged.connect(self._update_grad_label)
        self.lblGrad = QLabel()
        g.addWidget(self.lblGrad, 3, 0, 1, 4)
        g.addWidget(QLabel("Densidad relativa:"), 4, 0)
        self.spSs = spin(2.65, 1.5, 4.0, 2, 0.05)
        g.addWidget(self.spSs, 4, 1)
        g.addWidget(QLabel("Porosidad:"), 5, 0)
        self.spPor = spin(0.4, 0.1, 0.7, 2, 0.05)
        g.addWidget(self.spPor, 5, 1)
        self.lblLa = QLabel()
        g.addWidget(self.lblLa, 6, 0)
        self.spLa = spin(0.0, 0.0, 10.0, 3, 0.01)
        self.spLa.setSpecialValueText("auto (2·D90)")
        g.addWidget(self.spLa, 6, 1)
        self.chkEro = QCheckBox()
        g.addWidget(self.chkEro, 7, 0)
        self.spEro = spin(3.0, 0.0, 100.0, 2, 0.5)
        self.chkEro.toggled.connect(self.spEro.setEnabled)
        g.addWidget(self.spEro, 7, 1)
        g.addWidget(QLabel("Lecho móvil:"), 8, 0)
        self.cbMov = QComboBox()
        for k, t in SED.MOVABLE.items():
            self.cbMov.addItem(t, k)
        g.addWidget(self.cbMov, 8, 1, 1, 3)
        self.chkAdapt = QCheckBox("Transporte no equilibrado (arenas finas)")
        self.chkAdapt.setToolTip("Longitud de adaptación h·U/ω: el caudal sólido se acerca "
                                 "a la capacidad de a poco (sedimento en suspensión)")
        g.addWidget(self.chkAdapt, 9, 0, 1, 4)
        g.setColumnStretch(1, 1)
        lv.addWidget(gb)

        gb = QGroupBox("2. Aporte de sedimento aguas arriba")
        g = QGridLayout(gb)
        self.cbInflow = QComboBox()
        for k, t in SED.INFLOW_TYPES.items():
            self.cbInflow.addItem(t, k)
        self.cbInflow.currentIndexChanged.connect(self._inflow_changed)
        g.addWidget(self.cbInflow, 0, 0, 1, 4)
        g.addWidget(QLabel("Factor:"), 1, 0)
        self.spFac = spin(1.0, 0.0, 20.0, 2, 0.1)
        g.addWidget(self.spFac, 1, 1)
        self.lblAB = QLabel("a / b:")
        g.addWidget(self.lblAB, 2, 0)
        self.spA = spin(0.0, 0.0, 1e6, 8, 1e-5)
        self.spB = spin(1.5, 0.1, 5.0, 2, 0.1)
        g.addWidget(self.spA, 2, 1)
        g.addWidget(self.spB, 2, 2)
        self.lblInflow = QLabel()
        self.lblInflow.setWordWrap(True)
        g.addWidget(self.lblInflow, 3, 0, 1, 4)
        lv.addWidget(gb)

        gb = QGroupBox("3. Serie de caudales (flujo cuasi no permanente)")
        g = QVBoxLayout(gb)
        lb = QLabel("Cada fila es un bloque de caudal constante. El nivel aguas abajo es "
                    "opcional (vacío = la condición de borde del flujo permanente).")
        lb.setWordWrap(True)
        g.addWidget(lb)
        self.tblSer = StaElevTable(("Duración (h)", "Caudal"))
        self.tblSer.setMinimumHeight(160)
        g.addWidget(self.tblSer)
        hb = QHBoxLayout()
        b = QPushButton("Desde el hidrograma no permanente...")
        b.setToolTip("Convierte el hidrograma de caudal aguas arriba del flujo no permanente "
                     "en bloques de caudal medio (conserva el volumen)")
        b.clicked.connect(self.from_hydrograph)
        hb.addWidget(b)
        hb.addWidget(QLabel("bloques de"))
        self.spBlock = spin(6.0, 0.25, 720.0, 2, 1.0)
        self.spBlock.setSuffix(" h")
        hb.addWidget(self.spBlock)
        hb.addStretch(1)
        g.addLayout(hb)
        self.lblSer = QLabel()
        g.addWidget(self.lblSer)
        lv.addWidget(gb)

        gb = QGroupBox("4. Cálculo")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Paso máximo:"), 0, 0)
        self.spDt = spin(24.0, 0.01, 720.0, 2, 1.0)
        self.spDt.setSuffix(" h")
        g.addWidget(self.spDt, 0, 1)
        g.addWidget(QLabel("Recalcular hidráulica si el lecho cambia:"), 1, 0)
        self.spDz = spin(2.0, 0.1, 20.0, 1, 0.5)
        self.spDz.setSuffix(" % de la profundidad")
        g.addWidget(self.spDz, 1, 1)
        g.addWidget(QLabel("Guardar resultados cada:"), 2, 0)
        self.spOut = spin(0.0, 0.0, 1e5, 2, 1.0)
        self.spOut.setSpecialValueText("auto (20 salidas)")
        self.spOut.setSuffix(" h")
        g.addWidget(self.spOut, 2, 1)
        g.addWidget(QLabel("Temperatura del agua:"), 3, 0)
        self.spTemp = spin(20.0, 0.0, 40.0, 1, 1.0)
        self.spTemp.setSuffix(" °C")
        g.addWidget(self.spTemp, 3, 1)
        lv.addWidget(gb)
        lv.addStretch(1)

        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(left)
        lw = QWidget()
        lwv = QVBoxLayout(lw)
        lwv.setContentsMargins(0, 0, 0, 0)
        lwv.addWidget(sc, 1)
        hb = QHBoxLayout()
        self.btnRun = QPushButton("CALCULAR")
        f = QFont()
        f.setBold(True)
        self.btnRun.setFont(f)
        self.btnRun.clicked.connect(self.run)
        hb.addWidget(self.btnRun)
        self.btnStop = QPushButton("Detener")
        self.btnStop.setEnabled(False)
        self.btnStop.clicked.connect(lambda: setattr(self, "_cancel", True))
        hb.addWidget(self.btnStop)
        self.btnApply = QPushButton("Aplicar lecho final")
        self.btnApply.setToolTip("Copia a la geometría las secciones con el lecho al final "
                                 "de la simulación")
        self.btnApply.clicked.connect(self.apply)
        hb.addWidget(self.btnApply)
        self.btnCsv = QPushButton("Exportar CSV...")
        self.btnCsv.clicked.connect(self.export_csv)
        hb.addWidget(self.btnCsv)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        lwv.addLayout(hb)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        lwv.addWidget(self.prog)
        for sb in left.findChildren(QDoubleSpinBox):
            sb.setMinimumWidth(130)
        split.addWidget(lw)

        # ------------------------------------------------------ resultados
        right = QWidget()
        rv = QVBoxLayout(right)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Tramo:"))
        self.cbReach = QComboBox()
        self.cbReach.setMinimumWidth(200)
        self.cbReach.currentIndexChanged.connect(self.redraw)
        hb.addWidget(self.cbReach, 1)
        hb.addWidget(QLabel("Tiempo:"))
        self.slT = QSlider(Qt.Orientation.Horizontal)
        self.slT.valueChanged.connect(self.redraw)
        hb.addWidget(self.slT, 2)
        self.lblT = QLabel()
        self.lblT.setMinimumWidth(90)
        hb.addWidget(self.lblT)
        rv.addLayout(hb)
        self.tabs = QTabWidget()
        self.plots = {}
        for k, t in (("bed", "Perfil del lecho"), ("dz", "Cambio del lecho"),
                     ("vol", "Volúmenes"), ("qs", "Caudal sólido"),
                     ("d50", "Granulometría superficial")):
            w = PlotWidget()
            self.plots[k] = w
            self.tabs.addTab(w, t)
        self.tblRes = QTableWidget(0, 8)
        self.tblRes.setHorizontalHeaderLabels(["RS", "Lecho inicial", "Lecho", "Cambio",
                                               "W.S.", "Q", "Qs", "D50 sup. (mm)"])
        self.tblRes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tblRes.verticalHeader().setDefaultSectionSize(20)
        self.tabs.addTab(self.tblRes, "Tabla")
        self.tabs.currentChanged.connect(self.redraw)
        rv.addWidget(self.tabs, 3)
        self.lblRes = QLabel()
        self.lblRes.setWordWrap(True)
        rv.addWidget(self.lblRes)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        self.log.setMaximumHeight(150)
        rv.addWidget(self.log, 1)
        split.addWidget(right)
        split.setSizes([600, 760])
        self.refresh()

    @property
    def project(self):
        return self.main.project

    @property
    def res(self):
        return self.project.sed_results

    # ------------------------------------------------------------ datos
    def _len_u(self):
        return "m" if self.project.units == "SI" else "ft"

    def _ser_headers(self):
        q = "m³/s" if self.project.units == "SI" else "cfs"
        fr = _free_reaches(self.project)
        heads = ["Duración (h)"]
        if len(fr) <= 1:
            heads.append("Caudal (%s)" % q)
        else:
            heads += ["Q %s (%s)" % (r.reach, q) for r in fr]
        heads.append("Nivel aguas abajo (%s, opc.)" % self._len_u())
        return heads, fr

    def _inflow_changed(self, *_):
        t = self.cbInflow.currentData() or "equilibrium"
        self.spFac.setEnabled(t == "equilibrium")
        for w in (self.spA, self.spB, self.lblAB):
            w.setEnabled(t == "rating")
        self.lblInflow.setText({
            "equilibrium": "<i>Entra lo que el río puede transportar en la primera sección "
                           "(con el lecho inicial) multiplicado por el factor: 1 = río en "
                           "equilibrio, &gt;1 = cuenca que aporta más (agradación), &lt;1 = "
                           "déficit.</i>",
            "rating": "<i>Qs (m³/s de sólidos) = a·Q^b, con Q en m³/s. Ajuste a y b con "
                      "aforos sólidos si los tiene. La granulometría es la del lecho.</i>",
            "none": "<i>Agua clara: no entra sedimento (p. ej. bajo una presa). El lecho "
                    "se erosiona desde aguas arriba.</i>"}[t])

    def refresh(self):
        self._loading = True
        S = self.project.sediment
        for k, v in SED.default_sediment().items():
            S.setdefault(k, v)
        u = self._len_u()
        self.lblLa.setText("Capa activa (%s):" % u)
        self.chkEro.setText("Erosión máx. (%s):" % u)
        self.cbMethod.setCurrentIndex(max(self.cbMethod.findData(S["method"]), 0))
        self.tblGrad.set_rows(S.get("gradation") or [])
        self.spSs.setValue(float(S.get("ss", 2.65)))
        self.spPor.setValue(float(S.get("porosity", 0.4)))
        self.spLa.setValue(float(S.get("active_layer") or 0.0))
        me = S.get("max_erosion")
        self.chkEro.setChecked(me is not None)
        self.spEro.setEnabled(me is not None)
        self.spEro.setValue(float(me if me is not None else 3.0))
        self.cbMov.setCurrentIndex(max(self.cbMov.findData(S.get("movable")), 0))
        self.chkAdapt.setChecked(bool(S.get("adaptation")))
        inf = S.get("inflow") or {}
        self.cbInflow.setCurrentIndex(max(self.cbInflow.findData(inf.get("type")), 0))
        self.spFac.setValue(float(inf.get("factor", 1.0) or 0.0))
        self.spA.setValue(float(inf.get("a", 0.0) or 0.0))
        self.spB.setValue(float(inf.get("b", 1.5) or 1.5))
        self._inflow_changed()
        self.spDt.setValue(float(S.get("dt_max_h") or 24.0))
        self.spDz.setValue(100.0 * float(S.get("dz_frac") or 0.02))
        self.spOut.setValue(float(S.get("output_every_h") or 0.0))
        self.spTemp.setValue(float(S.get("temperature") or 20.0))
        self._fill_series(S.get("series") or [])
        self._update_grad_label()
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in self.project.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.blockSignals(False)
        self._loading = False
        self.show_results()

    def _fill_series(self, series):
        heads, fr = self._ser_headers()
        rows = []
        base = {r.key: (self.project.xs_flows(r, 0) or [None])[0] if
                self.project.flows.get(r.key) else None for r in fr}
        for b in series:
            q = b.get("q")
            if q in (None, ""):                  # sin caudal: el del primer perfil
                q = dict(base) if len(fr) > 1 else (base[fr[0].key] if fr else None)
            row = [float(b.get("duration_h") or 0)]
            if len(fr) <= 1:
                if isinstance(q, dict):
                    q = next(iter(q.values()), None)
                row.append(q)
            else:
                for r in fr:
                    row.append(q.get(r.key) if isinstance(q, dict) else
                               (float(q) * self._share(r) if q is not None else None))
            row.append(b.get("ws_dn"))
            rows.append(row)
        t = self.tblSer
        t.setColumnCount(len(heads))
        t.setHorizontalHeaderLabels(heads)
        t.blockSignals(True)
        t.setRowCount(0)
        t.setRowCount(len(rows) + 5)
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                t.setItem(i, j, item("" if v is None else "%.10g" % round(float(v), 6)))
        t.blockSignals(False)
        self.lblSer.setText("Duración total: %.1f h (%.1f días)" %
                            (sum(r[0] for r in rows), sum(r[0] for r in rows) / 24.0))

    def _share(self, r):
        fr = _free_reaches(self.project)
        base = {x.key: (self.project.xs_flows(x, 0) or [1.0])[0] for x in fr}
        tot = sum(base.values()) or 1.0
        return base[r.key] / tot

    def _read_series(self):
        heads, fr = self._ser_headers()
        t = self.tblSer
        out = []
        for i in range(t.rowCount()):
            vals = []
            for j in range(t.columnCount()):
                it = t.item(i, j)
                txt = it.text().strip() if it else ""
                try:
                    vals.append(parse_float(txt) if txt else None)
                except ValueError:
                    raise ValueError("Valor no numérico en la fila %d de la serie de "
                                     "caudales." % (i + 1))
            if all(v is None for v in vals):
                continue
            if vals[0] is None:
                raise ValueError("Falta la duración en la fila %d de la serie." % (i + 1))
            qs = vals[1:-1]
            if any(v is None for v in qs):
                raise ValueError("Falta el caudal en la fila %d de la serie." % (i + 1))
            q = qs[0] if len(fr) <= 1 else {r.key: v for r, v in zip(fr, qs)}
            out.append({"duration_h": vals[0], "q": q, "ws_dn": vals[-1]})
        return out

    def _update_grad_label(self, *_):
        try:
            rows = self.tblGrad.get_rows()
            d, f = SED.gradation_classes(rows)
            d50 = SED.d_percentile(d, f, 50) * 1000
            d90 = SED.d_percentile(d, f, 90) * 1000
            sand = 100 * float(f[d < 0.002].sum())
            self.lblGrad.setText("%d clase(s) · D50 = %.2f mm · D90 = %.2f mm · arena %.0f %%"
                                 % (len(d), d50, d90, sand))
        except ValueError as e:
            self.lblGrad.setText("<font color='#c62828'>%s</font>" % e)

    def commit(self):
        try:
            grad = self.tblGrad.get_rows()
            series = self._read_series()
        except ValueError as e:
            warn(self, str(e))
            return None
        S = self.project.sediment
        old = copy.deepcopy(S)
        S.update({
            "method": self.cbMethod.currentData(),
            "gradation": grad,
            "ss": self.spSs.value(),
            "porosity": self.spPor.value(),
            "active_layer": self.spLa.value() or None,
            "max_erosion": self.spEro.value() if self.chkEro.isChecked() else None,
            "movable": self.cbMov.currentData(),
            "adaptation": self.chkAdapt.isChecked(),
            "inflow": {"type": self.cbInflow.currentData(), "factor": self.spFac.value(),
                       "a": self.spA.value(), "b": self.spB.value()},
            "series": series,
            "dt_max_h": self.spDt.value(),
            "dz_frac": self.spDz.value() / 100.0,
            "output_every_h": self.spOut.value() or None,
            "temperature": self.spTemp.value(),
        })
        if S != old:
            self.project.modified = True
        return S

    def from_hydrograph(self):
        fr = _free_reaches(self.project)
        U = self.project.unsteady or {}
        tabs = {}
        for r in fr:
            bc = (U.get("bcs", {}).get(r.key) or {}).get("up") or {}
            if bc.get("type") == "flow_hydrograph" and len(bc.get("table") or []) >= 2:
                tabs[r.key] = bc["table"]
        if not tabs:
            warn(self, "No hay hidrogramas de caudal aguas arriba en los datos de flujo no "
                       "permanente (Editar > Datos de flujo no permanente, o Hidrología).")
            return
        blocks = None
        per = {}
        for k, tab in tabs.items():
            per[k] = SED.series_from_hydrograph(tab, block_h=self.spBlock.value())
            if blocks is None or len(per[k]) > len(blocks):
                blocks = per[k]
        series = []
        for i, b in enumerate(blocks):
            q = {}
            for r in fr:
                lst = per.get(r.key)
                q[r.key] = lst[min(i, len(lst) - 1)]["q"] if lst else None
            if len(fr) <= 1:
                q = q[fr[0].key]
            series.append({"duration_h": b["duration_h"], "q": q, "ws_dn": None})
        self._fill_series(series)
        info(self, "Se crearon %d bloques de %.2f h a partir del hidrograma." %
             (len(series), self.spBlock.value()))

    # ------------------------------------------------------------ calcular
    def run(self):
        if self.commit() is None:
            return
        self.log.clear()
        self._cancel = False
        self.btnRun.setEnabled(False)
        self.btnStop.setEnabled(True)
        self.prog.setValue(0)

        def say(t):
            self.log.appendPlainText(t)
            QApplication.processEvents()

        def prog(v):
            self.prog.setValue(v)
            QApplication.processEvents()
        try:
            ok, msgs = self.project.compute_sediment(say, prog, lambda: self._cancel)
        finally:
            self.btnRun.setEnabled(True)
            self.btnStop.setEnabled(False)
        if not ok:
            if msgs and msgs != ["Cancelado"]:
                warn(self, "No se pudo calcular:\n\n" + "\n".join(str(m) for m in msgs[:8]))
            return
        self.prog.setValue(100)
        self.main.update_info()
        self.show_results(last=True)

    # ---------------------------------------------------------- resultados
    def show_results(self, last=False):
        res = self.res
        has = bool(res and res.get("times_h"))
        self.btnApply.setEnabled(has)
        self.btnCsv.setEnabled(has)
        self.slT.setEnabled(has)
        if not has:
            self.lblRes.setText("<i>Sin resultados: complete los datos y presione "
                                "CALCULAR.</i>")
            for w in self.plots.values():
                if w.ok:
                    w.new_axes()
                    w.draw()
            self.tblRes.setRowCount(0)
            return
        self.slT.blockSignals(True)
        self.slT.setRange(0, len(res["times_h"]) - 1)
        if last or self.slT.value() > len(res["times_h"]) - 1:
            self.slT.setValue(len(res["times_h"]) - 1)
        self.slT.blockSignals(False)
        b = res["balance"]
        vu = "m³" if res["units"] == "SI" else "ft³"
        self.lblRes.setText(
            "<b>Sedimento</b> (volumen de sólidos): entra <b>%s %s</b>, sale <b>%s %s</b>, "
            "queda en el lecho <b>%s %s</b> &nbsp;·&nbsp; balance %.2g %% &nbsp;·&nbsp; "
            "%d pasos, %d cálculos hidráulicos." %
            (_fmt(b["in"]), vu, _fmt(b["out"]), vu, _fmt(b["stored"]), vu, b["error_pct"],
             res["steps"], res["hydraulic_runs"]))
        self.redraw()

    def _cur(self):
        res = self.res
        k = self.cbReach.currentData()
        if not res or k not in res["reaches"]:
            return None, None, None
        return res, res["reaches"][k], self.slT.value()

    def redraw(self, *_):
        if self._loading:
            return
        res, rr, j = self._cur()
        if rr is None:
            return
        j = min(j, len(res["times_h"]) - 1)
        th = res["times_h"][j]
        self.lblT.setText("%.1f h (%.1f d)" % (th, th / 24.0))
        tab = self.tabs.currentIndex()
        key = list(self.plots)[tab] if tab < len(self.plots) else "table"
        if key == "table":
            self._fill_table(res, rr, j)
            return
        w = self.plots[key]
        if not w.ok:
            return
        ax = w.new_axes()
        u = self._len_u()
        rs = np.array(rr["rs"], float)
        x = rs.max() - rs
        ser = rr["series"]
        nt = len(res["times_h"])
        if key == "bed":
            b0 = np.array(rr["bed0"])
            bj = np.array(ser["bed"][j])
            ax.fill_between(x, min(b0.min(), bj.min()) - 0.5, bj, color=C_GROUND_FILL,
                            alpha=0.6, lw=0)
            ax.plot(x, b0, color="#757575", ls="--", lw=1.2, label="Lecho inicial")
            for jj in _ticks(nt, 4):
                if 0 < jj < j:
                    ax.plot(x, ser["bed"][jj], color="#a1887f", lw=0.8, alpha=0.7)
            ax.plot(x, bj, color=C_GROUND, lw=2, label="Lecho a %.1f h" % th)
            ax.plot(x, ser["ws"][j], color=C_WS, lw=1.4, label="Nivel de agua")
            ax.set_ylabel("Elevación (%s)" % u)
            style_axes(ax, "Perfil del lecho", "Fondo del cauce (mínimo)")
        elif key == "dz":
            dz = np.array(ser["dz"][j])
            ax.axhline(0, color="#90a4ae", lw=0.8)
            ax.fill_between(x, 0, dz, where=dz >= 0, color=C_DEP, alpha=0.35, lw=0,
                            interpolate=True, label="Depósito")
            ax.fill_between(x, 0, dz, where=dz < 0, color=C_ERO, alpha=0.35, lw=0,
                            interpolate=True, label="Erosión")
            for jj in _ticks(nt, 4):
                if 0 < jj < j:
                    ax.plot(x, ser["dz"][jj], color="#9e9e9e", lw=0.8)
            ax.plot(x, dz, color="#37474f", lw=1.6)
            ax.set_ylabel("Cambio del lecho (%s)" % u)
            style_axes(ax, "Cambio del lecho a %.1f h" % th,
                       "+ depósito / − erosión (las líneas grises son tiempos anteriores)")
        elif key == "vol":
            t = np.array(res["times_h"])
            vu = "m³" if res["units"] == "SI" else "ft³"
            ax.plot(t, rr["vin"], color="#1565c0", lw=1.8, label="Entra (acumulado)")
            ax.plot(t, rr["vout"], color="#ef6c00", lw=1.8, label="Sale (acumulado)")
            ax.plot(t, rr["stored"], color=C_GROUND, lw=1.8, label="En el lecho (+ depósito)")
            ax.axvline(th, color="#9e9e9e", lw=0.8, ls=":")
            ax.axhline(0, color="#90a4ae", lw=0.8)
            ax.set_xlabel("Tiempo (h)")
            ax.set_ylabel("Volumen de sólidos (%s)" % vu)
            style_axes(ax, "Volúmenes de sedimento", "Tramo seleccionado")
        elif key == "qs":
            qu = "m³/s" if res["units"] == "SI" else "ft³/s"
            ax.plot(x, ser["qs"][j], color="#6d4c41", lw=1.8, label="Qs a %.1f h" % th)
            ax.plot(x, ser["qs"][0], color="#bdbdbd", lw=1.2, ls="--", label="Qs inicial")
            ax.set_ylabel("Caudal sólido (%s)" % qu)
            style_axes(ax, "Caudal sólido que sale de cada sección", "Volumen de sólidos")
        elif key == "d50":
            ax.plot(x, ser["d50_mm"][0], color="#bdbdbd", lw=1.2, ls="--",
                    label="Inicial (lecho)")
            ax.plot(x, ser["d50_mm"][j], color="#5d4037", lw=1.8,
                    label="Superficie a %.1f h" % th)
            ax.set_ylabel("D50 de la capa activa (mm)")
            sub = "Sube = acorazamiento · baja = afinamiento" if len(res["d_mm"]) > 1 else \
                "Un solo tamaño: use una curva granulométrica para ver el acorazamiento"
            style_axes(ax, "Granulometría superficial", sub)
        if key != "vol":
            ax.set_xlabel("Distancia desde aguas arriba (%s)" % u)
        style_legend(ax, "best")
        w.draw()

    def _fill_table(self, res, rr, j):
        ser = rr["series"]
        n = len(rr["rs"])
        self.tblRes.setRowCount(n)
        for i in range(n):
            vals = (fnum(rr["rs"][i], 2), fnum(rr["bed0"][i], 3), fnum(ser["bed"][j][i], 3),
                    "%+.3f" % ser["dz"][j][i], fnum(ser["ws"][j][i], 3),
                    fnum(ser["q"][j][i], 2), "%.4g" % ser["qs"][j][i],
                    fnum(ser["d50_mm"][j][i], 2))
            for c, v in enumerate(vals):
                self.tblRes.setItem(i, c, item(v, False, True))

    # ------------------------------------------------------------ acciones
    def apply(self):
        if not self.res:
            return
        if not ask(self, "¿Reemplazar el fondo de las secciones por el lecho al final de la "
                         "simulación?\n\nÚtil para encadenar escenarios (p. ej. calcular la "
                         "crecida de diseño sobre el lecho después de 10 años). Puede "
                         "deshacerlo volviendo a abrir el proyecto sin guardar."):
            return
        n = SED.apply_final_bed(self.project, self.res)
        self.geometryChanged.emit()
        self.main.update_info()
        info(self, "Se actualizaron %d secciones. Vuelva a calcular el flujo (F5 / F6) con "
                   "la nueva geometría." % n)

    def export_csv(self):
        if not self.res:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Exportar resultados de sedimentos", "",
                                            "CSV (*.csv)")
        if not fn:
            return
        res = self.res
        try:
            with open(fn, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(["Tramo", "RS", "Tiempo (h)", "Lecho inicial", "Lecho", "Cambio",
                            "W.S.", "Q", "Qs", "D50 sup. (mm)"])
                for j in range(len(res["times_h"])):
                    for r in SED.results_rows(self.project, res, j):
                        w.writerow([r["reach"], "%g" % r["rs"], "%.3f" % r["t_h"],
                                    "%.4f" % r["bed0"], "%.4f" % r["bed"], "%.4f" % r["dz"],
                                    "%.4f" % r["ws"], "%.4f" % r["q"], "%.6g" % r["qs"],
                                    "%.3f" % r["d50_mm"]])
        except OSError as e:
            warn(self, "No se pudo escribir el archivo:\n%s" % e)
            return
        info(self, "Resultados exportados (todas las secciones y tiempos).")

    def closeEvent(self, ev):
        self.commit()
        super().closeEvent(ev)


def _fmt(v):
    a = abs(v)
    if a >= 1e5:
        return "{:,.0f}".format(v).replace(",", " ")
    if a >= 100:
        return "%.0f" % v
    return "%.3g" % v


def _ticks(n, k):
    if n <= 2:
        return []
    return sorted({int(round(i * (n - 1) / (k + 1))) for i in range(1, k + 1)})
