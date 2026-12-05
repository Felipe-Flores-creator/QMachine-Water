# -*- coding: utf-8 -*-
"""Ventana principal de QMachine-Water (imitando la ventana principal de HEC-RAS)."""
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QMainWindow, QWidget, QGridLayout, QLabel, QLineEdit, QToolBar, QFileDialog,
    QInputDialog, QPlainTextEdit, QVBoxLayout, QDialog, QHBoxLayout, QPushButton,
    QComboBox, QSizePolicy)

from ..engine.project import (Project, example_project, example_network_project,
                              REGIME_LABELS, APP_NAME)
from .common import QAction, icon, warn, ask, info
from .geometry_editor import GeometryEditor
from .flow_editor import FlowEditor, BoundaryDialog
from .run_dialog import RunDialog
from .results import (XSPlotWindow, ProfilePlotWindow, RatingCurveWindow, XYZWindow,
                      TableWindow)

FILE_FILTER = "Proyecto QMachine-Water (*.qras)"


class ProjectPropsDialog(QDialog):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Propiedades del proyecto")
        self.p = project
        g = QGridLayout(self)
        g.addWidget(QLabel("Título:"), 0, 0)
        self.edT = QLineEdit(project.title)
        g.addWidget(self.edT, 0, 1)
        g.addWidget(QLabel("Unidades:"), 1, 0)
        self.cbU = QComboBox()
        self.cbU.addItem("Sistema Internacional (SI)", "SI")
        self.cbU.addItem("Sistema Inglés (US Customary)", "US")
        self.cbU.setCurrentIndex(0 if project.units == "SI" else 1)
        g.addWidget(self.cbU, 1, 1)
        g.addWidget(QLabel("Título geometría:"), 2, 0)
        self.edG = QLineEdit(project.geom_title)
        g.addWidget(self.edG, 2, 1)
        g.addWidget(QLabel("Descripción:"), 3, 0)
        self.edD = QPlainTextEdit(project.description)
        g.addWidget(self.edD, 3, 1)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Aceptar")
        b.clicked.connect(self.ok)
        hb.addWidget(b)
        b = QPushButton("Cancelar")
        b.clicked.connect(self.reject)
        hb.addWidget(b)
        g.addLayout(hb, 4, 0, 1, 2)

    def ok(self):
        self.p.title = self.edT.text()
        u = self.cbU.currentData()
        if u != self.p.units:
            self.p.units = u
            self.p.results = None
        self.p.geom_title = self.edG.text()
        self.p.description = self.edD.toPlainText()
        self.p.modified = True
        self.accept()


class QRasMainWindow(QMainWindow):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.project = Project()
        self.windows = {}
        self.rubber = None
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon("../icon"))
        self.resize(760, 300)
        self._build_actions()
        self._build_menu()
        self._build_toolbar()
        self._build_central()
        self.update_info()

    # ------------------------------------------------------------- build
    def _act(self, text, slot, ic=None, tip=None, shortcut=None):
        a = QAction(icon(ic), text, self) if ic else QAction(text, self)
        a.triggered.connect(slot)
        if tip:
            a.setToolTip(tip)
            a.setStatusTip(tip)
        if shortcut:
            a.setShortcut(shortcut)
        return a

    def _build_actions(self):
        A = {}
        A["new"] = self._act("Nuevo proyecto", self.new_project, "new", "Nuevo proyecto", "Ctrl+N")
        A["open"] = self._act("Abrir proyecto...", self.open_project, "open", "Abrir proyecto", "Ctrl+O")
        A["save"] = self._act("Guardar proyecto", self.save_project, "save", "Guardar proyecto", "Ctrl+S")
        A["saveas"] = self._act("Guardar proyecto como...", self.save_project_as)
        A["example"] = self._act("Cargar proyecto de ejemplo", self.load_example)
        A["example2"] = self._act("Cargar ejemplo de red (unión + vertedero)",
                                  self.load_example_network)
        A["props"] = self._act("Propiedades del proyecto / unidades...", self.edit_props)
        A["close"] = self._act("Cerrar ventana", self.close)
        A["geom"] = self._act("Datos geométricos...", self.show_geometry, "geometry",
                              "Editar/ingresar datos geométricos")
        A["flow"] = self._act("Datos de flujo permanente...", self.show_flow, "flow",
                              "Editar/ingresar datos de flujo permanente")
        A["bcs"] = self._act("Condiciones de borde...", self.show_bcs)
        A["uflow"] = self._act("Datos de flujo no permanente...", self.show_uflow, "uflow",
                               "Hidrogramas, condiciones de borde y opciones del flujo "
                               "no permanente")
        A["hydrology"] = self._act("Hidrología (lluvia–caudal)...", self.show_hydrology, "rain",
                                   "Tormenta de diseño y subcuencas: genera los hidrogramas "
                                   "del flujo no permanente")
        A["junctions"] = self._act("Uniones entre tramos...", self.show_junctions, "junction",
                                   "Uniones entre tramos (confluencias y bifurcaciones)")
        A["structures"] = self._act("Estructuras en línea (vertederos / compuertas)...",
                                    self.show_structures, "weir",
                                    "Estructuras en línea: vertederos y compuertas")
        A["crossings"] = self._act("Puentes y alcantarillas...", self.show_crossings, "bridge",
                                   "Puentes (energía, Yarnell, presión) y alcantarillas "
                                   "(FHWA HDS-5)")
        A["calibration"] = self._act("Calibración automática de n...", self.show_calibration,
                                     "calib", "Ajusta el n de Manning a niveles observados")
        A["sediment"] = self._act("Transporte de sedimentos (lecho móvil)...",
                                  self.show_sediment, "sediment",
                                  "Erosión y depósito del lecho en el tiempo (Exner): "
                                  "agradación, degradación y acorazamiento")
        A["scripting"] = self._act("Scripting (Python y línea de comandos)...",
                                   self.show_scripting)
        A["design"] = self._act("Herramientas de diseño hidráulico...", self.show_design,
                                "design", "Socavación en puentes, canal uniforme y sedimentos")
        A["run"] = self._act("Análisis de flujo permanente...", self.show_run, "run",
                             "Ejecutar análisis de flujo permanente", "F5")
        A["urun"] = self._act("Análisis de flujo no permanente...", self.show_urun, "urun",
                              "Ejecutar la simulación de flujo no permanente "
                              "(crecidas, roturas de presa)", "F6")
        A["hydro"] = self._act("Hidrogramas y animación...", self.show_hydro, "hydro",
                               "Hidrogramas en cada sección y animación del perfil en el "
                               "tiempo")
        A["xs"] = self._act("Secciones transversales...", self.show_xs, "xsplot",
                            "Ver secciones transversales")
        A["profile"] = self._act("Perfiles longitudinales...", self.show_profile, "profile",
                                 "Ver perfiles longitudinales")
        A["rating"] = self._act("Curvas de descarga...", self.show_rating, "rating",
                                "Ver curvas de descarga")
        A["xyz"] = self._act("Perspectiva X-Y-Z...", self.show_xyz, "xyz",
                             "Ver gráfico de perspectiva X-Y-Z")
        A["table"] = self._act("Tablas de resultados...", self.show_table, "table",
                               "Ver tablas de resultados")
        A["summary"] = self._act("Resumen de errores, advertencias y notas...",
                                 self.show_summary, "summary", "Errores, advertencias y notas")
        A["mapper"] = self._act("RAS Mapper...", self.show_mapper, "mapper",
                                "RAS Mapper: geometría GIS y mapas de inundación")
        A["showgeom"] = self._act("Mostrar geometría en el mapa", self.show_geom_on_map)
        A["about"] = self._act("Acerca de QMachine-Water...", self.about)
        self.A = A

    def _build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("&Archivo")
        for k in ("new", "open", "save", "saveas", None, "example", "example2", "props", None,
                  "close"):
            m.addSeparator() if k is None else m.addAction(self.A[k])
        m = mb.addMenu("&Editar")
        for k in ("geom", "junctions", "structures", "crossings", None, "flow", "bcs", None,
                  "hydrology", "uflow"):
            m.addSeparator() if k is None else m.addAction(self.A[k])
        m = mb.addMenu("&Ejecutar")
        m.addAction(self.A["run"])
        m.addAction(self.A["urun"])
        m.addAction(self.A["sediment"])
        m.addSeparator()
        m.addAction(self.A["calibration"])
        m.addAction(self.A["design"])
        m = mb.addMenu("&Ver")
        for k in ("xs", "profile", "rating", "xyz", "hydro", None, "table", "summary"):
            m.addSeparator() if k is None else m.addAction(self.A[k])
        m = mb.addMenu("&GIS")
        m.addAction(self.A["mapper"])
        m.addAction(self.A["showgeom"])
        m = mb.addMenu("Ay&uda")
        m.addAction(self.A["scripting"])
        m.addAction(self.A["about"])

    def _build_toolbar(self):
        tb = QToolBar(APP_NAME)
        tb.setMovable(False)
        tb.setIconSize(tb.iconSize() * 1.3)
        for k in ("new", "open", "save", None, "geom", "junctions", "structures", "crossings",
                  "flow", "hydrology",
                  "uflow", None, "run", "urun", "sediment", "design", None, "xs", "profile", "rating",
                  "xyz", "hydro", "table", "summary", None, "mapper"):
            tb.addSeparator() if k is None else tb.addAction(self.A[k])
        self.addToolBar(tb)

    def _build_central(self):
        w = QWidget()
        g = QGridLayout(w)
        bold = QFont()
        bold.setBold(True)
        self.lbl = {}
        rows = (("project", "Proyecto:"), ("plan", "Plan:"), ("geom", "Geometría:"),
                ("flow", "Flujo permanente:"), ("uflow", "Flujo no permanente:"),
                ("results", "Resultados:"), ("sed", "Sedimentos:"),
                ("desc", "Descripción:"))
        for i, (k, t) in enumerate(rows):
            l = QLabel(t)
            l.setFont(bold)
            g.addWidget(l, i, 0, Qt.AlignmentFlag.AlignTop)
            e = QLineEdit()
            e.setReadOnly(True)
            g.addWidget(e, i, 1)
            self.lbl[k] = e
        self.lblFile = QLabel()
        self.lblFile.setStyleSheet("color:#555")
        g.addWidget(self.lblFile, len(rows), 0, 1, 2)
        self.lblUnits = QLabel()
        self.lblUnits.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lblUnits.setFont(bold)
        g.addWidget(self.lblUnits, len(rows) + 1, 1)
        self.setCentralWidget(w)
        self.statusBar().showMessage("Listo")

    # ------------------------------------------------------------ status
    def ulen(self):
        return "m" if self.project.units == "SI" else "ft"

    def update_info(self):
        p = self.project
        self.lbl["project"].setText(p.title)
        self.lbl["plan"].setText("%s  (%s)" % (p.plan.get("title", ""),
                                               REGIME_LABELS.get(p.plan.get("regime"), "")))
        nst = sum(len(r.structures) for r in p.reaches)
        extra = ""
        if p.junctions:
            extra += ", %d unión(es)" % len(p.junctions)
        if nst:
            extra += ", %d estructura(s)" % nst
        self.lbl["geom"].setText("%s  –  %d tramo(s), %d secciones%s" %
                                 (p.geom_title, len(p.reaches), p.all_xs_count(), extra))
        self.lbl["flow"].setText("%s  –  %d perfil(es): %s" %
                                 (p.flow_title, p.n_profiles(), ", ".join(p.profiles)))
        U = p.unsteady
        nbc = sum(1 for bc in U.get("bcs", {}).values() for v in bc.values() if v)
        self.lbl["uflow"].setText("%s  –  %g h, %d condición(es) de borde, %d caudal(es) "
                                  "lateral(es)" % (U.get("title", ""), U.get("duration_h", 0),
                                                   nbc, len(U.get("lateral", []))) +
                                  {"bingham": "  ·  fluido: barro (Bingham)",
                                   "voellmy": "  ·  fluido: detritos (Voellmy)"}.get(
                                      (U.get("rheology") or {}).get("type"), ""))
        if p.results:
            nw = sum(1 for m in p.results.get("messages", []) if m[0] == "warn")
            kind = ("No permanente" if p.results.get("kind") == "unsteady"
                    else "Permanente")
            self.lbl["results"].setText("%s, calculado %s  –  %d advertencia(s)" %
                                        (kind, p.results.get("time", "")[:19].replace("T", " "),
                                         nw))
        else:
            self.lbl["results"].setText("(sin resultados)")
        sr = p.sed_results
        if sr and sr.get("times_h"):
            b = sr.get("balance", {})
            vu = "m³" if sr.get("units") == "SI" else "ft³"
            self.lbl["sed"].setText("%g h simuladas  –  entra %.0f %s, sale %.0f %s, queda en "
                                    "el lecho %+.0f %s" % (sr["times_h"][-1], b.get("in", 0),
                                                            vu, b.get("out", 0), vu,
                                                            b.get("stored", 0), vu))
        else:
            self.lbl["sed"].setText("(sin cálculo de sedimentos)")
        self.lbl["desc"].setText(p.description)
        self.lblFile.setText("Archivo: %s%s" % (p.file_path or "(no guardado)",
                                                "  *modificado*" if p.modified else ""))
        self.lblUnits.setText("Unidades SI (métricas)" if p.units == "SI"
                              else "Unidades US Customary")
        self.setWindowTitle("%s – %s%s" % (APP_NAME, p.title, " *" if p.modified else ""))

    def refresh_windows(self):
        for k, w in list(self.windows.items()):
            try:
                if hasattr(w, "refresh"):
                    w.refresh()
            except RuntimeError:
                del self.windows[k]
        self.update_info()

    def _window(self, key, cls):
        w = self.windows.get(key)
        try:
            if w is not None:
                w.isVisible()
        except RuntimeError:
            w = None
        if w is None:
            w = cls(self, self)
            w.setWindowFlags(w.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
            self.windows[key] = w
            for sig in ("geometryChanged", "flowChanged", "computed", "geometryImported"):
                if hasattr(w, sig):
                    getattr(w, sig).connect(self.on_data_changed)
        else:
            if hasattr(w, "refresh"):
                w.refresh()
        w.show()
        w.raise_()
        w.activateWindow()
        return w

    def on_data_changed(self):
        sender = self.sender()
        for k, w in list(self.windows.items()):
            if w is sender:
                continue
            try:
                if hasattr(w, "refresh"):
                    w.refresh()
            except RuntimeError:
                del self.windows[k]
        self.update_info()

    # ------------------------------------------------------------- files
    def confirm_discard(self):
        if not self.project.modified:
            return True
        return ask(self, "El proyecto actual tiene cambios sin guardar. ¿Descartarlos?")

    def set_project(self, p):
        for w in self.windows.values():
            try:
                w.close()
            except RuntimeError:
                pass
        self.windows = {}
        self.clear_highlight()
        self.project = p
        self.update_info()

    def new_project(self):
        if not self.confirm_discard():
            return
        t, ok = QInputDialog.getText(self, "Nuevo proyecto", "Título del proyecto:",
                                     text="Nuevo proyecto")
        if not ok:
            return
        p = Project()
        p.title = t or "Nuevo proyecto"
        try:
            from qgis.core import QgsProject
            crs = QgsProject.instance().crs()
            if crs.isValid():
                p.crs = crs.authid() or crs.toWkt()
        except Exception:
            pass
        self.set_project(p)

    def open_project(self):
        if not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Abrir proyecto QMachine-Water", "", FILE_FILTER)
        if not path:
            return
        try:
            self.set_project(Project.load(path))
        except Exception as e:
            warn(self, "No se pudo abrir el proyecto:\n%s" % e)

    def save_project(self):
        if not self.project.file_path:
            return self.save_project_as()
        try:
            self._commit_editors()
            self.project.save()
        except Exception as e:
            warn(self, "No se pudo guardar:\n%s" % e)
            return False
        self.update_info()
        self.statusBar().showMessage("Proyecto guardado", 4000)
        return True

    def save_project_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Guardar proyecto QMachine-Water",
                                              self.project.file_path or "", FILE_FILTER)
        if not path:
            return False
        if not path.lower().endswith(".qras"):
            path += ".qras"
        self.project.file_path = path
        return self.save_project()

    def _commit_editors(self):
        g = self.windows.get("geom")
        if g is not None:
            try:
                g.commit(False)
            except RuntimeError:
                pass

    def load_example(self):
        if not self.confirm_discard():
            return
        p = example_project()
        p.modified = True
        self.set_project(p)
        info(self, "Proyecto de ejemplo cargado (río sintético sin MDE).\n"
                   "Pruebe: Ejecutar > Análisis de flujo permanente y luego los gráficos.")

    def load_example_network(self):
        if not self.confirm_discard():
            return
        p = example_network_project()
        p.modified = True
        self.set_project(p)
        info(self, "Ejemplo de red cargado: Río Principal (Alto y Bajo) y Estero Afluente que se "
                   "juntan en la unión J1, con un vertedero con compuerta en el tramo Bajo.<br><br>"
                   "Pruebe F5 y luego Ver > Perfiles longitudinales con 'Seguir aguas abajo "
                   "por las uniones'.")

    def edit_props(self):
        if ProjectPropsDialog(self.project, self).exec():
            self.refresh_windows()

    # ------------------------------------------------------------ windows
    def show_geometry(self):
        self._window("geom", GeometryEditor)

    def show_junctions(self):
        if len(self.project.reaches) < 2:
            warn(self, "Se necesitan al menos 2 tramos para definir uniones.")
            return
        from .network_dialogs import JunctionDialog
        self._window("junctions", JunctionDialog)

    def show_structures(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        from .network_dialogs import InlineStructureDialog
        self._window("structures", InlineStructureDialog)

    def show_calibration(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        from .calibration_gui import CalibrationDialog
        self._window("calibration", CalibrationDialog)

    def show_sediment(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        from .sediment_gui import SedimentDialog
        self._window("sediment", SedimentDialog)

    def show_scripting(self):
        from .calibration_gui import ScriptingHelp
        self._window("scripting", ScriptingHelp)

    def show_hydrology(self):
        from .hydrology_gui import HydrologyDialog
        self._window("hydrology", HydrologyDialog)

    def show_crossings(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        from .crossing_dialogs import CrossingDialog
        self._window("crossings", CrossingDialog)

    def show_design(self):
        from .design_tools import DesignToolsWindow
        w = self._window("design", DesignToolsWindow)
        w.refresh()

    def show_flow(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        self._window("flow", FlowEditor)

    def show_bcs(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría.")
            return
        BoundaryDialog(self.project, self).exec()
        self.update_info()

    def show_run(self):
        self._commit_editors()
        fl = self.windows.get("flow")
        if fl is not None:
            try:
                if fl.isVisible() and not fl.apply():
                    return
            except RuntimeError:
                pass
        self._window("run", RunDialog)

    def show_uflow(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        from .unsteady_gui import UnsteadyFlowEditor
        self._window("uflow", UnsteadyFlowEditor)

    def show_urun(self):
        if not self.project.reaches:
            warn(self, "Primero defina la geometría (tramos y secciones).")
            return
        self._commit_editors()
        w = self.windows.get("uflow")
        if w is not None:
            try:
                if w.isVisible() and not w.apply(True):
                    return
            except RuntimeError:
                pass
        from .unsteady_gui import UnsteadyRunDialog
        self._window("urun", UnsteadyRunDialog)

    def show_hydro(self):
        if not self.project.reaches:
            return
        from .unsteady_gui import HydrographWindow
        self._window("hydro", HydrographWindow)

    def _need_results(self):
        if not self.project.results:
            warn(self, "No hay resultados. Ejecute primero el análisis de flujo permanente.")
            return False
        return True

    def show_xs(self):
        if self.project.reaches:
            self._window("xs", XSPlotWindow)

    def show_profile(self):
        if self.project.reaches:
            self._window("profile", ProfilePlotWindow)

    def show_rating(self):
        if self._need_results():
            self._window("rating", RatingCurveWindow)

    def show_xyz(self):
        if self.project.reaches:
            self._window("xyz", XYZWindow)

    def show_table(self):
        if self._need_results():
            self._window("table", TableWindow)

    def show_summary(self):
        if self._need_results():
            w = self._window("table", TableWindow)
            w.cbTable.setCurrentIndex(w.cbTable.count() - 1)

    def show_mapper(self):
        if self.iface is None:
            warn(self, "RAS Mapper requiere QGIS.")
            return
        from .ras_mapper import RasMapper
        w = self._window("mapper", RasMapper)
        w.refresh()

    def show_geom_on_map(self):
        from ..gis.geometry_tools import project_geometry_layers
        a, b = project_geometry_layers(self.project)
        if not a and not b:
            warn(self, "El proyecto no tiene geometría georreferenciada.")

    # ---------------------------------------------------------- highlight
    def clear_highlight(self):
        if self.rubber is not None:
            try:
                self.iface.mapCanvas().scene().removeItem(self.rubber)
            except Exception:
                pass
            self.rubber = None

    def highlight_xs(self, reach, xs):
        if self.iface is None or xs is None or not xs.coords:
            return
        try:
            from qgis.core import (QgsGeometry, QgsPointXY, QgsCoordinateReferenceSystem,
                                   QgsCoordinateTransform, QgsProject, Qgis)
            from qgis.gui import QgsRubberBand
            from qgis.PyQt.QtGui import QColor
            canvas = self.iface.mapCanvas()
            if self.rubber is None:
                try:
                    gtype = Qgis.GeometryType.Line
                except AttributeError:
                    from qgis.core import QgsWkbTypes
                    gtype = QgsWkbTypes.LineGeometry
                self.rubber = QgsRubberBand(canvas, gtype)
                self.rubber.setColor(QColor(255, 0, 0, 200))
                self.rubber.setWidth(4)
            g = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in xs.coords])
            src = QgsCoordinateReferenceSystem(self.project.crs) if self.project.crs else None
            dst = canvas.mapSettings().destinationCrs()
            if src is not None and src.isValid() and src != dst:
                g.transform(QgsCoordinateTransform(src, dst, QgsProject.instance()))
            self.rubber.setToGeometry(g, None)
        except Exception:
            pass

    # -------------------------------------------------------------- misc
    def about(self):
        info(self, "<b>QMachine-Water</b> – Modelación hidráulica 1D en QGIS inspirada en HEC-RAS.<br><br>"
                   "Flujo permanente gradualmente variado por el método del paso estándar "
                   "(ecuación de energía), subdivisión LOB/Canal/ROB, coeficiente α, "
                   "pérdidas por contracción/expansión, profundidad crítica, régimen "
                   "subcrítico/supercrítico/mixto, redes de tramos con uniones (confluencias y "
                   "bifurcaciones con optimización del reparto de caudal), estructuras en línea "
                   "(vertederos y compuertas), áreas inefectivas, diques, n horizontal, "
                   "interpolación de secciones, herramientas de diseño (socavación en puentes, "
                   "canal uniforme, transporte de sedimentos) y mapeo de inundación "
                   "(RAS Mapper).<br><br>"
                   "QMachine-Water no está afiliado al USACE ni al Hydrologic Engineering Center. "
                   "Verifique los resultados antes de usarlos en diseño.")

    def closeEvent(self, ev):
        self._commit_editors()
        if self.project.modified and (self.project.reaches or self.project.file_path):
            if ask(self, "¿Guardar los cambios del proyecto antes de cerrar?\n"
                      "(El proyecto sigue abierto en memoria mientras QGIS esté abierto.)"):
                if not self.save_project():
                    ev.ignore()
                    return
        self.clear_highlight()
        super().closeEvent(ev)
