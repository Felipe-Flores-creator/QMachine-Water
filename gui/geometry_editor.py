# -*- coding: utf-8 -*-
"""Editor de datos geométricos (equivalente a 'Geometric Data' de HEC-RAS)."""
import copy

from qgis.PyQt.QtCore import Qt, pyqtSignal, QTimer
from qgis.PyQt.QtWidgets import (
    QDialog, QHBoxLayout, QVBoxLayout, QGridLayout, QGroupBox, QLabel,
    QComboBox, QListWidget, QPushButton, QLineEdit, QTableWidget, QSplitter,
    QTabWidget, QWidget, QCheckBox, QHeaderView, QInputDialog, QAbstractItemView,
    QListWidgetItem, QDoubleSpinBox, QApplication)

from ..engine.xsection import CrossSection
from ..engine.project import Reach, interpolate_reach
from .common import (PlotWidget, spin, item, parse_float, warn, ask, info,
                     C_GROUND, C_GROUND_FILL, C_BANK, C_INEFF, C_LEVEE, draw_n_labels)


class StaElevTable(QTableWidget):
    def __init__(self, headers=("Estación", "Elevación"), parent=None):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(list(headers))
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setDefaultSectionSize(20)

    def set_rows(self, rows):
        self.blockSignals(True)
        self.setRowCount(0)
        self.setRowCount(len(rows) + 5)
        for i, r in enumerate(rows):
            for j, v in enumerate(r):
                self.setItem(i, j, item("%.10g" % round(v, 6)))
        self.blockSignals(False)

    def get_rows(self):
        out = []
        for i in range(self.rowCount()):
            vals = []
            for j in range(self.columnCount()):
                it = self.item(i, j)
                vals.append(parse_float(it.text()) if it else None)
            if all(v is None for v in vals):
                continue
            if any(v is None for v in vals):
                raise ValueError("Fila %d incompleta." % (i + 1))
            out.append(vals)
        return out

    def insert_row(self):
        r = max(self.currentRow(), 0)
        self.insertRow(r)

    def delete_rows(self):
        rows = sorted({i.row() for i in self.selectedIndexes()}, reverse=True)
        for r in rows:
            self.removeRow(r)

    def keyPressEvent(self, ev):
        # pegar desde Excel (Ctrl+V)
        if ev.key() == Qt.Key.Key_V and (ev.modifiers() & Qt.KeyboardModifier.ControlModifier):
            from qgis.PyQt.QtWidgets import QApplication
            text = QApplication.clipboard().text()
            r0 = max(self.currentRow(), 0)
            c0 = max(self.currentColumn(), 0)
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if r0 + len(lines) > self.rowCount():
                self.setRowCount(r0 + len(lines) + 5)
            for i, ln in enumerate(lines):
                for j, v in enumerate(ln.replace(";", "\t").split("\t")):
                    if c0 + j < self.columnCount():
                        self.setItem(r0 + i, c0 + j, item(v.strip()))
            return
        super().keyPressEvent(ev)


class GeometryEditor(QDialog):
    geometryChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Datos Geométricos – Editor de Secciones Transversales")
        self.resize(1250, 720)
        self.cur = None      # (reach, xs)
        self._loading = False

        root = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        # -------- panel izquierdo: tramos y secciones
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel("Río / Tramo:"))
        self.cbReach = QComboBox()
        lv.addWidget(self.cbReach)
        hb = QHBoxLayout()
        b = QPushButton("Nuevo tramo")
        b.clicked.connect(self.new_reach)
        hb.addWidget(b)
        b = QPushButton("Renombrar")
        b.clicked.connect(self.rename_reach)
        hb.addWidget(b)
        b = QPushButton("Eliminar")
        b.clicked.connect(self.delete_reach)
        hb.addWidget(b)
        lv.addLayout(hb)
        lv.addWidget(QLabel("River Station (RS):"))
        self.lstXS = QListWidget()
        self.lstXS.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        lv.addWidget(self.lstXS, 1)
        grid = QGridLayout()
        for i, (txt, fn) in enumerate([
                ("Nueva XS...", self.new_xs), ("Copiar XS...", self.copy_xs),
                ("Renombrar RS...", self.rename_rs), ("Eliminar XS", self.delete_xs),
                ("Interpolar XS...", self.interpolate),
                ("Ajustar elevaciones...", self.adjust_elev)]):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
        lv.addLayout(grid)
        hb = QHBoxLayout()
        b = QPushButton("Uniones...")
        b.setToolTip("Uniones entre tramos (confluencias y bifurcaciones)")
        b.clicked.connect(lambda: self.main.show_junctions())
        hb.addWidget(b)
        b = QPushButton("Estructuras en línea...")
        b.setToolTip("Vertederos y compuertas entre dos secciones")
        b.clicked.connect(lambda: self.main.show_structures())
        hb.addWidget(b)
        b = QPushButton("Puentes y alcantarillas...")
        b.setToolTip("Puentes con pilas y alcantarillas bajo caminos")
        b.clicked.connect(lambda: self.main.show_crossings())
        hb.addWidget(b)
        lv.addLayout(hb)
        split.addWidget(left)

        # -------- panel central: datos de la sección
        mid = QWidget()
        mv = QVBoxLayout(mid)
        self.lblXS = QLabel("<b>Sin sección seleccionada</b>")
        mv.addWidget(self.lblXS)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Descripción:"))
        self.edDesc = QLineEdit()
        hb.addWidget(self.edDesc)
        mv.addLayout(hb)
        self.tabs = QTabWidget()
        mv.addWidget(self.tabs, 1)

        # Pestaña 1: estación-elevación + datos básicos
        t1 = QWidget()
        g1 = QHBoxLayout(t1)
        tv = QVBoxLayout()
        tv.addWidget(QLabel("Coordenadas Estación-Elevación"))
        self.tblSE = StaElevTable()
        tv.addWidget(self.tblSE, 1)
        hb = QGridLayout()
        for i, (txt, fn) in enumerate((
                ("Insertar fila", lambda: self.tblSE.insert_row()),
                ("Borrar filas", lambda: self.tblSE.delete_rows()),
                ("Agregar 10", lambda: self.tblSE.setRowCount(self.tblSE.rowCount() + 10)))):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            hb.addWidget(b, i // 2, i % 2)
        tv.addLayout(hb)
        g1.addLayout(tv, 3)

        fv = QVBoxLayout()
        gb = QGroupBox("Longitudes aguas abajo")
        gl = QGridLayout(gb)
        self.spLen = [spin(0, 0, 1e7, 3) for _ in range(3)]
        for i, t in enumerate(("LOB", "Canal", "ROB")):
            gl.addWidget(QLabel(t), 0, i)
            gl.addWidget(self.spLen[i], 1, i)
        fv.addWidget(gb)
        gb = QGroupBox("n de Manning")
        gl = QGridLayout(gb)
        self.spN = [spin(0.035, 0.001, 1.0, 4, 0.005) for _ in range(3)]
        for i, t in enumerate(("LOB", "Canal", "ROB")):
            gl.addWidget(QLabel(t), 0, i)
            gl.addWidget(self.spN[i], 1, i)
        fv.addWidget(gb)
        gb = QGroupBox("Estaciones de banca del canal")
        gl = QGridLayout(gb)
        self.spBank = [spin(0, -1e7, 1e7, 3) for _ in range(2)]
        gl.addWidget(QLabel("Izquierda"), 0, 0)
        gl.addWidget(QLabel("Derecha"), 0, 1)
        gl.addWidget(self.spBank[0], 1, 0)
        gl.addWidget(self.spBank[1], 1, 1)
        fv.addWidget(gb)
        gb = QGroupBox("Coef. de contracción / expansión")
        gl = QGridLayout(gb)
        self.spCC = spin(0.1, 0, 1, 2, 0.05)
        self.spCE = spin(0.3, 0, 1, 2, 0.05)
        gl.addWidget(QLabel("Contracción"), 0, 0)
        gl.addWidget(QLabel("Expansión"), 0, 1)
        gl.addWidget(self.spCC, 1, 0)
        gl.addWidget(self.spCE, 1, 1)
        fv.addWidget(gb)
        fv.addStretch(1)
        g1.addLayout(fv, 2)
        self.tabs.addTab(t1, "Sección transversal")

        # Pestaña 2: áreas inefectivas y diques
        t2 = QWidget()
        v2 = QVBoxLayout(t2)
        self.ine = self._lr_group("Áreas de flujo inefectivo (no permanentes)", v2)
        self.lev = self._lr_group("Diques (Levees)", v2)
        lb = QLabel(
            "<i>Inefectiva: el agua a la izquierda (derecha) de la estación no "
            "conduce caudal hasta que el nivel supera la elevación indicada.<br>"
            "Dique: el agua no pasa al otro lado de la estación hasta que el "
            "nivel supera la cota del dique.</i>")
        lb.setWordWrap(True)
        v2.addWidget(lb)
        v2.addStretch(1)
        self.tabs.addTab(t2, "Inefectivas / Diques")

        # Pestaña 3: n horizontal
        t3 = QWidget()
        v3 = QVBoxLayout(t3)
        self.chkNH = QCheckBox("Usar variación horizontal del n de Manning")
        v3.addWidget(self.chkNH)
        lb = QLabel("<i>Reemplaza los valores LOB/Canal/ROB.</i>")
        lb.setWordWrap(True)
        v3.addWidget(lb)
        self.tblNH = StaElevTable(("Estación inicial", "n"))
        v3.addWidget(self.tblNH, 1)
        self.tabs.addTab(t3, "n horizontal")

        hb = QHBoxLayout()
        self.btnApply = QPushButton("Aplicar datos")
        self.btnApply.setDefault(True)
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
        # Los QDoubleSpinBox con rangos grandes (p. ej. ±1e7) piden un ancho mínimo
        # enorme, lo que dejaba al gráfico sin espacio. Se limita su ancho mínimo al
        # necesario para mostrar valores de hasta ±99999 (según el estilo activo).
        for sb in mid.findChildren(QDoubleSpinBox):
            ref = QDoubleSpinBox()
            ref.setDecimals(sb.decimals())
            ref.setRange(-99999, 99999)
            w_ref = ref.minimumSizeHint().width()
            if sb.minimumSizeHint().width() > w_ref:
                sb.setMinimumWidth(w_ref)
            ref.deleteLater()
        split.addWidget(mid)

        # -------- panel derecho: gráfico
        self.plot = PlotWidget()
        self.plot.setMinimumWidth(320)
        split.addWidget(self.plot)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 1)
        split.setSizes([230, 560, 460])
        self.split = split
        self._fitted = False

        self.cbReach.currentIndexChanged.connect(self.fill_xs_list)
        self.lstXS.currentRowChanged.connect(self.on_xs_selected)
        self.refresh()

    # ------------------------------------------------------------ helpers
    def showEvent(self, ev):
        super().showEvent(ev)
        if not self._fitted:
            self._fitted = True
            QTimer.singleShot(0, self._fit_to_screen)

    def _fit_to_screen(self):
        """Tamaño inicial que quepa en la pantalla y deje espacio al gráfico."""
        scr = self.screen() or QApplication.primaryScreen()
        av = scr.availableGeometry() if scr is not None else None
        w, h = 1500, 760
        if av is not None:
            w = min(max(w, self.minimumSizeHint().width()), int(av.width() * 0.95))
            h = min(h, int(av.height() * 0.9))
        self.resize(w, h)
        left = self.split.widget(0).minimumSizeHint().width()
        mid_min = self.split.widget(1).minimumSizeHint().width()
        rest = max(w - left - 30, 0)
        mid = max(mid_min, int(rest * 0.55))
        self.split.setSizes([left, mid, max(rest - mid, 320)])

    def _lr_group(self, title, layout):
        gb = QGroupBox(title)
        gb.setCheckable(True)
        gb.setChecked(False)
        gl = QGridLayout(gb)
        sp = {}
        # Tabla compacta 2x2 (filas Izquierda/Derecha, columnas Estación/Elevación)
        gl.addWidget(QLabel("Estación"), 0, 1)
        gl.addWidget(QLabel("Elevación"), 0, 2)
        gl.addWidget(QLabel("Izquierda"), 1, 0)
        gl.addWidget(QLabel("Derecha"), 2, 0)
        for k, r, c in (("l_sta", 1, 1), ("l_elev", 1, 2), ("r_sta", 2, 1), ("r_elev", 2, 2)):
            e = QLineEdit()
            e.setPlaceholderText("(vacío)")
            e.setMinimumWidth(50)
            gl.addWidget(e, r, c)
            sp[k] = e
        layout.addWidget(gb)
        sp["box"] = gb
        return sp

    @property
    def project(self):
        return self.main.project

    def current_reach(self):
        i = self.cbReach.currentIndex()
        if 0 <= i < len(self.project.reaches):
            return self.project.reaches[i]
        return None

    def refresh(self, keep=True):
        sel_key = None
        sel_rs = None
        if keep and self.cur:
            sel_key, sel_rs = self.cur[0].key, self.cur[1].rs
        self.cur = None
        self.cbReach.blockSignals(True)
        self.cbReach.clear()
        for r in self.project.reaches:
            self.cbReach.addItem(r.label)
        idx = 0
        for i, r in enumerate(self.project.reaches):
            if r.key == sel_key:
                idx = i
        self.cbReach.setCurrentIndex(idx)
        self.cbReach.blockSignals(False)
        self.fill_xs_list(select_rs=sel_rs)

    def fill_xs_list(self, *_args, select_rs=None):
        if not isinstance(select_rs, (float, int)) or isinstance(select_rs, bool):
            select_rs = None
        self.commit(False)
        self.cur = None
        self.lstXS.blockSignals(True)
        self.lstXS.clear()
        r = self.current_reach()
        row = 0
        if r:
            r.sort()
            for i, xs in enumerate(r.xs):
                it = QListWidgetItem(xs.rs_label())
                self.lstXS.addItem(it)
                if select_rs is not None and abs(xs.rs - select_rs) < 1e-6:
                    row = i
        self.lstXS.blockSignals(False)
        if r and r.xs:
            self.lstXS.setCurrentRow(row)
            self.on_xs_selected(row)
        else:
            self.load_xs(None)

    def on_xs_selected(self, row):
        if self._loading:
            return
        if self.cur is not None and not self.commit(False):
            # datos inválidos: volver a la sección anterior
            self._loading = True
            r = self.cur[0]
            self.lstXS.setCurrentRow(r.xs.index(self.cur[1]))
            self._loading = False
            return
        r = self.current_reach()
        if r and 0 <= row < len(r.xs):
            self.load_xs(r, r.xs[row])
        else:
            self.load_xs(None)

    # --------------------------------------------------------- load/save
    def load_xs(self, reach, xs=None):
        self._loading = True
        self.cur = (reach, xs) if xs is not None else None
        en = xs is not None
        for w in (self.tabs, self.edDesc, self.btnApply):
            w.setEnabled(en)
        if not en:
            self.lblXS.setText("<b>Sin sección seleccionada</b>")
            self.tblSE.set_rows([])
            if self.plot.ok:
                self.plot.new_axes()
                self.plot.draw()
            self._loading = False
            return
        self.lblXS.setText("<b>%s &nbsp; RS: %s</b>%s" % (
            reach.label, xs.rs_label(), " &nbsp;(interpolada)" if xs.interp else ""))
        self.edDesc.setText(xs.desc or "")
        self.tblSE.set_rows(list(zip(xs.sta, xs.elev)))
        for s, v in zip(self.spLen, (xs.len_l, xs.len_c, xs.len_r)):
            s.setValue(v)
        for s, v in zip(self.spN, (xs.n_l, xs.n_c, xs.n_r)):
            s.setValue(v)
        self.spBank[0].setValue(xs.bank_l)
        self.spBank[1].setValue(xs.bank_r)
        self.spCC.setValue(xs.cc)
        self.spCE.setValue(xs.ce)
        for grp, d in ((self.ine, xs.ineff), (self.lev, xs.levee)):
            grp["box"].setChecked(bool(d))
            for k in ("l_sta", "l_elev", "r_sta", "r_elev"):
                v = (d or {}).get(k)
                grp[k].setText("" if v is None else "%g" % v)
        self.chkNH.setChecked(bool(xs.n_horiz))
        self.tblNH.set_rows(xs.n_horiz or [])
        self._loading = False
        self.draw_xs(xs)

    def _read_widgets(self):
        rows = self.tblSE.get_rows()
        if len(rows) < 2:
            raise ValueError("Se necesitan al menos 2 puntos estación-elevación.")
        for a, b in zip(rows, rows[1:]):
            if b[0] < a[0]:
                raise ValueError("Las estaciones deben ser crecientes (fila con "
                                 "estación %.3f después de %.3f)." % (b[0], a[0]))
        bl, br = self.spBank[0].value(), self.spBank[1].value()
        if bl > br:
            raise ValueError("La banca izquierda debe ser menor que la derecha.")
        if bl < rows[0][0] - 1e-9 or br > rows[-1][0] + 1e-9:
            raise ValueError("Las estaciones de banca deben estar dentro de la sección.")

        def lr(grp):
            if not grp["box"].isChecked():
                return None
            return {k: parse_float(grp[k].text()) for k in ("l_sta", "l_elev", "r_sta", "r_elev")}
        nh = None
        if self.chkNH.isChecked():
            nh = self.tblNH.get_rows()
            if not nh:
                raise ValueError("La tabla de n horizontal está vacía.")
        return dict(sta=[r[0] for r in rows], elev=[r[1] for r in rows],
                    desc=self.edDesc.text(), bank_l=bl, bank_r=br,
                    len_l=self.spLen[0].value(), len_c=self.spLen[1].value(),
                    len_r=self.spLen[2].value(), n_l=self.spN[0].value(),
                    n_c=self.spN[1].value(), n_r=self.spN[2].value(),
                    cc=self.spCC.value(), ce=self.spCE.value(),
                    ineff=lr(self.ine), levee=lr(self.lev), n_horiz=nh)

    def commit(self, explicit=False):
        """Guarda los widgets en la sección actual. Devuelve False si hay
        errores."""
        if self._loading or not self.cur:
            return True
        reach, xs = self.cur
        try:
            d = self._read_widgets()
        except ValueError as e:
            warn(self, "RS %s: %s" % (xs.rs_label(), e))
            return False
        old = xs.to_dict()
        new = dict(old)
        new.update(d)
        if new != old:
            try:
                tmp = CrossSection.from_dict(new)
            except Exception as e:  # pragma: no cover
                warn(self, str(e))
                return False
            xs.__dict__.update(tmp.__dict__)
            self.project.modified = True
            self.geometryChanged.emit()
        if explicit:
            self.draw_xs(xs)
        return True

    def preview(self):
        if not self.cur:
            return
        try:
            d = self._read_widgets()
            tmp = CrossSection(self.cur[1].rs, d.pop("sta"), d.pop("elev"), **d)
            self.draw_xs(tmp)
        except ValueError as e:
            warn(self, str(e))

    def draw_xs(self, xs):
        if not self.plot.ok:
            return
        ax = self.plot.new_axes()
        ax.fill_between(xs.sta, xs.elev, min(xs.elev) - 0.5, color=C_GROUND_FILL, alpha=0.6)
        ax.plot(xs.sta, xs.elev, "-o", color=C_GROUND, ms=3, lw=1.2, label="Terreno")
        ax.plot([xs.bank_l, xs.bank_r], [xs.lob_elev, xs.rob_elev], "o", color=C_BANK,
                ms=7, label="Bancas")
        if xs.ineff:
            d = xs.ineff
            if d["l_sta"] is not None and d["l_elev"] is not None:
                ax.plot([xs.sta[0], d["l_sta"], d["l_sta"]],
                        [d["l_elev"], d["l_elev"], min(xs.elev)], "--", color=C_INEFF)
            if d["r_sta"] is not None and d["r_elev"] is not None:
                ax.plot([d["r_sta"], d["r_sta"], xs.sta[-1]],
                        [min(xs.elev), d["r_elev"], d["r_elev"]], "--", color=C_INEFF)
        if xs.levee:
            d = xs.levee
            for s, e in ((d["l_sta"], d["l_elev"]), (d["r_sta"], d["r_elev"])):
                if s is not None and e is not None:
                    ax.plot([s], [e], "^", color=C_LEVEE, ms=10)
        # textos de n (centrados en su zona, sin superponerse)
        pad = draw_n_labels(ax, xs)
        u = self.main.ulen()
        ax.set_xlabel("Estación (%s)" % u)
        ax.set_ylabel("Elevación (%s)" % u)
        ax.set_title("RS %s  %s" % (xs.rs_label(), xs.desc or ""), fontsize=9, pad=pad)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7, loc="best")
        self.plot.draw()

    # -------------------------------------------------------- operations
    def new_reach(self):
        river, ok = QInputDialog.getText(self, "Nuevo tramo", "Nombre del río:", text="Río")
        if not ok or not river:
            return
        reach, ok = QInputDialog.getText(self, "Nuevo tramo", "Nombre del tramo:",
                                         text="Tramo %d" % (len(self.project.reaches) + 1))
        if not ok or not reach:
            return
        r = Reach(river, reach)
        if self.project.reach_by_key(r.key):
            warn(self, "Ya existe ese río/tramo.")
            return
        self.project.reaches.append(r)
        self.project.sync_flow_tables()
        self.project.modified = True
        self.refresh(False)
        self.cbReach.setCurrentIndex(len(self.project.reaches) - 1)
        self.geometryChanged.emit()

    def rename_reach(self):
        r = self.current_reach()
        if not r:
            return
        river, ok = QInputDialog.getText(self, "Renombrar", "Río:", text=r.river)
        if not ok:
            return
        reach, ok = QInputDialog.getText(self, "Renombrar", "Tramo:", text=r.reach)
        if not ok:
            return
        old = r.key
        r.river, r.reach = river, reach
        if self.project.reach_by_key(r.key) is not r:
            r.river, r.reach = old.split("|", 1)
            warn(self, "Ya existe ese río/tramo.")
            return
        self.project.rename_reach_key(old, r.key)
        self.project.modified = True
        self.refresh()
        self.geometryChanged.emit()

    def delete_reach(self):
        r = self.current_reach()
        if not r or not ask(self, "¿Eliminar el tramo %s y todas sus secciones?" % r.label):
            return
        self.cur = None
        self.project.reaches.remove(r)
        self.project.sync_flow_tables()
        self.project.modified = True
        self.refresh(False)
        self.geometryChanged.emit()

    def _ask_rs(self, title, default):
        v, ok = QInputDialog.getDouble(self, title, "River Station (RS):", default,
                                       -1e9, 1e9, 3)
        if not ok:
            return None
        r = self.current_reach()
        if r.find(v):
            warn(self, "Ya existe una sección con RS %g." % v)
            return None
        return v

    def new_xs(self):
        r = self.current_reach()
        if not r:
            if not self.project.reaches:
                self.new_reach()
            r = self.current_reach()
            if not r:
                return
        if not self.commit(False):
            return
        default = (r.xs[0].rs + 100) if r.xs else 1000.0
        rs = self._ask_rs("Nueva sección", default)
        if rs is None:
            return
        xs = CrossSection(rs, [0, 10, 12, 22, 24, 34], [5, 3, 0, 0, 3, 5],
                          bank_l=10, bank_r=24, len_l=100, len_c=100, len_r=100)
        r.xs.append(xs)
        self.project.modified = True
        self.cur = None
        self.fill_xs_list(select_rs=rs)
        self.geometryChanged.emit()

    def copy_xs(self):
        if not self.cur or not self.commit(False):
            return
        r, xs = self.cur
        rs = self._ask_rs("Copiar sección", xs.rs + 1)
        if rs is None:
            return
        new = xs.copy()
        new.rs = rs
        new.interp = False
        r.xs.append(new)
        self.project.modified = True
        self.cur = None
        self.fill_xs_list(select_rs=rs)
        self.geometryChanged.emit()

    def rename_rs(self):
        if not self.cur or not self.commit(False):
            return
        r, xs = self.cur
        rs = self._ask_rs("Renombrar RS", xs.rs)
        if rs is None:
            return
        for f in self.project.flows.get(r.key, []):
            if abs(f["rs"] - xs.rs) < 1e-6:
                f["rs"] = rs
        xs.rs = rs
        self.project.modified = True
        self.cur = None
        self.fill_xs_list(select_rs=rs)
        self.geometryChanged.emit()

    def delete_xs(self):
        if not self.cur:
            return
        r, xs = self.cur
        if not ask(self, "¿Eliminar la sección RS %s?" % xs.rs_label()):
            return
        self.cur = None
        r.xs.remove(xs)
        self.project.sync_flow_tables()
        self.project.modified = True
        self.fill_xs_list()
        self.geometryChanged.emit()

    def interpolate(self):
        r = self.current_reach()
        if not r or len(r.xs) < 2 or not self.commit(False):
            return
        d, ok = QInputDialog.getDouble(
            self, "Interpolación de secciones",
            "Distancia máxima entre secciones (%s):" % self.main.ulen(), 50.0, 0.1, 1e6, 2)
        if not ok:
            return
        n = interpolate_reach(r, d)
        self.project.modified = True
        self.cur = None
        self.fill_xs_list()
        self.geometryChanged.emit()
        info(self, "Se crearon %d secciones interpoladas (marcadas con *)." % n)

    def adjust_elev(self):
        if not self.cur or not self.commit(False):
            return
        r, xs = self.cur
        d, ok = QInputDialog.getDouble(self, "Ajustar elevaciones",
                                       "Sumar a todas las elevaciones de RS %s:" % xs.rs_label(),
                                       0.0, -1e5, 1e5, 3)
        if not ok or d == 0:
            return
        xs.elev = [z + d for z in xs.elev]
        for dct in (xs.ineff, xs.levee):
            if dct:
                for k in ("l_elev", "r_elev"):
                    if dct.get(k) is not None:
                        dct[k] += d
        xs.prepare()
        self.project.modified = True
        self.load_xs(r, xs)
        self.geometryChanged.emit()

    def closeEvent(self, ev):
        if not self.commit(False):
            ev.ignore()
            return
        super().closeEvent(ev)
