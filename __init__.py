# -*- coding: utf-8 -*-
def classFactory(iface):  # noqa: N802
    from .qmachine_water import QMachineWaterPlugin
    return QMachineWaterPlugin(iface)
