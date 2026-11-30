# -*- coding: utf-8 -*-
"""Editor de datos de flujo permanente y condiciones de borde
(equivalente a 'Steady Flow Data' de HEC-RAS)."""
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QPushButton,
    QTableWidget, QHeaderView, QComboBox, QInputDialog, QLineEdit, QGroupBox)

from ..engine.solver import BC_LABELS
from .common import item, parse_float, warn, info

BC_KEYS = ["", "known_ws", "normal", "critical"]


class BoundaryDialog(QDialog):
    """Condiciones de borde por tramo y perfil."""

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("Condiciones de borde – Flujo permanente")
        self.resize(900, 450)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(
            "Subcrítico requiere condición aguas abajo; supercrítico, aguas arriba; "
            "mixto, ambas.\nValor: nivel (W.S.) para 'Nivel conocido', pendiente "
            "(m/m) para 'Profundidad normal'. Los extremos conectados a una unión no "
            "necesitan condición de borde."))
        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["Tramo", "Perfil", "Aguas arriba", "Valor",
                                            "Aguas abajo", "Valor"])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.tbl, 1)
        hb = QHBoxLayout()
        b = QPushButton("Copiar perfil 1 a todos los perfiles")
        b.clicked.connect(self.copy_first)
        hb.addWidget(b)
        hb.addStretch(1)
        b = QPushButton("Aceptar")
        b.clicked.connect(self.accept_data)
        hb.addWidget(b)
        b = QPushButton("Cancelar")
        b.clicked.connect(self.reject)
        hb.addWidget(b)
        v.addLayout(hb)
        self.rows = []
        self.fill()

    def _combo(self, cur):
        c = QComboBox()
        for k in BC_KEYS:
            c.addItem(BC_LABELS[k], k)
        c.setCurrentIndex(BC_KEYS.index(cur) if cur in BC_KEYS else 0)
        return c

    def fill(self):
        p = self.project
        p.sync_flow_tables()
        self.rows = []
        n = sum(1 for _ in p.reaches) * p.n_profiles()
        self.tbl.setRowCount(n)
        row = 0
        for r in p.reaches:
            bc = p.bcs[r.key]
            for j, pn in enumerate(p.profiles):
                self.tbl.setItem(row, 0, item(r.label, False))
                self.tbl.setItem(row, 1, item(pn, False))
                for col, side in ((2, "up"), (4, "dn")):
                    d = bc[side][j] or {}
                    cb = self._combo(d.get("type", ""))
                    self.tbl.setCellWidget(row, col, cb)
                    val = d.get("value")
                    jn = p.junction_up_of(r.key) if side == "up" else p.junction_down_of(r.key)
                    if jn is not None:
                        cb.setEnabled(False)
                        cb.setToolTip("Extremo conectado a la unión %s: el nivel se transfiere "
                                      "desde los tramos vecinos." % jn.get("name", ""))
                        self.tbl.setItem(row, col + 1, item("unión %s" % jn.get("name", ""),
                                                            False))
                    else:
                        self.tbl.setItem(row, col + 1, item("" if val is None else "%g" % val))
                self.rows.append((r.key, j))
                row += 1

    def copy_first(self):
        first = {}
        for row, (key, j) in enumerate(self.rows):
            if j == 0:
                first[key] = [self.tbl.cellWidget(row, 2).currentIndex(),
                              self.tbl.item(row, 3).text(),
                              self.tbl.cellWidget(row, 4).currentIndex(),
                              self.tbl.item(row, 5).text()]
            else:
                f = first.get(key)
                if f:
                    for col, k in ((2, 0), (4, 2)):
                        if self.tbl.cellWidget(row, col).isEnabled():
                            self.tbl.cellWidget(row, col).setCurrentIndex(f[k])
                            self.tbl.setItem(row, col + 1, item(f[k + 1]))

    def accept_data(self):
        try:
            for row, (key, j) in enumerate(self.rows):
                for col, side in ((2, "up"), (4, "dn")):
                    if not self.tbl.cellWidget(row, col).isEnabled():
                        continue
                    t = self.tbl.cellWidget(row, col).currentData()
                    it = self.tbl.item(row, col + 1)
                    val = parse_float(it.text() if it else "")
                    if t in ("known_ws", "normal") and val is None:
                        raise ValueError("Falta el valor en la fila %d (%s)." %
                                         (row + 1, "aguas arriba" if side == "up" else "aguas abajo"))
                    if t == "normal" and val is not None and val <= 0:
                        raise ValueError("La pendiente debe ser positiva (fila %d)." % (row + 1))
                    self.project.bcs[key][side][j] = {"type": t, "value": val}
        except ValueError as e:
            warn(self, str(e))
            return
        self.project.modified = True
        self.accept()


class FlowEditor(QDialog):
    flowChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Datos de Flujo Permanente")
        self.resize(900, 500)
        v = QVBoxLayout(self)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Título del flujo:"))
        self.edTitle = QLineEdit()
        hb.addWidget(self.edTitle, 1)
        hb.addWidget(QLabel("Número de perfiles:"))
        self.spN = QSpinBox()
        self.spN.setRange(1, 100)
        hb.addWidget(self.spN)
        b = QPushButton("Condiciones de borde...")
        b.clicked.connect(self.edit_bcs)
        hb.addWidget(b)
        v.addLayout(hb)

        gb = QGroupBox("Caudales por ubicación (el caudal aplica desde la RS indicada "
                       "hacia aguas abajo hasta el siguiente cambio)")
        gv = QVBoxLayout(gb)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Tramo:"))
        self.cbReach = QComboBox()
        hb.addWidget(self.cbReach, 1)
        hb.addWidget(QLabel("RS:"))
        self.cbRS = QComboBox()
        hb.addWidget(self.cbRS)
        b = QPushButton("Agregar cambio de caudal")
        b.clicked.connect(self.add_location)
        hb.addWidget(b)
        b = QPushButton("Eliminar fila")
        b.clicked.connect(self.del_location)
        hb.addWidget(b)
        gv.addLayout(hb)
        self.tbl = QTableWidget()
        self.tbl.horizontalHeader().sectionDoubleClicked.connect(self.rename_profile)
        gv.addWidget(self.tbl, 1)
        gv.addWidget(QLabel("<i>Doble clic en el encabezado de un perfil para renombrarlo.</i>"))
        v.addWidget(gb, 1)

        hb = QHBoxLayout()
        hb.addStretch(1)
        b = QPushButton("Aplicar datos")
        b.clicked.connect(self.apply)
        hb.addWidget(b)
        b = QPushButton("Cerrar")
        b.clicked.connect(self.close)
        hb.addWidget(b)
        v.addLayout(hb)

        self.cbReach.currentIndexChanged.connect(self.fill_rs)
        self.spN.valueChanged.connect(self.set_nprof)
        self.rowkeys = []
        self.refresh()

    @property
    def project(self):
        return self.main.project

    def refresh(self):
        p = self.project
        p.sync_flow_tables()
        self.edTitle.setText(p.flow_title)
        self.spN.blockSignals(True)
        self.spN.setValue(p.n_profiles())
        self.spN.blockSignals(False)
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in p.reaches:
            self.cbReach.addItem(r.label, r.key)
        self.cbReach.blockSignals(False)
        self.fill_rs()
        self.fill_table()

    def fill_rs(self, *_):
        self.cbRS.clear()
        r = self.project.reach_by_key(self.cbReach.currentData())
        if r:
            for xs in r.xs:
                self.cbRS.addItem(xs.rs_label(), xs.rs)

    def fill_table(self):
        p = self.project
        self.rowkeys = []
        np_ = p.n_profiles()
        self.tbl.clear()
        self.tbl.setColumnCount(2 + np_)
        self.tbl.setHorizontalHeaderLabels(["Tramo", "RS"] + list(p.profiles))
        rows = []
        for r in p.reaches:
            for f in sorted(p.flows.get(r.key, []), key=lambda f: -f["rs"]):
                rows.append((r, f))
        self.tbl.setRowCount(len(rows))
        for i, (r, f) in enumerate(rows):
            self.tbl.setItem(i, 0, item(r.label, False))
            self.tbl.setItem(i, 1, item("%g" % f["rs"], False))
            for j in range(np_):
                self.tbl.setItem(i, 2 + j, item("%g" % f["q"][j], align_right=True))
            self.rowkeys.append((r.key, f))
        self.tbl.resizeColumnsToContents()

    def _read_table(self):
        for i, (key, f) in enumerate(self.rowkeys):
            q = []
            for j in range(self.project.n_profiles()):
                it = self.tbl.item(i, 2 + j)
                v = parse_float(it.text() if it else "")
                if v is None or v <= 0:
                    raise ValueError("Caudal inválido en fila %d, perfil %s." %
                                     (i + 1, self.project.profiles[j]))
                q.append(v)
            f["q"] = q

    def set_nprof(self, n):
        try:
            self._read_table()
        except ValueError:
            pass
        p = self.project
        while len(p.profiles) < n:
            p.profiles.append("PF %d" % (len(p.profiles) + 1))
        p.profiles = p.profiles[:n]
        p.sync_flow_tables()
        p.modified = True
        self.fill_table()

    def rename_profile(self, col):
        j = col - 2
        if j < 0:
            return
        p = self.project
        t, ok = QInputDialog.getText(self, "Renombrar perfil", "Nombre:", text=p.profiles[j])
        if ok and t.strip():
            if t.strip() in p.profiles:
                warn(self, "Ya existe un perfil con ese nombre.")
                return
            p.profiles[j] = t.strip()
            p.modified = True
            self.tbl.setHorizontalHeaderItem(col, item(t.strip()))

    def add_location(self):
        key = self.cbReach.currentData()
        rs = self.cbRS.currentData()
        if key is None or rs is None:
            return
        try:
            self._read_table()
        except ValueError:
            pass
        fl = self.project.flows.setdefault(key, [])
        if any(abs(f["rs"] - rs) < 1e-6 for f in fl):
            warn(self, "Ya existe un cambio de caudal en esa RS.")
            return
        prev = fl[0]["q"] if fl else [0.0] * self.project.n_profiles()
        fl.append({"rs": rs, "q": list(prev)})
        self.project.modified = True
        self.fill_table()

    def del_location(self):
        i = self.tbl.currentRow()
        if i < 0 or i >= len(self.rowkeys):
            return
        key, f = self.rowkeys[i]
        self.project.flows[key].remove(f)
        self.project.modified = True
        self.fill_table()

    def apply(self):
        try:
            self._read_table()
        except ValueError as e:
            warn(self, str(e))
            return False
        self.project.flow_title = self.edTitle.text()
        self.project.modified = True
        self.flowChanged.emit()
        return True

    def edit_bcs(self):
        try:
            self._read_table()
        except ValueError:
            pass
        BoundaryDialog(self.project, self).exec()
        self.flowChanged.emit()
