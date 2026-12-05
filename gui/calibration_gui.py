# -*- coding: utf-8 -*-
"""Calibración automática del n de Manning contra niveles observados, y ayuda
de scripting (uso de QMachine-Water desde Python y la línea de comandos)."""
import copy

import numpy as np
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QPushButton,
    QComboBox, QTableWidget, QHeaderView, QPlainTextEdit, QSplitter, QWidget, QSpinBox,
    QFileDialog, QApplication, QTabWidget, QDoubleSpinBox)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QFont

from ..engine import calibration as CAL
from ..engine import scripting as SC
from .common import (PlotWidget, spin, item, warn, ask, info, parse_float, style_axes,
                     style_legend, fnum)


class CalibrationDialog(QDialog):
    geometryChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Calibración automática del n de Manning")
        self.resize(1250, 740)
        self.result = None
        self._cancel = False
        self._loading = False
        root = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        left = QWidget()
        lv = QVBoxLayout(left)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Calibrar con:"))
        self.cbMode = QComboBox()
        self.cbMode.addItem("Flujo permanente (marcas de crecida / niveles por perfil)", "steady")
        self.cbMode.addItem("Flujo no permanente (hidrogramas de nivel medidos)", "unsteady")
        self.cbMode.currentIndexChanged.connect(self._mode_changed)
        hb.addWidget(self.cbMode, 1)
        lv.addLayout(hb)
        gb = QGroupBox("Observaciones")
        gl = QVBoxLayout(gb)
        self.tbl = QTableWidget(0, 5)
        self.tbl.verticalHeader().setDefaultSectionSize(24)
        gl.addWidget(self.tbl)
        hb = QHBoxLayout()
        for t, fn in (("Agregar", self.add_row), ("Quitar", self.del_row),
                      ("Importar CSV...", self.import_csv)):
            b = QPushButton(t)
            b.clicked.connect(fn)
            hb.addWidget(b)
            if t == "Importar CSV...":
                self.btnCsv = b
        hb.addStretch(1)
        gl.addLayout(hb)
        self.lblObs = QLabel()
        self.lblObs.setWordWrap(True)
        gl.addWidget(self.lblObs)
        lv.addWidget(gb, 1)

        gb = QGroupBox("Qué se ajusta")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Factores para:"), 0, 0)
        self.cbGroups = QComboBox()
        for k, t in CAL.GROUPS.items():
            self.cbGroups.addItem(t, k)
        g.addWidget(self.cbGroups, 0, 1)
        g.addWidget(QLabel("Zonas:"), 1, 0)
        self.cbZones = QComboBox()
        for k, t in CAL.ZONES.items():
            self.cbZones.addItem(t, k)
        g.addWidget(self.cbZones, 1, 1)
        g.addWidget(QLabel("Factor mínimo / máximo:"), 2, 0)
        hb = QHBoxLayout()
        self.spMin = spin(0.5, 0.05, 1.0, 2, 0.05)
        self.spMax = spin(2.0, 1.0, 10.0, 2, 0.1)
        hb.addWidget(self.spMin)
        hb.addWidget(self.spMax)
        g.addLayout(hb, 2, 1)
        g.addWidget(QLabel("Máximo de corridas:"), 3, 0)
        self.spRuns = QSpinBox()
        self.spRuns.setRange(5, 1000)
        g.addWidget(self.spRuns, 3, 1)
        lb = QLabel("<i>Cada factor multiplica el n de todas las secciones del grupo: se "
                    "conservan las diferencias entre secciones.</i>")
        lb.setWordWrap(True)
        g.addWidget(lb, 4, 0, 1, 2)
        lv.addWidget(gb)
        hb = QHBoxLayout()
        self.btnRun = QPushButton("CALIBRAR")
        f = QFont()
        f.setBold(True)
        self.btnRun.setFont(f)
        self.btnRun.clicked.connect(self.run)
        hb.addWidget(self.btnRun)
        self.btnStop = QPushButton("Detener")
        self.btnStop.setEnabled(False)
        self.btnStop.clicked.connect(lambda: setattr(self, "_cancel", True))
        hb.addWidget(self.btnStop)
        self.btnApply = QPushButton("Aplicar n calibrados")
        self.btnApply.setEnabled(False)
        self.btnApply.clicked.connect(self.apply)
        hb.addWidget(self.btnApply)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        lv.addLayout(hb)
        for sb in left.findChildren(QDoubleSpinBox):
            sb.setMinimumWidth(80)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.tabs = QTabWidget()
        self.plot = PlotWidget()
        self.tabs.addTab(self.plot, "Observado vs. calculado")
        self.tblRes = QTableWidget(0, 4)
        self.tblRes.setHorizontalHeaderLabels(["Observación", "Observado", "Antes (error)",
                                               "Calibrado (error)"])
        hh = self.tblRes.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.tabs.addTab(self.tblRes, "Tabla")
        rv.addWidget(self.tabs, 3)
        self.lblRes = QLabel()
        self.lblRes.setWordWrap(True)
        rv.addWidget(self.lblRes)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        rv.addWidget(self.log, 1)
        split.addWidget(right)
        split.setSizes([700, 600])
        self.refresh()

    @property
    def project(self):
        return self.main.project

    # ------------------------------------------------------------ tabla
    def _headers(self):
        u = "m" if self.project.units == "SI" else "ft"
        if self.cbMode.currentData() == "steady":
            return ["Tramo", "RS", "Perfil", "W.S. observado (%s)" % u, "Peso"]
        return ["Tramo", "RS", "Hidrograma de nivel", "Filas", "Peso"]

    def _reach_combo(self, key=None):
        cb = QComboBox()
        for r in self.project.reaches:
            cb.addItem(r.label, r.key)
        if key is not None:
            cb.setCurrentIndex(max(cb.findData(key), 0))
        return cb

    def _rs_combo(self, reach_key, rs=None):
        cb = QComboBox()
        cb.setEditable(True)
        r = self.project.reach_by_key(reach_key)
        for x in (r.xs if r else []):
            cb.addItem(x.rs_label(), x.rs)
        if rs is not None:
            i = cb.findData(float(rs))
            if i >= 0:
                cb.setCurrentIndex(i)
            else:
                cb.setEditText("%g" % rs)
        return cb

    def add_row(self, o=None):
        if not self.project.reaches:
            return
        o = o or {"reach": self.project.reaches[0].key, "rs": None,
                  "profile": self.project.profiles[-1], "ws": None, "weight": 1.0,
                  "table": []}
        i = self.tbl.rowCount()
        self.tbl.insertRow(i)
        cbR = self._reach_combo(o.get("reach"))
        self.tbl.setCellWidget(i, 0, cbR)
        self.tbl.setCellWidget(i, 1, self._rs_combo(cbR.currentData(), o.get("rs")))
        cbR.currentIndexChanged.connect(lambda *_, c=cbR: self._reach_changed(c))
        if self.cbMode.currentData() == "steady":
            cbP = QComboBox()
            cbP.addItems(self.project.profiles)
            if o.get("profile") in self.project.profiles:
                cbP.setCurrentText(o["profile"])
            self.tbl.setCellWidget(i, 2, cbP)
            self.tbl.setItem(i, 3, item("" if o.get("ws") is None else "%.3f" % o["ws"]))
        else:
            b = QPushButton("Editar tabla...")
            b.setProperty("table", copy.deepcopy(o.get("table") or []))
            b.clicked.connect(lambda *_, bb=b: self._edit_table(bb))
            self.tbl.setCellWidget(i, 2, b)
            self.tbl.setItem(i, 3, item(str(len(o.get("table") or [])), False))
        self.tbl.setItem(i, 4, item("%g" % float(o.get("weight", 1.0) or 1.0)))

    def _row_of(self, w):
        for i in range(self.tbl.rowCount()):
            for c in range(3):
                if self.tbl.cellWidget(i, c) is w:
                    return i
        return -1

    def _reach_changed(self, cb):
        i = self._row_of(cb)
        if i >= 0:
            self.tbl.setCellWidget(i, 1, self._rs_combo(cb.currentData()))

    def _edit_table(self, b):
        from .unsteady_gui import TableDialog
        i = self._row_of(b)
        dlg = TableDialog(self, "Hidrograma de nivel observado", "stage_hydrograph",
                          b.property("table") or [], self.project,
                          "Tiempo en horas desde el inicio de la simulación y nivel medido.")
        if dlg.exec():
            b.setProperty("table", dlg.rows)
            if i >= 0:
                self.tbl.setItem(i, 3, item(str(len(dlg.rows)), False))

    def del_row(self):
        r = self.tbl.currentRow()
        if r >= 0:
            self.tbl.removeRow(r)

    def _read(self):
        steady = self.cbMode.currentData() == "steady"
        obs = []
        for i in range(self.tbl.rowCount()):
            cbR, cbS = self.tbl.cellWidget(i, 0), self.tbl.cellWidget(i, 1)
            try:
                k = cbS.findText(cbS.currentText())
                rs = cbS.itemData(k) if k >= 0 else parse_float(cbS.currentText())
                wt = parse_float(self.tbl.item(i, 4).text() if self.tbl.item(i, 4) else "1")
            except ValueError:
                raise ValueError("Valor no numérico en la observación %d." % (i + 1))
            if rs is None:
                raise ValueError("Falta la RS en la observación %d." % (i + 1))
            o = {"reach": cbR.currentData(), "rs": float(rs), "weight": wt or 1.0}
            if steady:
                it = self.tbl.item(i, 3)
                try:
                    ws = parse_float(it.text() if it else "")
                except ValueError:
                    raise ValueError("Nivel no numérico en la observación %d." % (i + 1))
                if ws is None:
                    raise ValueError("Falta el nivel observado en la fila %d." % (i + 1))
                o.update(profile=self.tbl.cellWidget(i, 2).currentText(), ws=ws)
            else:
                o["table"] = self.tbl.cellWidget(i, 2).property("table") or []
            obs.append(o)
        cal = {"mode": self.cbMode.currentData(), "groups": self.cbGroups.currentData(),
               "zones": self.cbZones.currentData(), "fmin": self.spMin.value(),
               "fmax": self.spMax.value(), "max_runs": self.spRuns.value(),
               "observations": obs}
        return cal

    def _fill_table(self, obs):
        self.tbl.setRowCount(0)
        self.tbl.setColumnCount(5)
        self.tbl.setHorizontalHeaderLabels(self._headers())
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 115), (2, 120), (3, 140), (4, 55)):
            self.tbl.setColumnWidth(c, w)
        for o in obs:
            self.add_row(o)
        steady = self.cbMode.currentData() == "steady"
        self.btnCsv.setEnabled(steady)
        self.lblObs.setText(
            "<i>Niveles medidos (marcas de crecida, limnímetros) para un perfil de caudal "
            "conocido. Importar CSV: columnas tramo;rs;perfil;ws[;peso].</i>" if steady else
            "<i>Hidrograma de nivel medido en una sección durante la crecida que simula el "
            "flujo no permanente (tiempo en horas desde el inicio).</i>")

    def _mode_changed(self, *_):
        if self._loading:
            return
        keep = self.project.calibration.get("observations_" + self.cbMode.currentData(), [])
        self._fill_table(keep)

    # ------------------------------------------------------------ cargar
    def refresh(self):
        self._loading = True
        c = self.project.calibration
        self.cbMode.setCurrentIndex(max(self.cbMode.findData(c.get("mode", "steady")), 0))
        self.cbGroups.setCurrentIndex(max(self.cbGroups.findData(c.get("groups")), 0))
        self.cbZones.setCurrentIndex(max(self.cbZones.findData(c.get("zones")), 0))
        self.spMin.setValue(float(c.get("fmin", 0.5)))
        self.spMax.setValue(float(c.get("fmax", 2.0)))
        self.spRuns.setValue(int(c.get("max_runs", 60)))
        self._fill_table(c.get("observations", []))
        self._loading = False

    def commit(self):
        try:
            cal = self._read()
        except ValueError as e:
            warn(self, str(e))
            return None
        c = self.project.calibration
        old = copy.deepcopy(c)
        c.update(cal)
        c["observations_" + cal["mode"]] = copy.deepcopy(cal["observations"])
        if c != old:
            self.project.modified = True
        return cal

    def import_csv(self):
        fn, _ = QFileDialog.getOpenFileName(self, "Observaciones (CSV)", "", "CSV (*.csv *.txt)")
        if not fn:
            return
        try:
            obs = SC.read_observations_csv(fn, self.project)
        except (ValueError, OSError) as e:
            warn(self, "No se pudo leer el archivo:\n%s" % e)
            return
        for o in obs:
            self.add_row(o)
        info(self, "Se importaron %d observaciones." % len(obs))

    # ------------------------------------------------------------ calcular
    def run(self):
        cal = self.commit()
        if cal is None:
            return
        self.log.clear()
        self._cancel = False
        self.btnRun.setEnabled(False)
        self.btnStop.setEnabled(True)
        self.btnApply.setEnabled(False)

        def say(t):
            self.log.appendPlainText(t)
            QApplication.processEvents()
        try:
            self.result = CAL.calibrate(self.project, cal, say, lambda: self._cancel)
        except ValueError as e:
            self.result = None
            warn(self, str(e))
        finally:
            self.btnRun.setEnabled(True)
            self.btnStop.setEnabled(False)
        if self.result:
            self.btnApply.setEnabled(True)
            self.show_result()

    def show_result(self):
        res = self.result
        u = "m" if self.project.units == "SI" else "ft"
        lines = []
        for g, (fc, fo) in res["factors"].items():
            name = "Todo el modelo" if g == "*" else self.project.reach_by_key(g).label
            keys = [r.key for r in self.project.reaches] if g == "*" else [g]
            nr = [res["n_range"][k] for k in keys]
            lines.append("<b>%s</b>: cauce × %.3f (n %.4f–%.4f), planicies × %.3f "
                         "(n %.4f–%.4f)" % (name, fc, min(a[0] for a in nr),
                                            max(a[1] for a in nr), fo,
                                            min(a[2] for a in nr), max(a[3] for a in nr)))
        b, a = res["before"], res["after"]
        self.lblRes.setText(
            "<b>RMSE</b> %.3f → <b>%.3f %s</b> &nbsp; sesgo %+.3f → %+.3f &nbsp; error máx. "
            "%.3f → %.3f &nbsp; (%d corridas)<br>%s%s"
            % (b["rmse"], a["rmse"], u, b["bias"], a["bias"], b["max_abs"], a["max_abs"],
               res["runs"], "<br>".join(lines),
               "<br><font color='#c62828'>Un factor quedó en el límite: revise las "
               "observaciones o los caudales.</font>" if res["at_bounds"] else ""))
        T = res["table"]
        self.tblRes.setRowCount(len(T))
        for i, row in enumerate(T):
            vals = (row["label"], fnum(row["obs"], 3),
                    "%s (%+.3f)" % (fnum(row["before"], 3), row["before"] - row["obs"])
                    if row["before"] is not None else "",
                    "%s (%+.3f)" % (fnum(row["after"], 3), row["after"] - row["obs"])
                    if row["after"] is not None else "")
            for c, v in enumerate(vals):
                self.tblRes.setItem(i, c, item(v, False, c > 0))
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        ob = np.array([r["obs"] for r in T])
        bf = np.array([r["before"] if r["before"] is not None else np.nan for r in T])
        af = np.array([r["after"] if r["after"] is not None else np.nan for r in T])
        lo = np.nanmin(np.concatenate([ob, bf, af]))
        hi = np.nanmax(np.concatenate([ob, bf, af]))
        pad = 0.05 * (hi - lo + 0.1)
        ax.plot([lo - pad, hi + pad], [lo - pad, hi + pad], color="#90a4ae", lw=1, ls="--",
                label="1:1 (perfecto)")
        ax.plot(ob, bf, "o", color="#bdbdbd", mec="#757575", ms=6,
                label="Antes (RMSE %.3f)" % b["rmse"])
        ax.plot(ob, af, "o", color="#1565c0", ms=6, label="Calibrado (RMSE %.3f)" % a["rmse"])
        ax.set_xlabel("Nivel observado (%s)" % u)
        ax.set_ylabel("Nivel calculado (%s)" % u)
        ax.set_aspect("equal", adjustable="datalim")
        style_axes(ax, "Observado vs. calculado", "%d puntos" % len(T))
        style_legend(ax, "upper left")
        self.plot.draw()

    def apply(self):
        if not self.result:
            return
        if not ask(self, "¿Aplicar los n calibrados a todas las secciones del modelo?\n\n"
                         "Se multiplicará el n actual por los factores encontrados. Puede "
                         "deshacerlo volviendo a abrir el proyecto sin guardar."):
            return
        CAL.apply_factors(self.project, self.result["factors"])
        self.btnApply.setEnabled(False)
        self.geometryChanged.emit()
        self.main.update_info()
        info(self, "n calibrados aplicados. Vuelva a calcular (F5 / F6) para ver los "
                   "resultados.")

    def closeEvent(self, ev):
        self.commit()
        super().closeEvent(ev)


SCRIPT_HELP = r'''# ----- QMachine-Water desde la consola de Python de QGIS (Complementos → Consola de Python) -----
from QMachine_Water.engine import scripting as qr

p = qr.load(r"C:/proyectos/mi_rio.qras")      # o: p = qr.current_project() (el abierto)
qr.run_steady(p)                               # flujo permanente (F5)
filas = qr.results_table(p, profile="Q300")    # lista de dicts: tramo, rs, ws, vel, froude...
qr.export_csv(filas, r"C:/proyectos/Q300.csv") # se abre directo en Excel

# Escenarios sin tocar el proyecto: caudal +20 %, n +10 %
for f in qr.sweep(p, "flow_factor", [1.0, 1.2], rs=975):
    print(f["value"], f["profile"], round(f["ws"], 3))
for f in qr.sweep(p, "n_factor", [0.9, 1.0, 1.1], rs=975):
    print(f["value"], f["profile"], round(f["ws"], 3))

# Flujo no permanente e hidrograma en una sección
qr.run_unsteady(p)
t, q, z = qr.hydrograph(p, "Tramo 1", 975)

# Calibrar el n con marcas de crecida (CSV: tramo;rs;perfil;ws)
obs = qr.read_observations_csv(r"C:/proyectos/marcas.csv", p)
res = qr.calibrate(p, obs, zones="both", apply=True, log=print)
qr.save(p, r"C:/proyectos/mi_rio_calibrado.qras")

# Sedimentos (lecho móvil): 10 días con la cuenca aportando 50 % más de lo que el río lleva
res = qr.run_sediment(p, inflow={"type": "equilibrium", "factor": 1.5},
                      series=[{"duration_h": 240, "q": 120.0}], log=print)
qr.export_csv(qr.sediment_table(p), r"C:/proyectos/lecho_final.csv")

# Flujo de detritos (Voellmy) o de barro (Bingham) con los datos de flujo no permanente
qr.set_fluid(p, "voellmy", mu=0.10, xi=500.0)      # o "bingham", cv=0.45, material="aspen1"
qr.run_unsteady(p, log=print)
qr.export_csv(qr.debris_table(p), r"C:/proyectos/detritos.csv")

# ----- Línea de comandos (sin abrir QGIS), desde la carpeta "plugins" del perfil -----
#   python -m QMachine_Water.engine.cli info      mi_rio.qras
#   python -m QMachine_Water.engine.cli run       mi_rio.qras --csv resultados.csv
#   python -m QMachine_Water.engine.cli run       mi_rio.qras --unsteady --save
#   python -m QMachine_Water.engine.cli calibrate mi_rio.qras marcas.csv --zones both --save cal.qras
#   python -m QMachine_Water.engine.cli sweep     mi_rio.qras --param flow_factor --values 0.8 1 1.2 --rs 975
#   python -m QMachine_Water.engine.cli sediment  mi_rio.qras --clear-water --csv lecho.csv
#   python -m QMachine_Water.engine.cli run       quebrada.qras --unsteady --fluid bingham --cv 0.45
# Use el Python de QGIS (OSGeo4W Shell o python-qgis.bat) o cualquier Python con NumPy.
'''


class ScriptingHelp(QDialog):
    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Scripting: QMachine-Water desde Python y la línea de comandos")
        self.resize(900, 640)
        v = QVBoxLayout(self)
        lb = QLabel("Todo el motor de QMachine-Water se puede usar sin ventanas: para correr muchos "
                    "escenarios, automatizar informes o calcular en otro PC. El proyecto "
                    "abierto en la ventana principal es <b>qr.current_project()</b> en la "
                    "consola de Python de QGIS.")
        lb.setWordWrap(True)
        v.addWidget(lb)
        self.ed = QPlainTextEdit(SCRIPT_HELP)
        self.ed.setReadOnly(True)
        self.ed.setFont(QFont("Consolas", 10))
        v.addWidget(self.ed, 1)
        hb = QHBoxLayout()
        b = QPushButton("Copiar")
        b.clicked.connect(lambda: QApplication.clipboard().setText(self.ed.toPlainText()))
        hb.addWidget(b)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)
