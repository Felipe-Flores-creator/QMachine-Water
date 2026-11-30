# -*- coding: utf-8 -*-
def classFactory(iface):  # noqa: N802
    from .q_ras import QRasPlugin
    return QRasPlugin(iface)
