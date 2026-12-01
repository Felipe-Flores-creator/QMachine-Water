# -*- coding: utf-8 -*-
"""Editor de puentes y alcantarillas (equivalente al "Bridge/Culvert Data" del
editor geométrico de HEC-RAS)."""
import numpy as np
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QLabel, QListWidget,
    QPushButton, QLineEdit, QCheckBox, QComboBox, QInputDialog, QSplitter, QWidget,
    QStackedWidget, QSpinBox, QDoubleSpinBox)

from ..engine.crossings import Bridge, Culvert, PIER_SHAPES, LOW_METHODS, CULVERT_INLETS
from .common import (PlotWidget, spin, warn, ask, style_axes, style_legend, gradient_fill,
                     C_GROUND, C_GROUND_FILL, C_GROUND_DARK, C_STRUCT)
from .geometry_editor import StaElevTable


class CrossingDialog(QDialog):
    geometryChanged = pyqtSignal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.setWindowTitle("Puentes y alcantarillas")
        self.resize(1250, 720)
        self.cur = None
        self._loading = False
        root = QHBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split)

        # ---------------------------------------------------------- lista
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel("Río / Tramo:"))
        self.cbReach = QComboBox()
        lv.addWidget(self.cbReach)
        lv.addWidget(QLabel("Puentes y alcantarillas (RS):"))
        self.lst = QListWidget()
        lv.addWidget(self.lst, 1)
        g = QGridLayout()
        for i, (t, fn) in enumerate((("Nuevo puente...", lambda: self.new("bridge")),
                                     ("Nueva alcantarilla...", lambda: self.new("culvert")),
                                     ("Eliminar", self.delete),
                                     ("Cambiar RS...", self.change_rs))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        lv.addLayout(g)
        split.addWidget(left)

        # ---------------------------------------------------------- datos
        mid = QWidget()
        mv = QVBoxLayout(mid)
        self.lblSt = QLabel("<b>Sin estructura</b>")
        mv.addWidget(self.lblSt)
        hb = QHBoxLayout()
        hb.addWidget(QLabel("Nombre:"))
        self.edName = QLineEdit()
        hb.addWidget(self.edName, 1)
        mv.addLayout(hb)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._bridge_page())
        self.stack.addWidget(self._culvert_page())
        mv.addWidget(self.stack, 1)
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
            sb.setMinimumWidth(80)
        split.addWidget(mid)

        self.plot = PlotWidget()
        self.plot.setMinimumWidth(360)
        split.addWidget(self.plot)
        split.setSizes([220, 560, 470])

        self.cbReach.currentIndexChanged.connect(self.fill_list)
        self.lst.currentRowChanged.connect(self.on_select)
        self.refresh()

    # ------------------------------------------------------------ páginas
    def _bridge_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        gb = QGroupBox("Tablero (vista mirando aguas abajo)")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Ancho del tablero (sentido del flujo):"), 0, 0)
        self.spBWidth = spin(10, 0, 1e4, 2)
        gl.addWidget(self.spBWidth, 0, 1)
        gl.addWidget(QLabel("Coef. vertedero:"), 0, 2)
        self.spBWc = spin(1.44, 0.1, 10, 3, 0.05)
        gl.addWidget(self.spBWc, 0, 3)
        self.tblDeck = StaElevTable(("Estación", "Cota superior", "Cota inferior"))
        self.tblDeck.setMinimumHeight(115)
        gl.addWidget(self.tblDeck, 1, 0, 1, 4)
        b = QPushButton("Tablero horizontal...")
        b.setToolTip("Tablero a cotas fijas que cubre toda la sección aguas arriba")
        b.clicked.connect(self.flat_deck)
        gl.addWidget(b, 2, 0, 1, 2)
        v.addWidget(gb, 3)

        gb = QGroupBox("Pilas")
        gl = QGridLayout(gb)
        self.tblPiers = StaElevTable(("Estación del eje", "Ancho"))
        self.tblPiers.setMinimumHeight(95)
        gl.addWidget(self.tblPiers, 0, 0, 1, 4)
        b = QPushButton("Distribuir pilas...")
        b.setToolTip("Reparte N pilas iguales entre las bancas del cauce principal")
        b.clicked.connect(self.spread_piers)
        gl.addWidget(b, 1, 0, 1, 2)
        gl.addWidget(QLabel("Forma (Yarnell):"), 2, 0)
        self.cbPier = QComboBox()
        for k, (t, kk) in PIER_SHAPES.items():
            self.cbPier.addItem("%s (K = %.2f)" % (t, kk), k)
        gl.addWidget(self.cbPier, 2, 1, 1, 3)
        v.addWidget(gb, 2)

        gb = QGroupBox("Métodos y coeficientes")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Flujo bajo:"), 0, 0)
        self.cbLow = QComboBox()
        for k, t in LOW_METHODS.items():
            self.cbLow.addItem(t, k)
        gl.addWidget(self.cbLow, 0, 1, 1, 3)
        gl.addWidget(QLabel("Contracción Cc:"), 1, 0)
        self.spCc = spin(0.3, 0, 1, 2, 0.05)
        gl.addWidget(self.spCc, 1, 1)
        gl.addWidget(QLabel("Expansión Ce:"), 1, 2)
        self.spCe = spin(0.5, 0, 1, 2, 0.05)
        gl.addWidget(self.spCe, 1, 3)
        gl.addWidget(QLabel("Presión – Cd compuerta:"), 2, 0)
        self.spCd = spin(0.5, 0.05, 1.5, 3, 0.05)
        gl.addWidget(self.spCd, 2, 1)
        gl.addWidget(QLabel("C orificio:"), 2, 2)
        self.spCo = spin(0.8, 0.05, 1.5, 3, 0.05)
        gl.addWidget(self.spCo, 2, 3)
        v.addWidget(gb, 0)
        lb = QLabel("<i>Flujo bajo: método de energía (con control crítico en la abertura) "
                    "y Yarnell; se usa la respuesta de mayor energía. Presión: compuerta "
                    "Q = Cd·A·√(2g(H−Z/2)) u orificio Q = C·A·√(2gΔH). Sobre el tablero: "
                    "vertedero con sumergencia de Villemonte.</i>")
        lb.setWordWrap(True)
        v.addWidget(lb)
        return w

    def _culvert_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        gb = QGroupBox("Barriles")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Forma:"), 0, 0)
        self.cbCShape = QComboBox()
        self.cbCShape.addItem("Circular", "circular")
        self.cbCShape.addItem("Cajón (rectangular)", "box")
        self.cbCShape.currentIndexChanged.connect(self._cshape_changed)
        gl.addWidget(self.cbCShape, 0, 1)
        gl.addWidget(QLabel("N° de barriles:"), 0, 2)
        self.spBarrels = QSpinBox()
        self.spBarrels.setRange(1, 50)
        gl.addWidget(self.spBarrels, 0, 3)
        gl.addWidget(QLabel("Entrada (HDS-5):"), 1, 0)
        self.cbInlet = QComboBox()
        self.cbInlet.currentIndexChanged.connect(self._inlet_changed)
        gl.addWidget(self.cbInlet, 1, 1, 1, 3)
        self.lblRise = QLabel("Diámetro:")
        gl.addWidget(self.lblRise, 2, 0)
        self.spRise = spin(1.0, 0.05, 100, 3, 0.1)
        gl.addWidget(self.spRise, 2, 1)
        gl.addWidget(QLabel("Ancho (cajón):"), 2, 2)
        self.spSpan = spin(1.0, 0.05, 100, 3, 0.1)
        gl.addWidget(self.spSpan, 2, 3)
        gl.addWidget(QLabel("Largo:"), 3, 0)
        self.spLen = spin(20, 0.1, 1e4, 2)
        gl.addWidget(self.spLen, 3, 1)
        gl.addWidget(QLabel("n de Manning:"), 3, 2)
        self.spN = spin(0.013, 0.005, 0.2, 4, 0.001)
        gl.addWidget(self.spN, 3, 3)
        gl.addWidget(QLabel("Cota de entrada:"), 4, 0)
        self.spInvU = spin(0, -1e5, 1e5, 3)
        gl.addWidget(self.spInvU, 4, 1)
        gl.addWidget(QLabel("Cota de salida:"), 4, 2)
        self.spInvD = spin(0, -1e5, 1e5, 3)
        gl.addWidget(self.spInvD, 4, 3)
        gl.addWidget(QLabel("Pérdida de entrada Ke:"), 5, 0)
        self.spKe = spin(0.5, 0, 2, 2, 0.1)
        gl.addWidget(self.spKe, 5, 1)
        b = QPushButton("Cotas desde el cauce")
        b.setToolTip("Entrada y salida en el fondo del cauce de las secciones vecinas")
        b.clicked.connect(self.inverts_from_channel)
        gl.addWidget(b, 5, 2, 1, 2)
        self.chkCenter = QCheckBox("Centro en la estación:")
        self.chkCenter.setToolTip("Si no se marca, los barriles se dibujan al centro del cauce")
        gl.addWidget(self.chkCenter, 6, 0)
        self.spCenter = spin(0, -1e7, 1e7, 2)
        self.chkCenter.toggled.connect(self.spCenter.setEnabled)
        gl.addWidget(self.spCenter, 6, 1)
        gl.addWidget(QLabel("Separación:"), 6, 2)
        self.spGap = spin(0.5, 0, 100, 2, 0.1)
        gl.addWidget(self.spGap, 6, 3)
        v.addWidget(gb, 0)

        gb = QGroupBox("Camino (terraplén)")
        gl = QGridLayout(gb)
        gl.addWidget(QLabel("Coef. vertedero:"), 0, 0)
        self.spRWc = spin(1.44, 0.1, 10, 3, 0.05)
        gl.addWidget(self.spRWc, 0, 1)
        b = QPushButton("Camino horizontal...")
        b.clicked.connect(self.flat_road)
        gl.addWidget(b, 0, 2, 1, 2)
        self.tblRoad = StaElevTable(("Estación", "Cota del camino"))
        gl.addWidget(self.tblRoad, 1, 0, 1, 4)
        v.addWidget(gb, 2)
        lb = QLabel("<i>FHWA HDS-5: el nivel aguas arriba es el mayor entre control de "
                    "entrada y de salida. Salida: HW = h<sub>o</sub> + (1 + Ke + "
                    "2g·n²·L/R<sup>4/3</sup>)·V²/2g, h<sub>o</sub> = máx(TW, (d<sub>c</sub>+D)/2). "
                    "Si el agua supera el camino, vierte con Q = C·L·H<sup>1.5</sup>.</i>")
        lb.setWordWrap(True)
        v.addWidget(lb)
        self._cshape_changed()
        return w

    # ------------------------------------------------------------ lista
    @property
    def project(self):
        return self.main.project

    def reach(self):
        return self.project.reach_by_key(self.cbReach.currentData())

    def _items(self):
        r = self.reach()
        return [s for s in (r.structures if r else []) if s.kind in ("bridge", "culvert")]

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
            self.lst.addItem("%s  %s" % ("Puente" if st.kind == "bridge" else "Alcantarilla",
                                         st.label()))
            if select is not None and abs(st.rs - select) < 1e-6:
                row = i
        self.lst.blockSignals(False)
        if self._items():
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

    def _neighbors(self, st):
        r = self.reach()
        if not r or st is None:
            return None, None
        r.sort()
        for i in range(len(r.xs) - 1):
            if r.xs[i].rs > st.rs > r.xs[i + 1].rs:
                return r.xs[i], r.xs[i + 1]
        return None, None

    # ------------------------------------------------------------ cargar
    def load(self, st):
        self._loading = True
        self.cur = st
        en = st is not None
        for w in (self.edName, self.stack, self.btnApply):
            w.setEnabled(en)
        if not en:
            self.lblSt.setText("<b>Sin puente ni alcantarilla seleccionados</b>")
            if self.plot.ok:
                self.plot.new_axes()
                self.plot.draw()
            self._loading = False
            return
        U, D = self._neighbors(st)
        self.lblSt.setText("<b>%s &nbsp; %s RS %s</b> &nbsp;<small>entre RS %s y RS %s</small>"
                           % (self.reach().label,
                              "Puente" if st.kind == "bridge" else "Alcantarilla", st.label(),
                              U.rs_label() if U else "?", D.rs_label() if D else "?"))
        self.edName.setText(st.name)
        if st.kind == "bridge":
            self.stack.setCurrentIndex(0)
            self.spBWidth.setValue(st.width)
            self.spBWc.setValue(st.weir_c)
            self.tblDeck.set_rows(st.deck)
            self.tblPiers.set_rows(st.piers)
            self.cbPier.setCurrentIndex(max(self.cbPier.findData(st.pier_shape), 0))
            self.cbLow.setCurrentIndex(max(self.cbLow.findData(st.low_method), 0))
            self.spCc.setValue(st.cc)
            self.spCe.setValue(st.ce)
            self.spCd.setValue(st.cd)
            self.spCo.setValue(st.c_orifice)
        else:
            self.stack.setCurrentIndex(1)
            self.cbCShape.setCurrentIndex(max(self.cbCShape.findData(st.shape), 0))
            self._cshape_changed()
            self.cbInlet.setCurrentIndex(max(self.cbInlet.findData(st.inlet), 0))
            self.spBarrels.setValue(st.barrels)
            self.spRise.setValue(st.rise)
            self.spSpan.setValue(st.span)
            self.spLen.setValue(st.length)
            self.spN.setValue(st.n)
            self.spKe.setValue(st.ke)
            self.spInvU.setValue(st.inv_up)
            self.spInvD.setValue(st.inv_dn)
            self.chkCenter.setChecked(st.center is not None)
            self.spCenter.setEnabled(st.center is not None)
            self.spCenter.setValue(st.center if st.center is not None else self._mid(U))
            self.spGap.setValue(st.gap)
            self.spRWc.setValue(st.weir_c)
            self.tblRoad.set_rows(st.road)
        self._loading = False
        self.draw(st)

    @staticmethod
    def _mid(U):
        """Estación del punto más bajo del cauce principal (ahí van los barriles)."""
        if U is None:
            return 0.0
        x, z = np.asarray(U._x, float), np.asarray(U._z, float)
        inch = (x >= U.bank_l) & (x <= U.bank_r)
        if not inch.any():
            return 0.5 * (U.bank_l + U.bank_r)
        zm = z[inch].min()
        xs = x[inch][z[inch] <= zm + 1e-6]
        return float(0.5 * (xs.min() + xs.max()))

    def _cshape_changed(self, *_):
        shape = self.cbCShape.currentData()
        keep = self.cbInlet.currentData()
        self.cbInlet.blockSignals(True)
        self.cbInlet.clear()
        for k, v in CULVERT_INLETS.items():
            if v[0] == shape:
                self.cbInlet.addItem(v[1], k)
        self.cbInlet.setCurrentIndex(max(self.cbInlet.findData(keep), 0))
        self.cbInlet.blockSignals(False)
        box = shape == "box"
        self.spSpan.setEnabled(box)
        self.lblRise.setText("Alto:" if box else "Diámetro:")
        self._inlet_changed()

    def _inlet_changed(self, *_):
        if self._loading or self.cbInlet.currentData() is None:
            return
        self.spKe.setValue(CULVERT_INLETS[self.cbInlet.currentData()][7])

    # ------------------------------------------------------------ ayudas
    def flat_deck(self):
        if self.cur is None:
            return
        U, _ = self._neighbors(self.cur)
        lo0 = (max(U.lob_elev, U.rob_elev) if U else 0.0)
        lo, ok = QInputDialog.getDouble(self, "Tablero horizontal", "Cota inferior del tablero:",
                                        round(lo0, 3), -1e5, 1e5, 3)
        if not ok:
            return
        hi, ok = QInputDialog.getDouble(self, "Tablero horizontal", "Cota superior (calzada):",
                                        round(lo + 1.2, 3), lo, 1e5, 3)
        if not ok:
            return
        x0, x1 = (U.sta[0], U.sta[-1]) if U else (0.0, 50.0)
        self.tblDeck.set_rows([[x0, hi, lo], [x1, hi, lo]])
        self.preview()

    def spread_piers(self):
        if self.cur is None:
            return
        U, _ = self._neighbors(self.cur)
        n, ok = QInputDialog.getInt(self, "Distribuir pilas", "Número de pilas:", 2, 1, 100)
        if not ok:
            return
        w, ok = QInputDialog.getDouble(self, "Distribuir pilas", "Ancho de cada pila:", 1.0,
                                       0.01, 100, 2)
        if not ok:
            return
        a, b = (U.bank_l, U.bank_r) if U else (0.0, 50.0)
        self.tblPiers.set_rows([[a + (b - a) * (k + 1) / (n + 1), w] for k in range(n)])
        self.preview()

    def flat_road(self):
        if self.cur is None:
            return
        U, _ = self._neighbors(self.cur)
        z0 = self.spInvU.value() + self.spRise.value() + 1.0
        z, ok = QInputDialog.getDouble(self, "Camino horizontal", "Cota del camino:",
                                       round(z0, 3), -1e5, 1e5, 3)
        if not ok:
            return
        x0, x1 = (U.sta[0], U.sta[-1]) if U else (0.0, 50.0)
        self.tblRoad.set_rows([[x0, z], [x1, z]])
        self.preview()

    def inverts_from_channel(self):
        U, D = self._neighbors(self.cur)
        if U is None:
            return
        self.spInvU.setValue(U.ch_min)
        self.spInvD.setValue(D.ch_min)
        self.preview()

    # ------------------------------------------------------- leer / guardar
    def _read(self):
        name = self.edName.text()
        units = self.project.units
        if self.cur.kind == "bridge":
            deck = self.tblDeck.get_rows()
            if len(deck) < 2:
                raise ValueError("El tablero necesita al menos 2 puntos.")
            if any(lo > hi for _, hi, lo in deck):
                raise ValueError("La cota inferior del tablero no puede superar a la superior.")
            piers = self.tblPiers.get_rows()
            if any(w <= 0 for _, w in piers):
                raise ValueError("El ancho de cada pila debe ser mayor que 0.")
            return Bridge(self.cur.rs, name, deck, piers, self.spBWidth.value(),
                          self.cbPier.currentData(), self.cbLow.currentData(),
                          self.spCc.value(), self.spCe.value(), self.spCd.value(),
                          self.spCo.value(), self.spBWc.value(), units)
        road = self.tblRoad.get_rows()
        if len(road) == 1:
            raise ValueError("El perfil del camino necesita al menos 2 puntos (o ninguno).")
        return Culvert(self.cur.rs, name, self.cbCShape.currentData(), self.spRise.value(),
                       self.spSpan.value(), self.spBarrels.value(), self.spLen.value(),
                       self.spN.value(), self.spKe.value(), self.cbInlet.currentData(),
                       self.spInvU.value(), self.spInvD.value(),
                       self.spCenter.value() if self.chkCenter.isChecked() else None,
                       self.spGap.value(), road, self.spRWc.value(), units)

    def commit(self, explicit=False):
        if self._loading or self.cur is None:
            return True
        try:
            new = self._read()
        except ValueError as e:
            warn(self, str(e))
            return False
        if new.to_dict() != self.cur.to_dict():
            self.cur.__dict__.update(new.__dict__)
            self.project.modified = True
            self.geometryChanged.emit()
        if explicit:
            it = self.lst.currentItem()
            if it is not None:
                it.setText("%s  %s" % ("Puente" if self.cur.kind == "bridge" else
                                       "Alcantarilla", self.cur.label()))
            self.draw(self.cur)
        return True

    def preview(self):
        if self.cur is None:
            return
        try:
            self.draw(self._read())
        except ValueError as e:
            warn(self, str(e))

    # ------------------------------------------------------------ gráfico
    def draw(self, st):
        if not self.plot.ok:
            return
        from matplotlib.patches import Rectangle, Circle
        ax = self.plot.new_axes()
        U, D = self._neighbors(self.cur)
        u = self.main.ulen()
        if U is not None:
            zb = U.zmin - 0.08 * (U.zmax - U.zmin + 1)
            gradient_fill(ax, U._x, zb, U._z, C_GROUND_FILL, C_GROUND_DARK, zorder=1)
            ax.plot(U._x, U._z, "-", color=C_GROUND, lw=1.5,
                    label="Terreno RS %s (aguas arriba)" % U.rs_label(), zorder=4)
        if st.kind == "bridge" and len(st.deck) >= 2:
            s = [d[0] for d in st.deck]
            hi = [d[1] for d in st.deck]
            lo = [d[2] for d in st.deck]
            xg = np.linspace(min(s), max(s), 400)
            hg, lg = np.interp(xg, s, hi), np.interp(xg, s, lo)
            if U is not None:                  # el tablero se apoya en el terreno
                lg = np.maximum(lg, np.interp(xg, U._x, U._z))
            ax.fill_between(xg, lg, hg, where=hg > lg, color=C_STRUCT, alpha=0.9, lw=0,
                            zorder=6, label="Tablero (inferior %.2f)" % min(lo))
            ax.plot(s, hi, "-", color="#263238", lw=1.2, zorder=7)
            ax.plot(s, lo, "-", color="#263238", lw=1.0, zorder=7)
            for c, w in st.piers:
                zg = float(np.interp(c, U._x, U._z)) if U is not None else min(lo) - 2
                top = float(np.interp(c, s, lo))
                ax.add_patch(Rectangle((c - w / 2, zg - 0.3), w, top - zg + 0.3,
                                       facecolor="#78909c", edgecolor="#263238", lw=0.8,
                                       zorder=5))
        elif st.kind == "culvert":
            if len(st.road) >= 2:
                rs_ = [p[0] for p in st.road]
                rz = [p[1] for p in st.road]
                xg = np.linspace(min(rs_), max(rs_), 200)
                zr = np.interp(xg, rs_, rz)
                zg = np.interp(xg, U._x, U._z) if U is not None else zr - 2
                ax.fill_between(xg, zg, zr, where=zr > zg, color="#bcaaa4", lw=0, zorder=5,
                                label="Terraplén (camino %.2f)" % min(rz))
                ax.plot(rs_, rz, "-", color="#4e342e", lw=1.4, zorder=6)
            D_, B_ = st.rise, st.span
            n = st.barrels
            total = n * B_ + (n - 1) * st.gap
            xc = st.center if st.center is not None else self._mid(U)
            x = xc - total / 2
            for k in range(n):
                if st.shape == "box":
                    p = Rectangle((x, st.inv_up), B_, D_, facecolor="white",
                                  edgecolor="#263238", lw=1.0, zorder=7)
                else:
                    p = Circle((x + B_ / 2, st.inv_up + D_ / 2), D_ / 2, facecolor="white",
                               edgecolor="#263238", lw=1.0, zorder=7)
                ax.add_patch(p)
                x += B_ + st.gap
            ax.plot([], [], "s", mfc="white", mec="#263238",
                    label="%d barril(es) %s" % (n, "%.2f×%.2f" % (B_, D_) if st.shape == "box"
                                                else "Ø %.2f" % D_))
        res = self.project.results
        if res:
            r = self.reach()
            for s in res.get("structures", []):
                if s.get("reach") == r.label and abs(s["rs"] - st.rs) < 1e-6:
                    ax.axhline(s["hw"], color="#1565c0", lw=1.4, zorder=9,
                               label="W.S. aguas arriba %s" % s.get("profile", ""))
                    ax.axhline(s["tw"], color="#1565c0", lw=1.0, ls="--", alpha=0.6, zorder=9,
                               label="W.S. aguas abajo %s" % s.get("profile", ""))
        ax.set_aspect("auto")
        ax.set_xlabel("Estación (%s) – vista mirando aguas abajo" % u)
        ax.set_ylabel("Elevación (%s)" % u)
        style_axes(ax, "%s RS %s" % ("Puente" if st.kind == "bridge" else "Alcantarilla",
                                     st.label()))
        style_legend(ax, "upper right")
        self.plot.draw()

    # ------------------------------------------------- nuevo / borrar / RS
    def _ask_rs(self, default, exclude=None):
        r = self.reach()
        v, ok = QInputDialog.getDouble(self, "Puentes y alcantarillas",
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

    def new(self, kind):
        r = self.reach()
        if not r or len(r.xs) < 2:
            warn(self, "El tramo necesita al menos 2 secciones.")
            return
        if not self.commit(False):
            return
        r.sort()
        i = len(r.xs) // 2 - 1
        rs = self._ask_rs(0.5 * (r.xs[i].rs + r.xs[i + 1].rs))
        if rs is None:
            return
        k = next(k for k in range(len(r.xs) - 1) if r.xs[k].rs > rs > r.xs[k + 1].rs)
        U, D = r.xs[k], r.xs[k + 1]
        units = self.project.units
        nb = sum(1 for s in r.structures if s.kind == kind) + 1
        if kind == "bridge":
            lo = round(max(U.lob_elev, U.rob_elev), 3)
            st = Bridge(rs, "Puente %d" % nb, deck=[[U.sta[0], lo + 1.2, lo],
                                                    [U.sta[-1], lo + 1.2, lo]], units=units)
        else:
            dia = round(min(max(0.6 * (min(U.lob_elev, U.rob_elev) - U.ch_min), 0.6), 2.0), 2)
            road = round(U.ch_min + dia + 1.0, 3)
            st = Culvert(rs, "Alcantarilla %d" % nb, rise=dia, length=20.0,
                         inv_up=U.ch_min, inv_dn=D.ch_min,
                         road=[[U.sta[0], road], [U.sta[-1], road]], units=units)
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
        self.cur._U = self.cur._D = None
        self.project.modified = True
        self.cur = None
        self.fill_list(select=rs)
        self.geometryChanged.emit()

    def closeEvent(self, ev):
        if not self.commit(False):
            ev.ignore()
            return
        super().closeEvent(ev)
