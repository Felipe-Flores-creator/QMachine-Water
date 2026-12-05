# -*- coding: utf-8 -*-
"""Clase principal del plugin QMachine-Water para QGIS."""
import os

from .gui.common import QAction, icon, PLUGIN_DIR
from qgis.PyQt.QtGui import QIcon


class QMachineWaterPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.menu = "&QMachine-Water"
        self.actions = []
        self.toolbar = None
        self.main = None

    def _add(self, ic, text, slot, toolbar=True):
        a = QAction(ic, text, self.iface.mainWindow())
        a.triggered.connect(slot)
        self.iface.addPluginToMenu(self.menu, a)
        if toolbar:
            self.toolbar.addAction(a)
        self.actions.append(a)
        return a

    def initGui(self):
        self.toolbar = self.iface.addToolBar("QMachine-Water")
        self.toolbar.setObjectName("QMachineWater_toolbar")
        self._add(QIcon(os.path.join(PLUGIN_DIR, "icon.svg")), "QMachine-Water (ventana principal)",
                  self.run)
        self._add(icon("geometry"), "Datos geométricos", lambda: self._go("show_geometry"))
        self._add(icon("flow"), "Datos de flujo permanente", lambda: self._go("show_flow"))
        self._add(icon("run"), "Análisis de flujo permanente", lambda: self._go("show_run"))
        self._add(icon("uflow"), "Datos de flujo no permanente", lambda: self._go("show_uflow"),
                  False)
        self._add(icon("urun"), "Análisis de flujo no permanente (crecidas, roturas de presa)",
                  lambda: self._go("show_urun"))
        self._add(icon("hydro"), "Hidrogramas y animación", lambda: self._go("show_hydro"))
        self._add(icon("xsplot"), "Secciones transversales", lambda: self._go("show_xs"))
        self._add(icon("profile"), "Perfil longitudinal", lambda: self._go("show_profile"))
        self._add(icon("mapper"), "RAS Mapper", lambda: self._go("show_mapper"))
        self._add(icon("junction"), "Uniones entre tramos", lambda: self._go("show_junctions"),
                  False)
        self._add(icon("weir"), "Estructuras en línea (vertederos / compuertas)",
                  lambda: self._go("show_structures"), False)
        self._add(icon("design"), "Herramientas de diseño hidráulico",
                  lambda: self._go("show_design"))

    def unload(self):
        for a in self.actions:
            self.iface.removePluginMenu(self.menu, a)
        self.actions = []
        if self.toolbar is not None:
            self.toolbar.deleteLater()
            self.toolbar = None
        if self.main is not None:
            try:
                self.main.clear_highlight()
                for w in self.main.windows.values():
                    w.close()
                self.main.close()
                self.main.deleteLater()
            except RuntimeError:
                pass
            self.main = None

    def _ensure(self):
        if self.main is None:
            from .gui.main_window import QRasMainWindow
            self.main = QRasMainWindow(self.iface, self.iface.mainWindow())
        return self.main

    def run(self):
        m = self._ensure()
        m.show()
        m.raise_()
        m.activateWindow()

    def _go(self, method):
        self.run()
        getattr(self.main, method)()
