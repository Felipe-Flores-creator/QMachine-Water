# -*- coding: utf-8 -*-
"""Editores de uniones entre tramos (Junctions) y de estructuras en línea
(Inline Structures: vertederos con compuertas), como en el editor de datos
geométricos de HEC-RAS."""
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QLineEdit, QCheckBox, QTableWidget, QHeaderView,
    QComboBox, QInputDialog, QSplitter, QWidget, QDoubleSpinBox)

from ..engine.project import detect_junctions
from ..engine.structures import (InlineStructure, WEIR_SHAPES, WEIR_DEFAULT_C,
                                 BREACH_DEFAULT_C)
from .common import (PlotWidget, spin, item, parse_float, warn, ask, info, style_axes,
                     style_legend, gradient_fill, C_GROUND, C_GROUND_FILL, C_GROUND_DARK,
                     C_STRUCT)


# ======================================================================
class JunctionDialog(QDialog):
    """Uniones: confluencias (varios tramos llegan a uno) y bifurcaciones (un
    tramo se divide en varios)."""
    geometryChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Uniones entre tramos (Junctions)")
        self.resize(860, 520)
        self.cur = None
        v = QHBoxLayout(self)
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Uniones</b>"))
        self.lst = QListWidget()
        left.addWidget(self.lst, 1)
        g = QGridLayout()
        for i, (t, fn) in enumerate((("Nueva unión...", self.new), ("Eliminar", self.delete),
                                     ("Detectar desde ejes GIS", self.detect),
                                     ("Renombrar...", self.rename))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        left.addLayout(g)
        v.addLayout(left, 1)

        right = QVBoxLayout()
        self.lblName = QLabel("<b>Sin unión seleccionada</b>")
        right.addWidget(self.lblName)
        hb = QHBoxLayout()
        gb = QGroupBox("Tramos que LLEGAN a la unión (aguas arriba)")
        gl = QVBoxLayout(gb)
        self.lstUp = QListWidget()
        gl.addWidget(self.lstUp)
        hb.addWidget(gb)
        gb = QGroupBox("Tramos que SALEN de la unión (aguas abajo)")
        gl = QVBoxLayout(gb)
        self.lstDn = QListWidget()
        gl.addWidget(self.lstDn)
        hb.addWidget(gb)
        right.addLayout(hb, 1)
        gb = QGroupBox("Longitudes a través de la unión")
        gl = QVBoxLayout(gb)
        gl.addWidget(QLabel("<i>Distancia entre la última sección del tramo que llega y la "
                            "primera del tramo que sale (por cada tramo del lado con más "
                            "de un tramo).</i>"))
        self.tblLen = QTableWidget(0, 2)
        self.tblLen.setHorizontalHeaderLabels(["Tramo", "Longitud (%s)" % main.ulen()])
        self.tblLen.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tblLen.setMaximumHeight(140)
        gl.addWidget(self.tblLen)
        right.addWidget(gb)
        self.chkOpt = QCheckBox("Optimizar la división de caudal (bifurcación de 2 tramos, "
                                "régimen subcrítico)")
        right.addWidget(self.chkOpt)
        right.addWidget(QLabel(
            "<i>Método: ecuación de energía a través de la unión (como HEC-RAS). En una "
            "confluencia el caudal del tramo de salida debe ser la suma de los que llegan "
            "(defínalo en Datos de flujo permanente).</i>"))
        hb = QHBoxLayout()
        b = QPushButton("Aplicar datos")
        b.clicked.connect(self.apply)
        hb.addWidget(b)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        right.addLayout(hb)
        for w in (self.lstUp, self.lstDn):
            w.itemChanged.connect(self._fill_lengths)
        v.addLayout(right, 2)
        for w in self.findChildren(QLabel):
            w.setWordWrap(True)
        self.lst.currentRowChanged.connect(self.load)
        self.refresh()

    @property
    def project(self):
        return self.main.project

    def refresh(self):
        keep = self.lst.currentRow()
        self.lst.blockSignals(True)
        self.lst.clear()
        for j in self.project.junctions:
            self.lst.addItem(j.get("name", "?"))
        self.lst.blockSignals(False)
        if self.project.junctions:
            self.lst.setCurrentRow(min(max(keep, 0), len(self.project.junctions) - 1))
            self.load(self.lst.currentRow())
        else:
            self.load(-1)

    def _reach_list(self, w, checked):
        w.blockSignals(True)
        w.clear()
        for r in self.project.reaches:
            it = QListWidgetItem(r.label)
            it.setData(Qt.ItemDataRole.UserRole, r.key)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if r.key in checked else Qt.CheckState.Unchecked)
            w.addItem(it)
        w.blockSignals(False)

    def _checked(self, w):
        return [w.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.count())
                if w.item(i).checkState() == Qt.CheckState.Checked]

    def load(self, row):
        js = self.project.junctions
        self.cur = js[row] if 0 <= row < len(js) else None
        j = self.cur or {}
        self.lblName.setText("<b>Unión: %s</b>" % j.get("name", "(ninguna)"))
        self._reach_list(self.lstUp, j.get("up", []))
        self._reach_list(self.lstDn, j.get("dn", []))
        self.chkOpt.setChecked(bool(j.get("optimize")))
        self._fill_lengths()

    def _fill_lengths(self, *_):
        old = {}
        for i in range(self.tblLen.rowCount()):
            k = self.tblLen.item(i, 0).data(Qt.ItemDataRole.UserRole)
            old[k] = self.tblLen.item(i, 1).text() if self.tblLen.item(i, 1) else ""
        up, dn = self._checked(self.lstUp), self._checked(self.lstDn)
        keys = up if len(dn) <= 1 else dn
        L = (self.cur or {}).get("lengths", {}) or {}
        self.tblLen.setRowCount(len(keys))
        for i, k in enumerate(keys):
            r = self.project.reach_by_key(k)
            it = item(r.label if r else k, False)
            it.setData(Qt.ItemDataRole.UserRole, k)
            self.tblLen.setItem(i, 0, it)
            val = old.get(k) or ("%g" % L[k] if k in L else "0")
            self.tblLen.setItem(i, 1, item(val, True, True))

    def apply(self):
        if self.cur is None:
            return True
        up, dn = self._checked(self.lstUp), self._checked(self.lstDn)
        if not up or not dn:
            warn(self, "Marque al menos un tramo que llega y uno que sale.")
            return False
        if set(up) & set(dn):
            warn(self, "Un mismo tramo no puede llegar y salir de la unión.")
            return False
        if len(up) > 1 and len(dn) > 1:
            warn(self, "Una unión es confluencia (varios llegan, uno sale) o bifurcación "
                       "(uno llega, varios salen). Use dos uniones.")
            return False
        L = {}
        for i in range(self.tblLen.rowCount()):
            k = self.tblLen.item(i, 0).data(Qt.ItemDataRole.UserRole)
            try:
                v = parse_float(self.tblLen.item(i, 1).text()) or 0.0
            except ValueError:
                warn(self, "Longitud inválida en la fila %d." % (i + 1))
                return False
            L[k] = max(v, 0.0)
        for j in self.project.junctions:
            if j is self.cur:
                continue
            for k in up:
                if k in j["up"]:
                    warn(self, "El tramo %s ya termina en la unión %s." % (k, j["name"]))
                    return False
            for k in dn:
                if k in j["dn"]:
                    warn(self, "El tramo %s ya nace en la unión %s." % (k, j["name"]))
                    return False
        self.cur.update({"up": up, "dn": dn, "lengths": L,
                         "optimize": self.chkOpt.isChecked() and len(dn) == 2})
        self.project.modified = True
        self.geometryChanged.emit()
        return True

    def new(self):
        if len(self.project.reaches) < 2:
            warn(self, "Se necesitan al menos 2 tramos para crear una unión.")
            return
        n = len(self.project.junctions) + 1
        name, ok = QInputDialog.getText(self, "Nueva unión", "Nombre:", text="J%d" % n)
        if not ok or not name.strip():
            return
        self.project.junctions.append({"name": name.strip(), "up": [], "dn": [],
                                       "lengths": {}, "optimize": False})
        self.refresh()
        self.lst.setCurrentRow(len(self.project.junctions) - 1)

    def rename(self):
        if self.cur is None:
            return
        name, ok = QInputDialog.getText(self, "Renombrar unión", "Nombre:",
                                        text=self.cur.get("name", ""))
        if ok and name.strip():
            self.cur["name"] = name.strip()
            self.project.modified = True
            self.refresh()

    def delete(self):
        if self.cur is None or not ask(self, "¿Eliminar la unión %s?" % self.cur.get("name")):
            return
        self.project.junctions.remove(self.cur)
        self.project.modified = True
        self.refresh()
        self.geometryChanged.emit()

    def detect(self):
        tol, ok = QInputDialog.getDouble(
            self, "Detectar uniones", "Tolerancia entre el final de un eje y el inicio de "
            "otro (%s):" % self.main.ulen(), 10.0, 0.0, 1e5, 2)
        if not ok:
            return
        js = detect_junctions(self.project.reaches, tol)
        if not js:
            warn(self, "No se encontraron extremos de ejes coincidentes. Las uniones se "
                       "detectan con los ejes importados desde RAS Mapper (cada eje debe "
                       "terminar donde empieza el siguiente).")
            return
        if self.project.junctions and not ask(self, "Se encontraron %d unión(es). ¿Reemplazar "
                                                    "las uniones actuales?" % len(js)):
            return
        self.project.junctions = js
        self.project.modified = True
        self.refresh()
        self.geometryChanged.emit()
        info(self, "Se crearon %d unión(es). Revise las longitudes y los caudales." % len(js))


# ======================================================================
class InlineStructureDialog(QDialog):
    """Estructura en línea: vertedero (perfil de cresta) + compuertas."""
    geometryChanged = pyqtSignal()

    GATE_COLS = ("Nombre", "N° compuertas", "Ancho", "Alto", "Cota umbral", "Abertura",
                 "Cd (libre)", "Co (orificio)")

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Estructuras en línea – Vertederos y compuertas")
        self.resize(1250, 680)
        self.cur = None
        self._loading = False
        root = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel("Río / Tramo:"))
        self.cbReach = QComboBox()
        lv.addWidget(self.cbReach)
        lv.addWidget(QLabel("Estructuras (RS):"))
        self.lst = QListWidget()
        lv.addWidget(self.lst, 1)
        g = QGridLayout()
        for i, (t, fn) in enumerate((("Nueva...", self.new), ("Eliminar", self.delete),
                                     ("Cambiar RS...", self.change_rs))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        lv.addLayout(g)
        split.addWidget(left)

        mid = QWidget()
        mv = QVBoxLayout(mid)
        self.lblSt = QLabel("<b>Sin estructura</b>")
        mv.addWidget(self.lblSt)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Nombre:"))
        self.edName = QLineEdit()
        hb.addWidget(self.edName, 1)
        mv.addLayout(hb)
        gb = QGroupBox("Vertedero")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Forma:"), 0, 0)
        self.cbShape = QComboBox()
        for k, t in WEIR_SHAPES.items():
            self.cbShape.addItem(t, k)
        self.cbShape.currentIndexChanged.connect(self._shape_changed)
        gl.addWidget(self.cbShape, 0, 1)
        gl.addWidget(QLabel("Coef. C:"), 0, 2)
        self.spC = spin(1.44, 0.1, 10, 3, 0.05)
        gl.addWidget(self.spC, 0, 3)
        gl.addWidget(QLabel("Ancho del muro:"), 1, 0)
        self.spW = spin(5, 0, 1e4, 2)
        gl.addWidget(self.spW, 1, 1)
        b = QPushButton("Cresta horizontal...")
        b.setToolTip("Crea una cresta a una cota fija que cubre toda la sección aguas arriba")
        b.clicked.connect(self.flat_crest)
        gl.addWidget(b, 1, 2, 1, 2)
        gl.addWidget(QLabel("Perfil de la cresta (estación – elevación):"), 2, 0, 1, 4)
        from .geometry_editor import StaElevTable
        self.tblCrest = StaElevTable()
        gl.addWidget(self.tblCrest, 3, 0, 1, 4)
        mv.addWidget(gb, 3)
        gb = QGroupBox("Compuertas (sluice gates)")
        gl = QVBoxLayout(gb)
        self.tblGates = QTableWidget(0, len(self.GATE_COLS))
        self.tblGates.setHorizontalHeaderLabels(list(self.GATE_COLS))
        self.tblGates.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tblGates.verticalHeader().setDefaultSectionSize(20)
        gl.addWidget(self.tblGates)
        hb = QHBoxLayout()
        b = QPushButton("Agregar compuerta")
        b.clicked.connect(self.add_gate)
        hb.addWidget(b)
        b = QPushButton("Quitar seleccionada")
        b.clicked.connect(lambda: self.tblGates.removeRow(self.tblGates.currentRow()))
        hb.addWidget(b)
        hb.addStretch(1)
        gl.addLayout(hb)
        mv.addWidget(gb, 2)
        gb = QGroupBox("Rotura (brecha) – solo en flujo no permanente")
        gb.setCheckable(True)
        gb.setChecked(False)
        self.gbBreach = gb
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Inicio:"), 0, 0)
        self.cbTrig = QComboBox()
        self.cbTrig.addItem("A una hora fija", "time")
        self.cbTrig.addItem("Cuando el nivel aguas arriba llega a", "ws")
        gl.addWidget(self.cbTrig, 0, 1)
        self.spTrigT = spin(0, 0, 1e5, 2)
        self.spTrigT.setSuffix(" h")
        gl.addWidget(self.spTrigT, 0, 2)
        self.spTrigZ = spin(0, -1e5, 1e5, 3)
        gl.addWidget(self.spTrigZ, 0, 3)
        self.cbTrig.currentIndexChanged.connect(self._trig_changed)
        gl.addWidget(QLabel("Formación (h):"), 1, 0)
        self.spForm = spin(0.5, 0.001, 1000, 3, 0.1)
        gl.addWidget(self.spForm, 1, 1)
        gl.addWidget(QLabel("Cota de fondo final:"), 1, 2)
        self.spBot = spin(0, -1e5, 1e5, 3)
        gl.addWidget(self.spBot, 1, 3)
        gl.addWidget(QLabel("Ancho de fondo final:"), 2, 0)
        self.spBw = spin(10, 0, 1e5, 2)
        gl.addWidget(self.spBw, 2, 1)
        gl.addWidget(QLabel("Talud lateral (H:V):"), 2, 2)
        self.spBz = spin(1.0, 0, 10, 2, 0.1)
        gl.addWidget(self.spBz, 2, 3)
        self.chkCenter = QCheckBox("Centro en la estación:")
        self.chkCenter.setToolTip("Si no se marca, la brecha se ubica al centro de la cresta")
        gl.addWidget(self.chkCenter, 3, 0)
        self.spCenter = spin(0, -1e7, 1e7, 2)
        gl.addWidget(self.spCenter, 3, 1)
        self.chkCenter.toggled.connect(self.spCenter.setEnabled)
        gl.addWidget(QLabel("Coef. de vertedero:"), 3, 2)
        self.spBc = spin(1.44, 0.1, 10, 3, 0.05)
        gl.addWidget(self.spBc, 3, 3)
        b = QPushButton("Sugerir con Froehlich (2008)...")
        b.setToolTip("Calcula ancho, talud y tiempo de formación con las ecuaciones de "
                     "Froehlich (2008) a partir del volumen embalsado y la altura de la brecha")
        b.clicked.connect(self.suggest_breach)
        gl.addWidget(b, 4, 0, 1, 2)
        self.btnFro = b
        lb = QLabel("<i>Q = C·(b·H<sup>1.5</sup> + 0,79·z·H<sup>2.5</sup>); crece en forma "
                    "lineal desde el coronamiento.</i>")
        lb.setWordWrap(True)
        gl.addWidget(lb, 4, 2, 1, 2)
        mv.addWidget(gb, 0)
        lb = QLabel("<i>Vertedero: Q = C·L·H<sup>1.5</sup> con sumergencia de Villemonte. "
                    "Compuerta: libre Q = Cd·W·B·√(2gH); sumergida (orificio) "
                    "Q = Co·W·B·√(2gΔH). El nivel aguas arriba es el mayor entre el que "
                    "exige la estructura y el de la ecuación de energía.</i>")
        lb.setWordWrap(True)
        mv.addWidget(lb)
        hb = QHBoxLayout()
        self.btnApply = QPushButton("Aplicar datos")
        self.btnApply.clicked.connect(lambda: self.commit(True))
        hb.addWidget(self.btnApply)
        b = QPushButton("Graficar")
        b.clicked.connect(self.preview)
        hb.addWidget(b)
        hb.addStretch(1)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        mv.addLayout(hb)
        for sb in mid.findChildren(QDoubleSpinBox):
            sb.setMinimumWidth(70)
        for sb in (self.spTrigT, self.spTrigZ, self.spForm, self.spBot, self.spBw, self.spBz,
                   self.spCenter, self.spBc):
            sb.setMinimumWidth(105)
        split.addWidget(mid)
        self.plot = PlotWidget()
        self.plot.setMinimumWidth(360)
        split.addWidget(self.plot)
        split.setSizes([220, 560, 470])

        self.cbReach.currentIndexChanged.connect(self.fill_list)
        self.lst.currentRowChanged.connect(self.on_select)
        self.refresh()

    @property
    def project(self):
        return self.main.project

    def reach(self):
        return self.project.reach_by_key(self.cbReach.currentData())

    def refresh(self):
        keep = self.cbReach.currentData()
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in self.project.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.setCurrentIndex(max(self.cbReach.findData(keep), 0))
        self.cbReach.blockSignals(False)
        self.fill_list()

    def fill_list(self, *_, select=None):
        self.commit(False)
        self.cur = None
        self.lst.blockSignals(True)
        self.lst.clear()
        r = self.reach()
        row = 0
        if r:
            r.structures.sort(key=lambda s: -s.rs)
            for i, st in enumerate(self._items()):
                self.lst.addItem(st.label())
                if select is not None and abs(st.rs - select) < 1e-6:
                    row = i
        self.lst.blockSignals(False)
        if r and self._items():
            self.lst.setCurrentRow(row)
            self.on_select(row)
        else:
            self.load(None)

    def on_select(self, row):
        if self._loading:
            return
        if self.cur is not None and not self.commit(False):
            return
        items = self._items()
        self.load(items[row] if 0 <= row < len(items) else None)

    def _items(self):
        """Estructuras en línea del tramo (los puentes y alcantarillas tienen su editor)."""
        r = self.reach()
        return [s for s in (r.structures if r else []) if s.kind == "inline"]

    def _neighbors(self, st):
        r = self.reach()
        if not r or st is None:
            return None, None
        r.sort()
        for i in range(len(r.xs) - 1):
            if r.xs[i].rs > st.rs > r.xs[i + 1].rs:
                return r.xs[i], r.xs[i + 1]
        return None, None

    def load(self, st):
        self._loading = True
        self.cur = st
        en = st is not None
        for w in (self.edName, self.cbShape, self.spC, self.spW, self.tblCrest,
                  self.tblGates, self.btnApply, self.gbBreach):
            w.setEnabled(en)
        if not en:
            self.lblSt.setText("<b>Sin estructura seleccionada</b>")
            self.tblCrest.set_rows([])
            self.tblGates.setRowCount(0)
            if self.plot.ok:
                self.plot.new_axes()
                self.plot.draw()
            self._loading = False
            return
        U, D = self._neighbors(st)
        self.lblSt.setText("<b>%s &nbsp; Estructura RS %s</b> &nbsp;<small>entre RS %s y RS %s"
                           "</small>" % (self.reach().label, st.label(),
                                         U.rs_label() if U else "?", D.rs_label() if D else "?"))
        self.edName.setText(st.name)
        self.cbShape.setCurrentIndex(max(self.cbShape.findData(st.shape), 0))
        self.spC.setValue(st.weir_c)
        self.spW.setValue(st.width)
        self.tblCrest.set_rows(st.crest)
        self.tblGates.setRowCount(0)
        for g in st.gates:
            self._gate_row(g)
        b = st.breach
        self.gbBreach.setChecked(bool(b.get("enabled")))
        self.cbTrig.setCurrentIndex(max(self.cbTrig.findData(b.get("trigger", "time")), 0))
        self.spTrigT.setValue(float(b.get("t_start_h") or 0.0))
        zt = b.get("ws_trigger")
        self.spTrigZ.setValue(float(zt) if zt is not None else
                              float(st.breach_top if st.breach_top is not None else 0.0))
        self.spForm.setValue(float(b.get("form_h") or 0.5))
        bot = b.get("bottom_el")
        if bot is None:
            bot = U.ch_min if U is not None else (st.crest_min or 0.0)
        self.spBot.setValue(float(bot))
        self.spBw.setValue(float(b.get("width") or 0.0))
        self.spBz.setValue(float(b.get("side_z") or 0.0))
        self.chkCenter.setChecked(b.get("center") is not None)
        self.spCenter.setEnabled(b.get("center") is not None)
        self.spCenter.setValue(float(b["center"]) if b.get("center") is not None
                               else st.breach_center)
        self.spBc.setValue(float(b.get("coef") or BREACH_DEFAULT_C.get(self.project.units,
                                                                       1.44)))
        self._trig_changed()
        self._loading = False
        self.draw(st)

    def _gate_row(self, g):
        i = self.tblGates.rowCount()
        self.tblGates.insertRow(i)
        vals = (g.get("name", ""), g["count"], g["width"], g["height"], g["invert"],
                g["opening"], g["cd"], g["co"])
        for c, v in enumerate(vals):
            self.tblGates.setItem(i, c, item(v if c == 0 else "%g" % v, True, c > 0))

    def add_gate(self):
        if self.cur is None:
            return
        U, _ = self._neighbors(self.cur)
        z = U.ch_min if U else (self.cur.weir_crest or 0.0)
        self._gate_row({"name": "Compuerta %d" % (self.tblGates.rowCount() + 1), "count": 1,
                        "width": 2.0, "height": 2.0, "invert": round(z, 3), "opening": 1.0,
                        "cd": 0.6, "co": 0.8})

    def _shape_changed(self, *_):
        if self._loading:
            return
        self.spC.setValue(WEIR_DEFAULT_C.get(self.project.units,
                                             WEIR_DEFAULT_C["SI"])[self.cbShape.currentData()])

    def flat_crest(self):
        if self.cur is None:
            return
        U, _ = self._neighbors(self.cur)
        z0 = self.cur.weir_crest if self.cur.weir_crest is not None else (U.ch_min + 2 if U else 0)
        z, ok = QInputDialog.getDouble(self, "Cresta horizontal", "Cota de la cresta:", z0,
                                       -1e5, 1e5, 3)
        if not ok:
            return
        if U:
            ztop = max(U.zmax, z) + 0.5
            rows = [[U.sta[0], ztop], [U.sta[0] + 1e-3, z], [U.sta[-1] - 1e-3, z],
                    [U.sta[-1], ztop]]
        else:
            rows = [[0, z], [50, z]]
        self.tblCrest.set_rows(rows)
        self.preview()

    def _read(self):
        crest = self.tblCrest.get_rows()
        if len(crest) < 2:
            raise ValueError("El perfil de la cresta necesita al menos 2 puntos.")
        gates = []
        for i in range(self.tblGates.rowCount()):
            vals = []
            for c in range(len(self.GATE_COLS)):
                it = self.tblGates.item(i, c)
                vals.append(it.text() if it else "")
            try:
                nums = [parse_float(v) for v in vals[1:]]
            except ValueError:
                raise ValueError("Valor no numérico en la compuerta %d." % (i + 1))
            if any(v is None for v in nums):
                raise ValueError("Complete todos los datos de la compuerta %d." % (i + 1))
            gates.append({"name": vals[0], "count": int(nums[0]), "width": nums[1],
                          "height": nums[2], "invert": nums[3], "opening": nums[4],
                          "cd": nums[5], "co": nums[6]})
        breach = {"enabled": self.gbBreach.isChecked(),
                  "trigger": self.cbTrig.currentData(),
                  "t_start_h": self.spTrigT.value(),
                  "ws_trigger": self.spTrigZ.value() if self.cbTrig.currentData() == "ws"
                  else None,
                  "form_h": self.spForm.value(), "bottom_el": self.spBot.value(),
                  "width": self.spBw.value(), "side_z": self.spBz.value(),
                  "center": self.spCenter.value() if self.chkCenter.isChecked() else None,
                  "coef": self.spBc.value()}
        if breach["enabled"]:
            top = max(z for _, z in crest)
            if breach["bottom_el"] >= top:
                raise ValueError("La cota de fondo de la brecha debe quedar bajo la cresta.")
        return dict(name=self.edName.text(), crest=crest, shape=self.cbShape.currentData(),
                    weir_c=self.spC.value(), width=self.spW.value(), gates=gates,
                    breach=breach)

    def commit(self, explicit=False):
        if self._loading or self.cur is None:
            return True
        try:
            d = self._read()
        except ValueError as e:
            warn(self, str(e))
            return False
        new = InlineStructure(self.cur.rs, d["name"], d["crest"], d["weir_c"], d["shape"],
                              d["gates"], d["width"], self.project.units, d["breach"])
        if new.to_dict() != self.cur.to_dict():
            self.cur.__dict__.update(new.__dict__)
            self.project.modified = True
            self.geometryChanged.emit()
        if explicit:
            self.lst.currentItem().setText(self.cur.label())
            self.draw(self.cur)
        return True

    def preview(self):
        if self.cur is None:
            return
        try:
            d = self._read()
        except ValueError as e:
            warn(self, str(e))
            return
        self.draw(InlineStructure(self.cur.rs, d["name"], d["crest"], d["weir_c"],
                                  d["shape"], d["gates"], d["width"], self.project.units,
                                  d["breach"]))

    def draw(self, st):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        U, D = self._neighbors(self.cur)
        u = self.main.ulen()
        if U is not None:
            zb = U.zmin - 0.08 * (U.zmax - U.zmin + 1)
            gradient_fill(ax, U._x, zb, U._z, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
            ax.plot(U._x, U._z, "-", color=C_GROUND, lw=1.5, label="Terreno RS %s (aguas arriba)"
                    % U.rs_label(), zorder=4)
        if len(st.crest) >= 2:
            cs = [c[0] for c in st.crest]
            cz = [c[1] for c in st.crest]
            base = min(cz + ([U.zmin] if U else [])) - 0.3
            ax.fill_between(cs, base, cz, color=C_STRUCT, alpha=0.85, zorder=5, lw=0,
                            label="Vertedero (cresta %.2f)" % min(cz))
            ax.plot(cs, cz, "-", color="#263238", lw=1.4, zorder=6)
            from matplotlib.patches import Rectangle
            gap = 0.6
            boxes = [g for g in st.gates for _ in range(int(g["count"]))]
            total = sum(g["width"] + gap for g in boxes) - gap
            xc = 0.5 * (U.bank_l + U.bank_r) if U is not None else 0.5 * (min(cs) + max(cs))
            xg = xc - total / 2
            for g in boxes:
                w = g["width"]
                if True:
                    ax.add_patch(Rectangle((xg, g["invert"]), w, g["height"], facecolor="#eceff1",
                                           edgecolor="#263238", lw=0.8, zorder=7))
                    ax.add_patch(Rectangle((xg, g["invert"]), w, min(g["opening"], g["height"]),
                                           facecolor="#81d4fa", edgecolor="none", zorder=8))
                    xg += w + gap
        if st.breach.get("enabled") and st.breach_bottom is not None and len(st.crest) >= 2:
            zb, b, top_w, c = st.breach_geometry(1.0)
            top = st.breach_top
            ax.plot([c - top_w / 2, c - b / 2, c + b / 2, c + top_w / 2],
                    [top, zb, zb, top], color="#c62828", lw=1.6, ls="--", zorder=10,
                    label="Brecha final (fondo %.2f, ancho %.1f)" % (zb, b))
        res = self.project.results
        if res:
            r = self.reach()
            for s in res.get("structures", []):
                if s.get("reach") == r.label and abs(s["rs"] - st.rs) < 1e-6:
                    ax.axhline(s["hw"], color="#1565c0", lw=1.4, zorder=9,
                               label="W.S. aguas arriba %s" % s.get("profile", ""))
                    ax.axhline(s["tw"], color="#1565c0", lw=1.0, ls="--", alpha=0.6, zorder=9,
                               label="W.S. aguas abajo %s" % s.get("profile", ""))
        ax.set_xlabel("Estación (%s)" % u)
        ax.set_ylabel("Elevación (%s)" % u)
        style_axes(ax, "Estructura RS %s" % st.label(), "vista mirando aguas abajo")
        style_legend(ax, "upper right")
        self.plot.draw()

    def _trig_changed(self, *_):
        ws = self.cbTrig.currentData() == "ws"
        self.spTrigT.setVisible(not ws)
        self.spTrigZ.setVisible(ws)

    def suggest_breach(self):
        if self.cur is None:
            return
        from ..engine.unsteady import froehlich_2008
        try:
            d = self._read()
        except ValueError as e:
            warn(self, str(e))
            return
        st = InlineStructure(self.cur.rs, d["name"], d["crest"], d["weir_c"], d["shape"],
                             d["gates"], d["width"], self.project.units, d["breach"])
        st.breach["bottom_el"] = self.spBot.value()
        over = ask(self, "¿La falla es por sobrevertimiento?\n\nSí = sobrevertimiento "
                         "(el agua pasa por encima de la presa).\nNo = tubificación "
                         "(erosión interna, piping).")
        try:
            f = froehlich_2008(self.reach(), st, self.project.units, over)
        except ValueError as e:
            warn(self, str(e))
            return
        u = self.main.ulen()
        self.spBw.setValue(round(f["width"], 2))
        self.spBz.setValue(f["side_z"])
        self.spForm.setValue(round(f["form_h"], 3))
        self.gbBreach.setChecked(True)
        info(self, "Froehlich (2008), %s:\n\n"
                   "Volumen sobre el fondo de la brecha: %.4g %s³ (secciones del modelo aguas "
                   "arriba)\nAltura de la brecha: %.2f %s\nAncho medio: %.1f %s\n"
                   "Ancho de fondo: %.1f %s   ·   Talud: %.1f H:1V\n"
                   "Tiempo de formación: %.2f h\n\n"
                   "Si el embalse se extiende más allá de las secciones del modelo, el volumen "
                   "real es mayor: revise los valores."
                 % ("sobrevertimiento" if over else "tubificación", f["volume"], u, f["hb"], u,
                    f["b_avg"], u, f["width"], u, f["side_z"], f["form_h"]))
        self.preview()

    def _ask_rs(self, default, exclude=None):
        r = self.reach()
        v, ok = QInputDialog.getDouble(self, "Estructura en línea",
                                       "River Station de la estructura (entre dos secciones):",
                                       default, -1e9, 1e9, 3)
        if not ok:
            return None
        if r.find(v) or (r.find_structure(v) not in (None, exclude)):
            warn(self, "Ya existe una sección o estructura con RS %g." % v)
            return None
        if not any(r.xs[i].rs > v > r.xs[i + 1].rs for i in range(len(r.xs) - 1)):
            warn(self, "La RS debe quedar entre dos secciones del tramo.")
            return None
        other = r.structure_in_interval(v, exclude)
        if other is not None:
            warn(self, "Entre esas dos secciones ya está la estructura RS %s; solo cabe una "
                       "por intervalo (agregue una sección intermedia)." % other.label())
            return None
        return v

    def new(self):
        r = self.reach()
        if not r or len(r.xs) < 2:
            warn(self, "El tramo necesita al menos 2 secciones.")
            return
        if not self.commit(False):
            return
        r.sort()
        i = len(r.xs) // 2 - 1
        default = 0.5 * (r.xs[i].rs + r.xs[i + 1].rs)
        rs = self._ask_rs(default)
        if rs is None:
            return
        U = next(r.xs[k] for k in range(len(r.xs) - 1) if r.xs[k].rs > rs > r.xs[k + 1].rs)
        z = round(U.ch_min + 0.6 * (U.lob_elev - U.ch_min), 3)
        ztop = round(U.zmax + 0.5, 3)
        st = InlineStructure(rs, "Vertedero %d" % (len(self._items()) + 1),
                             crest=[[U.sta[0], ztop], [U.bank_l, z], [U.bank_r, z],
                                    [U.sta[-1], ztop]],
                             units=self.project.units)
        r.structures.append(st)
        self.project.modified = True
        self.cur = None
        self.fill_list(select=rs)
        self.geometryChanged.emit()

    def delete(self):
        r = self.reach()
        if self.cur is None or not ask(self, "¿Eliminar la estructura RS %s?" % self.cur.label()):
            return
        r.structures.remove(self.cur)
        self.cur = None
        self.project.modified = True
        self.fill_list()
        self.geometryChanged.emit()

    def change_rs(self):
        if self.cur is None or not self.commit(False):
            return
        rs = self._ask_rs(self.cur.rs, self.cur)
        if rs is None:
            return
        self.cur.rs = rs
        self.project.modified = True
        sel = rs
        self.cur = None
        self.fill_list(select=sel)
        self.geometryChanged.emit()

    def closeEvent(self, ev):
        if not self.commit(False):
            ev.ignore()
            return
        super().closeEvent(ev)
