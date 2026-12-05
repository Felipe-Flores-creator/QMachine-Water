# -*- coding: utf-8 -*-
"""RAS Mapper: integración con QGIS (geometría desde GIS y mapas de resultados)."""
import os
import traceback

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QPushButton,
    QTabWidget, QWidget, QComboBox, QCheckBox, QLineEdit, QFileDialog, QProgressBar,
    QPlainTextEdit, QSpinBox, QApplication)
from qgis.core import Qgis, QgsProject, QgsMapLayerProxyModel
from qgis.gui import QgsMapLayerComboBox, QgsFieldComboBox, QgsProjectionSelectionWidget

from .common import spin, warn, info, ask
from ..gis import geometry_tools as gt


def _filter(name):
    try:
        return getattr(Qgis.LayerFilter, name)
    except AttributeError:  # QGIS < 3.34
        return getattr(QgsMapLayerProxyModel, name)


def layer_combo(kind, allow_empty=False):
    c = QgsMapLayerComboBox()
    c.setFilters(_filter(kind))
    if allow_empty:
        c.setAllowEmptyLayer(True)
        c.setLayer(None)
    return c


class RasMapper(QDialog):
    geometryImported = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.iface = main.iface
        self.layers = {}
        self.setWindowTitle("RAS Mapper – QMachine-Water")
        self.resize(760, 640)
        v = QVBoxLayout(self)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self.tabs.addTab(self._tab_layers(), "1. Capas de geometría")
        self.tabs.addTab(self._tab_import(), "2. Importar a QMachine-Water")
        self.tabs.addTab(self._tab_map(), "3. Mapas de resultados")
        self.progress = QProgressBar()
        v.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(130)
        v.addWidget(self.log)
        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)

    def say(self, t):
        self.log.appendPlainText(t)
        QApplication.processEvents()

    def set_progress(self, v):
        self.progress.setValue(int(v))
        QApplication.processEvents()

    # ------------------------------------------------------------ tab 1
    def _tab_layers(self):
        w = QWidget()
        v = QVBoxLayout(w)
        gb = QGroupBox("Crear capas de geometría (en memoria)")
        g = QGridLayout(gb)
        g.addWidget(QLabel("SRC:"), 0, 0)
        self.crsSel = QgsProjectionSelectionWidget()
        self.crsSel.setCrs(QgsProject.instance().crs())
        g.addWidget(self.crsSel, 0, 1, 1, 3)
        b = QPushButton("Crear capas: Eje, Bancas, Líneas de flujo, Cortes XS")
        b.clicked.connect(self.create_layers)
        g.addWidget(b, 1, 0, 1, 4)
        for i, (k, t) in enumerate((("river", "Dibujar eje del río"),
                                    ("banks", "Dibujar bancas"),
                                    ("flowpaths", "Dibujar líneas de flujo"),
                                    ("xs", "Dibujar cortes XS"))):
            b = QPushButton(t)
            b.clicked.connect(lambda _=False, key=k: self.digitize(key))
            g.addWidget(b, 2, i)
        v.addWidget(gb)
        v.addWidget(QLabel(
            "<b>Convenciones (iguales a HEC-RAS / HEC-GeoRAS):</b><ul>"
            "<li>El eje del río se dibuja de <b>aguas arriba hacia aguas abajo</b>; "
            "complete los campos River y Reach.</li>"
            "<li>Los cortes XS se dibujan de <b>izquierda a derecha mirando aguas abajo</b> "
            "(se corrigen automáticamente si están invertidos) y deben cortar el eje una vez.</li>"
            "<li>Bancas: dos líneas (izquierda y derecha) a lo largo del canal.</li>"
            "<li>Líneas de flujo: campo Type = Left / Channel / Right (o Izquierda / Canal / "
            "Derecha) para longitudes de margen.</li></ul>"))

        gb = QGroupBox("Generar cortes XS automáticamente a lo largo del eje")
        g = QGridLayout(gb)
        g.addWidget(QLabel("Eje del río:"), 0, 0)
        self.cbAutoCL = layer_combo("LineLayer")
        g.addWidget(self.cbAutoCL, 0, 1, 1, 3)
        g.addWidget(QLabel("Espaciamiento:"), 1, 0)
        self.spSpacing = spin(100, 1, 1e6, 1)
        g.addWidget(self.spSpacing, 1, 1)
        g.addWidget(QLabel("Ancho total:"), 1, 2)
        self.spWidth = spin(300, 1, 1e6, 1)
        g.addWidget(self.spWidth, 1, 3)
        b = QPushButton("Generar cortes XS")
        b.clicked.connect(self.auto_xs)
        g.addWidget(b, 2, 0, 1, 4)
        v.addWidget(gb)
        v.addStretch(1)
        return w

    def create_layers(self):
        crs = self.crsSel.crs()
        if not crs.isValid():
            warn(self, "Seleccione un SRC válido (proyectado, en metros).")
            return
        if crs.isGeographic():
            warn(self, "El SRC es geográfico (grados). Use un SRC proyectado (p. ej. UTM) "
                       "para que las distancias estén en metros.")
            return
        self.layers = gt.create_geometry_layers(crs.authid() or crs.toWkt())
        self.say("Capas de geometría creadas en el grupo '%s'." % gt.GROUP_GEOM)

    def digitize(self, key):
        lyr = self.layers.get(key)
        if lyr is None or not _alive(lyr):
            warn(self, "Primero cree las capas de geometría.")
            return
        gt.start_digitizing(self.iface, lyr)
        self.say("Digitalizando en '%s'. Guarde la edición al terminar." % lyr.name())

    def auto_xs(self):
        cl = self.cbAutoCL.currentLayer()
        if cl is None:
            warn(self, "Seleccione la capa del eje del río.")
            return
        if cl.featureCount() == 0:
            warn(self, "La capa del eje no tiene entidades (¿guardó la edición?).")
            return
        lyr, n = gt.generate_xs_lines(cl, self.spSpacing.value(), self.spWidth.value())
        self.say("Se generaron %d cortes XS en '%s'." % (n, lyr.name()))
        self.cbXS.setLayer(lyr)

    # ------------------------------------------------------------ tab 2
    def _tab_import(self):
        w = QWidget()
        g = QGridLayout(w)
        r = 0
        g.addWidget(QLabel("<b>Terreno (MDE):</b>"), r, 0)
        self.cbDEM = layer_combo("RasterLayer")
        g.addWidget(self.cbDEM, r, 1, 1, 3)
        r += 1
        g.addWidget(QLabel("<b>Eje del río:</b>"), r, 0)
        self.cbCL = layer_combo("LineLayer")
        g.addWidget(self.cbCL, r, 1, 1, 3)
        r += 1
        g.addWidget(QLabel("Campo River:"), r, 0)
        self.fRiver = QgsFieldComboBox()
        self.fRiver.setAllowEmptyFieldName(True)
        g.addWidget(self.fRiver, r, 1)
        g.addWidget(QLabel("Campo Reach:"), r, 2)
        self.fReach = QgsFieldComboBox()
        self.fReach.setAllowEmptyFieldName(True)
        g.addWidget(self.fReach, r, 3)
        r += 1
        g.addWidget(QLabel("<b>Cortes XS:</b>"), r, 0)
        self.cbXS = layer_combo("LineLayer")
        g.addWidget(self.cbXS, r, 1, 1, 3)
        r += 1
        g.addWidget(QLabel("Bancas (opcional):"), r, 0)
        self.cbBanks = layer_combo("LineLayer", True)
        g.addWidget(self.cbBanks, r, 1, 1, 3)
        r += 1
        g.addWidget(QLabel("Líneas de flujo (opc.):"), r, 0)
        self.cbFP = layer_combo("LineLayer", True)
        g.addWidget(self.cbFP, r, 1)
        g.addWidget(QLabel("Campo tipo:"), r, 2)
        self.fFP = QgsFieldComboBox()
        self.fFP.setAllowEmptyFieldName(True)
        g.addWidget(self.fFP, r, 3)
        r += 1
        g.addWidget(QLabel("Uso de suelo n (opc.):"), r, 0)
        self.cbLC = layer_combo("PolygonLayer", True)
        g.addWidget(self.cbLC, r, 1)
        g.addWidget(QLabel("Campo n:"), r, 2)
        self.fN = QgsFieldComboBox()
        self.fN.setAllowEmptyFieldName(True)
        g.addWidget(self.fN, r, 3)
        r += 1
        gb = QGroupBox("n de Manning por defecto (LOB / Canal / ROB)")
        hb = QHBoxLayout(gb)
        self.spN = [spin(v_, 0.001, 1, 4, 0.005) for v_ in (0.06, 0.035, 0.06)]
        for s in self.spN:
            hb.addWidget(s)
        g.addWidget(gb, r, 0, 1, 4)
        r += 1
        g.addWidget(QLabel("Intervalo de muestreo (0 = celda MDE):"), r, 0, 1, 2)
        self.spStep = spin(0, 0, 1000, 2)
        g.addWidget(self.spStep, r, 2)
        r += 1
        g.addWidget(QLabel("Máx. puntos por sección:"), r, 0, 1, 2)
        self.spMax = QSpinBox()
        self.spMax.setRange(20, 5000)
        self.spMax.setValue(500)
        g.addWidget(self.spMax, r, 2)
        r += 1
        self.chkReplace = QCheckBox("Reemplazar la geometría actual del proyecto")
        self.chkReplace.setChecked(True)
        g.addWidget(self.chkReplace, r, 0, 1, 4)
        r += 1
        b = QPushButton("Importar geometría a QMachine-Water")
        b.clicked.connect(self.do_import)
        g.addWidget(b, r, 0, 1, 4)
        r += 1
        b = QPushButton("Mostrar geometría del proyecto en el mapa")
        b.clicked.connect(self.show_geometry)
        g.addWidget(b, r, 0, 1, 4)
        g.setRowStretch(r + 1, 1)

        self.cbCL.layerChanged.connect(self._cl_changed)
        self.cbFP.layerChanged.connect(lambda l: self.fFP.setLayer(l))
        self.cbLC.layerChanged.connect(lambda l: self.fN.setLayer(l))
        self._cl_changed(self.cbCL.currentLayer())
        self.fFP.setLayer(self.cbFP.currentLayer())
        self.fN.setLayer(self.cbLC.currentLayer())
        return w

    def _cl_changed(self, lyr):
        self.fRiver.setLayer(lyr)
        self.fReach.setLayer(lyr)
        if lyr is not None:
            names = [f.name() for f in lyr.fields()]
            for cb, nm in ((self.fRiver, "River"), (self.fReach, "Reach")):
                for n in names:
                    if n.lower() in (nm.lower(), {"River": "rio", "Reach": "tramo"}[nm]):
                        cb.setField(n)

    def do_import(self):
        dem, cl, xs = self.cbDEM.currentLayer(), self.cbCL.currentLayer(), self.cbXS.currentLayer()
        if not dem or not cl or not xs:
            warn(self, "Seleccione el MDE, el eje del río y los cortes XS.")
            return
        for l in (cl, xs):
            if l.isEditable() and l.isModified():
                if ask(self, "La capa '%s' tiene ediciones sin guardar. ¿Guardarlas?" % l.name()):
                    l.commitChanges()
        if cl.crs().isGeographic():
            warn(self, "El eje del río está en un SRC geográfico; use un SRC proyectado.")
            return
        self.say("Importando geometría...")
        try:
            reaches, crs, warns = gt.import_geometry(
                dem, cl, self.fRiver.currentField() or None, self.fReach.currentField() or None,
                xs, self.cbBanks.currentLayer(), self.cbFP.currentLayer(),
                self.fFP.currentField() or None, self.cbLC.currentLayer(),
                self.fN.currentField() or None, tuple(s.value() for s in self.spN),
                self.spStep.value(), self.spMax.value(), self.set_progress)
        except Exception as e:
            self.say(traceback.format_exc())
            warn(self, "Error al importar: %s" % e)
            return
        for w_ in warns:
            self.say("ADVERTENCIA: " + w_)
        nxs = sum(len(r.xs) for r in reaches)
        if not nxs:
            warn(self, "No se creó ninguna sección. Revise que los cortes intersecten el eje.")
            return
        p = self.main.project
        if self.chkReplace.isChecked():
            p.reaches = reaches
            p.results = None
        else:
            for r in reaches:
                old = p.reach_by_key(r.key)
                if old:
                    p.reaches.remove(old)
                p.reaches.append(r)
        p.crs = crs
        if len(p.reaches) > 1:
            from ..engine.project import detect_junctions
            js = detect_junctions(p.reaches, 10.0)
            if js:
                known = {(tuple(sorted(j["up"])), tuple(sorted(j["dn"]))) for j in p.junctions}
                new = [j for j in js if (tuple(sorted(j["up"])), tuple(sorted(j["dn"])))
                       not in known]
                for j in new:
                    j["name"] = "J%d" % (len(p.junctions) + 1)
                    p.junctions.append(j)
                if new:
                    self.say("Se detectaron %d unión(es) entre ejes: %s. Revíselas en "
                             "Editar > Uniones entre tramos." % (len(new), ", ".join(
                                 j["name"] for j in new)))
        p.sync_flow_tables()
        p.modified = True
        self.say("Importados %d tramo(s), %d secciones." % (len(reaches), nxs))
        self.geometryImported.emit()
        info(self, "Geometría importada: %d tramo(s), %d secciones.\n\nRevise bancas, n y "
                   "longitudes en el editor de Datos Geométricos y luego defina los "
                   "caudales en Datos de Flujo Permanente." % (len(reaches), nxs))

    def show_geometry(self):
        a, b = gt.project_geometry_layers(self.main.project)
        if not a and not b:
            warn(self, "El proyecto no tiene geometría georreferenciada.")
        else:
            self.say("Geometría del proyecto añadida al mapa.")

    # ------------------------------------------------------------ tab 3
    def _tab_map(self):
        w = QWidget()
        g = QGridLayout(w)
        g.addWidget(QLabel("Terreno (MDE):"), 0, 0)
        self.cbDEM2 = layer_combo("RasterLayer")
        g.addWidget(self.cbDEM2, 0, 1, 1, 2)
        g.addWidget(QLabel("Perfil:"), 1, 0)
        self.cbProf = QComboBox()
        g.addWidget(self.cbProf, 1, 1, 1, 2)
        g.addWidget(QLabel("Carpeta de salida:"), 2, 0)
        self.edOut = QLineEdit()
        g.addWidget(self.edOut, 2, 1)
        b = QPushButton("...")
        b.clicked.connect(self.pick_out)
        g.addWidget(b, 2, 2)
        gb = QGroupBox("Salidas")
        vb = QVBoxLayout(gb)
        self.chk = {}
        for k, t in (("wse", "Elevación de la superficie de agua (WSE) – raster"),
                     ("depth", "Profundidad – raster"),
                     ("vel", "Velocidad – raster"),
                     ("boundary", "Límite de inundación – polígono"),
                     ("xs_layer", "Secciones con resultados – líneas")):
            c = QCheckBox(t)
            c.setChecked(True)
            vb.addWidget(c)
            self.chk[k] = c
        g.addWidget(gb, 3, 0, 1, 3)
        b = QPushButton("Generar mapas")
        b.clicked.connect(self.do_map)
        g.addWidget(b, 4, 0, 1, 3)
        b = QPushButton("Generar mapas de TODOS los perfiles")
        b.clicked.connect(lambda: self.do_map(all_profiles=True))
        g.addWidget(b, 5, 0, 1, 3)
        g.addWidget(QLabel(
            "<i>La superficie de agua se interpola linealmente entre secciones "
            "(como RAS Mapper) y se le resta el MDE. La velocidad local se estima "
            "con Manning: v = (1/n)·h<sup>2/3</sup>·S<sub>f</sub><sup>1/2</sup>.</i>"), 6, 0, 1, 3)
        g.setRowStretch(7, 1)
        return w

    def refresh(self):
        self.cbProf.clear()
        res = self.main.project.results
        if res:
            self.cbProf.addItems(res["profiles"])
            self.cbProf.setCurrentIndex(len(res["profiles"]) - 1)
        if not self.edOut.text():
            fp = self.main.project.file_path
            if fp:
                self.edOut.setText(os.path.join(os.path.dirname(fp), "QMachine-Water_mapas"))

    def pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de salida", self.edOut.text())
        if d:
            self.edOut.setText(d)

    def do_map(self, all_profiles=False):
        from ..gis.mapping import map_results
        p = self.main.project
        if not p.results:
            warn(self, "No hay resultados. Ejecute primero el análisis de flujo permanente.")
            return
        dem = self.cbDEM2.currentLayer()
        if dem is None:
            warn(self, "Seleccione el MDE.")
            return
        out = self.edOut.text().strip()
        if not out:
            import tempfile
            out = os.path.join(tempfile.gettempdir(), "QMachine-Water_mapas")
            self.edOut.setText(out)
        opts = {k: c.isChecked() for k, c in self.chk.items()}
        idxs = range(len(p.results["profiles"])) if all_profiles else [self.cbProf.currentIndex()]
        for i in idxs:
            self.say("Mapeando perfil %s ..." % p.results["profiles"][i])
            try:
                map_results(p, i, dem, out, opts, self.set_progress, self.say)
            except Exception as e:
                self.say(traceback.format_exc())
                warn(self, "Error al generar mapas: %s" % e)
                return
        self.iface.mapCanvas().refresh()
        self.say("Mapas terminados en %s" % out)


def _alive(layer):
    try:
        layer.id()
        return QgsProject.instance().mapLayer(layer.id()) is not None
    except RuntimeError:
        return False
