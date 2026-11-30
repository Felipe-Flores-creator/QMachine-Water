# -*- coding: utf-8 -*-
"""Ventana 'Steady Flow Analysis' (plan y cálculo)."""
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGroupBox, QRadioButton, QLabel,
    QLineEdit, QPushButton, QPlainTextEdit, QSpinBox, QApplication, QGridLayout)

from .common import spin, icon


class RunDialog(QDialog):
    computed = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Análisis de Flujo Permanente")
        self.resize(720, 560)
        v = QVBoxLayout(self)
        g = QGridLayout()
        g.addWidget(QLabel("Plan:"), 0, 0)
        self.edPlan = QLineEdit()
        g.addWidget(self.edPlan, 0, 1)
        g.addWidget(QLabel("Geometría:"), 1, 0)
        self.lblGeom = QLabel()
        g.addWidget(self.lblGeom, 1, 1)
        g.addWidget(QLabel("Flujo permanente:"), 2, 0)
        self.lblFlow = QLabel()
        g.addWidget(self.lblFlow, 2, 1)
        v.addLayout(g)

        hb = QHBoxLayout()
        gb = QGroupBox("Régimen de flujo")
        gl = QVBoxLayout(gb)
        self.rb = {}
        for k, t in (("subcritical", "Subcrítico"), ("supercritical", "Supercrítico"),
                     ("mixed", "Mixto")):
            self.rb[k] = QRadioButton(t)
            gl.addWidget(self.rb[k])
        hb.addWidget(gb)
        gb = QGroupBox("Opciones de cálculo")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Tolerancia W.S.:"), 0, 0)
        self.spTol = spin(0.003, 0.0001, 1.0, 4, 0.001)
        gl.addWidget(self.spTol, 0, 1)
        gl.addWidget(QLabel("Máx. iteraciones:"), 1, 0)
        self.spIt = QSpinBox()
        self.spIt.setRange(3, 200)
        gl.addWidget(self.spIt, 1, 1)
        hb.addWidget(gb, 1)
        v.addLayout(hb)

        self.btn = QPushButton("  CALCULAR")
        self.btn.setIcon(icon("run"))
        f = self.btn.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 2)
        self.btn.setFont(f)
        self.btn.setMinimumHeight(40)
        self.btn.clicked.connect(self.run)
        v.addWidget(self.btn)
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
        self.refresh()

    def refresh(self):
        p = self.main.project
        self.edPlan.setText(p.plan.get("title", "Plan 1"))
        self.lblGeom.setText("%s  (%d tramos, %d secciones)" %
                             (p.geom_title, len(p.reaches), p.all_xs_count()))
        self.lblFlow.setText("%s  (%d perfiles)" % (p.flow_title, p.n_profiles()))
        self.rb.get(p.plan.get("regime", "subcritical"), self.rb["subcritical"]).setChecked(True)
        tol = p.plan.get("tol") or (0.003 if p.units == "SI" else 0.01)
        self.spTol.setValue(tol)
        self.spIt.setValue(int(p.plan.get("max_iter", 40)))

    def run(self):
        p = self.main.project
        p.plan["title"] = self.edPlan.text() or "Plan 1"
        p.plan["regime"] = next(k for k, r in self.rb.items() if r.isChecked())
        p.plan["tol"] = self.spTol.value()
        p.plan["max_iter"] = self.spIt.value()
        self.log.clear()
        self.btn.setEnabled(False)
        QApplication.processEvents()

        def say(t):
            self.log.appendPlainText(t)
            QApplication.processEvents()
        try:
            ok, msgs = p.compute(say)
        except Exception as e:  # pragma: no cover
            import traceback
            say("ERROR inesperado: %s\n%s" % (e, traceback.format_exc()))
            ok = False
        self.btn.setEnabled(True)
        if ok:
            say("\nCálculo completado. Use el menú Ver para revisar resultados.")
            self.computed.emit()
