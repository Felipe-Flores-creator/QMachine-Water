import os
from qgis.PyQt import uic
from qgis.PyQt.QtWidgets import QDialog
from qgis.core import QgsMapLayerProxyModel

FORM_CLASS, _ = uic.loadUiType(os.path.join(
    os.path.dirname(__file__), 'q_ras_dialog_base.ui'))

class QRasDialog(QDialog, FORM_CLASS):
    def __init__(self, parent=None):
        super(QRasDialog, self).__init__(parent)
        self.setupUi(self)
        
        # Set filter programmatically to show only raster layers
        self.mMapLayerComboBox.setFilters(QgsMapLayerProxyModel.RasterLayer)
