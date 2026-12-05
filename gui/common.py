# -*- coding: utf-8 -*-
"""Utilidades comunes de la interfaz (compatibles con QGIS 3 / Qt5 y QGIS 4 / Qt6)."""
import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (QWidget, QVBoxLayout, QLabel, QDoubleSpinBox,
                                 QTableWidgetItem, QApplication, QMessageBox)

try:
    from qgis.PyQt.QtGui import QAction  # Qt6
except ImportError:  # pragma: no cover
    from qgis.PyQt.QtWidgets import QAction  # noqa: F401  Qt5

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import matplotlib
    from matplotlib.figure import Figure
    try:
        from matplotlib.backends.backend_qtagg import (
            FigureCanvasQTAgg as FigureCanvas, NavigationToolbar2QT as NavToolbar)
    except ImportError:  # matplotlib antiguo
        from matplotlib.backends.backend_qt5agg import (
            FigureCanvasQTAgg as FigureCanvas, NavigationToolbar2QT as NavToolbar)
    HAS_MPL = True
except Exception:  # pragma: no cover
    HAS_MPL = False

# Colores de los gráficos (estilo moderno, inspirado en HEC-RAS)
C_GROUND = "#3e2f1c"
C_GROUND_FILL = "#c8a97e"
C_GROUND_DARK = "#8a6a43"
C_BANK = "#e53935"
C_WS = "#1565c0"
C_WATER = "#64b5f6"
C_WATER_DEEP = "#1e63b5"
C_EG = "#2e7d32"
C_CRIT = "#c62828"
C_INEFF = "#78909c"
C_LEVEE = "#6d4c41"
C_STRUCT = "#546e7a"
C_GRID = "#dfe3e8"
C_TEXT = "#263238"
PROFILE_COLORS = ["#1565c0", "#00897b", "#7b1fa2", "#ef6c00", "#c2185b",
                  "#0097a7", "#9e9d24", "#5d4037", "#3949ab", "#43a047"]
VEL_CMAP = "turbo"


def get_cmap(name):
    try:
        import matplotlib
        return matplotlib.colormaps[name]
    except Exception:  # matplotlib < 3.5
        from matplotlib import cm
        return cm.get_cmap(name)


def style_axes(ax, title=None, subtitle=None):
    """Estilo moderno y limpio para un eje 2D."""
    ax.set_facecolor("white")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#9aa5b1")
        ax.spines[side].set_linewidth(0.8)
    ax.tick_params(colors="#52606d", labelsize=8, length=3, width=0.6)
    ax.xaxis.label.set_color(C_TEXT)
    ax.yaxis.label.set_color(C_TEXT)
    ax.xaxis.label.set_size(9)
    ax.yaxis.label.set_size(9)
    ax.grid(True, color=C_GRID, lw=0.7, ls="-")
    ax.set_axisbelow(True)
    if title:
        ax.set_title(title, loc="left", fontsize=10, fontweight="bold", color=C_TEXT)
    if subtitle:
        ax.set_title(subtitle, loc="right", fontsize=8, color="#607080")


def style_legend(ax, loc="best", ncol=1):
    h, l = ax.get_legend_handles_labels()
    if not h:
        return None
    leg = ax.legend(fontsize=7.5, loc=loc, ncol=ncol, frameon=True, fancybox=True,
                    framealpha=0.85, edgecolor="#d0d7de", borderpad=0.6)
    leg.get_frame().set_linewidth(0.6)
    return leg


def gradient_fill(ax, x, y_low, y_high, c_top, c_bottom, alpha=1.0, zorder=1):
    """Relleno con degradado vertical entre dos curvas (agua, terreno)."""
    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path
    x = np.asarray(x, dtype=float)
    lo = np.asarray(y_low, dtype=float) * np.ones_like(x)
    hi = np.asarray(y_high, dtype=float) * np.ones_like(x)
    ok = np.isfinite(lo) & np.isfinite(hi) & (hi > lo)
    if not ok.any():
        return None
    verts = np.concatenate([np.column_stack([x, hi]), np.column_stack([x[::-1], lo[::-1]])])
    path = Path(verts)
    patch = PathPatch(path, facecolor="none", edgecolor="none")
    ax.add_patch(patch)
    ymin, ymax = float(np.nanmin(lo[ok])), float(np.nanmax(hi[ok]))
    cmap = LinearSegmentedColormap.from_list("g", [c_bottom, c_top])
    grad = np.linspace(0, 1, 256).reshape(-1, 1)
    im = ax.imshow(grad, extent=[x.min(), x.max(), ymin, ymax], origin="lower",
                   aspect="auto", cmap=cmap, alpha=alpha, zorder=zorder,
                   interpolation="bicubic")
    im.set_clip_path(patch)
    return im


def icon(name):
    p = os.path.join(PLUGIN_DIR, "icons", name + ".svg")
    if os.path.exists(p):
        return QIcon(p)
    return QIcon(os.path.join(PLUGIN_DIR, "icon.svg"))


def spin(val=0.0, lo=-1e9, hi=1e9, dec=3, step=1.0, width=None):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSingleStep(step)
    s.setValue(val)
    s.setKeyboardTracking(False)
    if width:
        s.setMinimumWidth(width)
    return s


def item(text, editable=True, align_right=False):
    it = QTableWidgetItem("" if text is None else str(text))
    if not editable:
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if align_right:
        it.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
    return it


def fnum(v, dec=2):
    if v is None:
        return ""
    try:
        return ("%." + str(dec) + "f") % float(v)
    except (TypeError, ValueError):
        return str(v)


def parse_float(text):
    t = (text or "").strip().replace(",", ".")
    if not t:
        return None
    return float(t)


def info(parent, text, title="QMachine-Water"):
    QMessageBox.information(parent, title, text)


def warn(parent, text, title="QMachine-Water"):
    QMessageBox.warning(parent, title, text)


def ask(parent, text, title="QMachine-Water"):
    r = QMessageBox.question(parent, title, text,
                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    return r == QMessageBox.StandardButton.Yes


def copy_table_to_clipboard(table):
    rows = []
    hdr = [table.horizontalHeaderItem(c).text() if table.horizontalHeaderItem(c) else ""
           for c in range(table.columnCount())]
    rows.append("\t".join(hdr))
    for r in range(table.rowCount()):
        rows.append("\t".join(table.item(r, c).text() if table.item(r, c) else ""
                              for c in range(table.columnCount())))
    QApplication.clipboard().setText("\n".join(rows))


def n_zones(xs):
    """Zonas de rugosidad de una sección: lista de (estación_inicio, estación_fin, n)."""
    s0, s1 = xs.sta[0], xs.sta[-1]
    if xs.n_horiz:
        pts = sorted((float(a), float(b)) for a, b in xs.n_horiz)
        out = []
        for i, (a, n) in enumerate(pts):
            b = pts[i + 1][0] if i + 1 < len(pts) else s1
            a, b = max(a, s0), min(b, s1)
            if b > a:
                out.append((a, b, n))
        return out
    bl = min(max(xs.bank_l, s0), s1)
    br = min(max(xs.bank_r, bl), s1)
    return [z for z in ((s0, bl, xs.n_l), (bl, br, xs.n_c), (br, s1, xs.n_r)) if z[1] > z[0]]


def draw_n_labels(ax, xs, fontsize=7, color="purple"):
    """Dibuja los valores de n sobre el gráfico, centrados en su zona, con marcas en
    los cambios de n y escalonados en filas para que nunca se superpongan. Las filas
    se recalculan al cambiar el tamaño de la ventana o el zoom.
    Devuelve el espacio (en puntos) que debe dejarse sobre el gráfico para el título."""
    from matplotlib.transforms import blended_transform_factory
    zones = n_zones(xs)
    if not zones:
        return 6
    trans = blended_transform_factory(ax.transData, ax.transAxes)
    for a, _b, _n in zones[1:]:      # marcas verticales en los cambios de n
        ax.plot([a, a], [1.0, 0.965], transform=trans, color=color, lw=0.9, clip_on=False)
    labels = []
    for a, b, n in zones:
        xm = (a + b) / 2.0
        text = "%.3f" % n
        ann = ax.annotate(text, (xm, 1.0), xycoords=trans, xytext=(0, 2),
                          textcoords="offset points", ha="center", va="bottom",
                          fontsize=fontsize, color=color, annotation_clip=False)
        labels.append((ann, xm, len(text)))
    ax._qras_nlabels = (labels, fontsize)
    ax.callbacks.connect("xlim_changed", _layout_n_labels)
    canvas = ax.figure.canvas
    if canvas is not None and not getattr(canvas, "_qras_nl_cb", False):
        canvas._qras_nl_cb = True
        canvas.mpl_connect("resize_event", _relayout_on_resize)
    ax.autoscale_view()
    return _layout_n_labels(ax)


def _relayout_on_resize(ev):
    """Al cambiar el tamaño: reacomoda las etiquetas de n y los márgenes del gráfico."""
    fig = ev.canvas.figure
    axes = [a for a in fig.axes if getattr(a, "_qras_nlabels", None)]
    if not axes:
        return
    import warnings
    for a in axes:
        _layout_n_labels(a)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            fig.tight_layout()
        except Exception:
            pass
    for a in axes:
        _layout_n_labels(a)


def _layout_n_labels(ax):
    """Asigna cada etiqueta de n a la primera fila donde no choca con otra."""
    data = getattr(ax, "_qras_nlabels", None)
    if not data:
        return 6
    labels, fontsize = data
    x0, x1 = ax.get_xlim()
    try:
        wpx = ax.get_window_extent().width
    except Exception:
        wpx = 400.0
    scale = wpx / (x1 - x0) if x1 != x0 else 1.0
    char_px = fontsize * 0.62 * ax.figure.dpi / 72.0
    line_h = fontsize + 2
    rows_right = []                  # borde derecho (px) ocupado en cada fila
    for ann, xm, nchar in sorted(labels, key=lambda t: t[1]):
        w = nchar * char_px + 6
        left = (xm - x0) * scale - w / 2.0
        row = next((i for i, r in enumerate(rows_right) if r <= left), len(rows_right))
        if row == len(rows_right):
            rows_right.append(0)
        rows_right[row] = left + w
        ann.xyann = (0, 2 + row * line_h)
    pad = 6 + max(len(rows_right), 1) * line_h
    try:
        ax._set_title_offset_trans(float(pad))   # mueve el título sobre las etiquetas
    except Exception:
        pass
    return pad


class PlotWidget(QWidget):
    """Lienzo de matplotlib con barra de navegación."""

    def __init__(self, parent=None, projection=None, toolbar=True):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.ok = HAS_MPL
        self.projection = projection
        if not HAS_MPL:
            lay.addWidget(QLabel("matplotlib no está disponible: no se pueden "
                                 "mostrar gráficos."))
            self.figure = self.canvas = self.ax = None
            return
        self.figure = Figure(figsize=(6, 4), dpi=100)
        self.figure.set_facecolor("white")
        try:
            self.figure.set_layout_engine(None)
        except Exception:
            pass
        self.canvas = FigureCanvas(self.figure)
        if toolbar:
            lay.addWidget(NavToolbar(self.canvas, self))
        lay.addWidget(self.canvas)
        self.new_axes()

    def new_axes(self):
        if not self.ok:
            return None
        self.figure.clear()
        if self.projection:
            self.ax = self.figure.add_subplot(111, projection=self.projection)
        else:
            self.ax = self.figure.add_subplot(111)
        return self.ax

    def draw(self):
        if self.ok:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                try:
                    self.figure.tight_layout()
                except Exception:
                    pass
            self.canvas.draw_idle()
