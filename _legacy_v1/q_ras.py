import os
import json
import tempfile
import webbrowser
import math
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.PyQt.QtGui import QIcon, QColor
from qgis.core import (
    QgsProject,
    QgsVectorLayer,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsWkbTypes,
    QgsField,
    QgsRasterLayer,
    QgsColorRampShader,
    QgsRasterShader,
    QgsSingleBandPseudoColorRenderer,
    QgsRasterBandStats,
    QgsStyle,
)
from qgis.PyQt.QtCore import QVariant
import processing
from .q_ras_dialog import QRasDialog
from qgis.analysis import QgsRasterCalculator, QgsRasterCalculatorEntry
from .hydraulic_model import extract_profile, solve_manning


def generate_plotly_html(data, thalweg_data):
    data_json = json.dumps(data)
    thalweg_json = json.dumps(thalweg_data)
    html = f"""<!DOCTYPE html>
<html>
<head>
    <title>Q_RAS 3D & Perfiles</title>
    <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 20px; }}
        .tab {{ overflow: hidden; border: 1px solid #ccc; background-color: #f1f1f1; }}
        .tab button {{ background-color: inherit; float: left; border: none; outline: none; cursor: pointer; padding: 14px 16px; transition: 0.3s; font-size: 17px; }}
        .tab button:hover {{ background-color: #ddd; }}
        .tab button.active {{ background-color: #ccc; }}
        .tabcontent {{ display: none; padding: 6px 12px; border: 1px solid #ccc; border-top: none; height: 650px; }}
        #selector {{ margin-bottom: 10px; }}
        .metrics-panel {{
            display: flex; gap: 16px; flex-wrap: wrap;
            background: #e8f4fd; border: 1px solid #b3d9f5;
            border-radius: 6px; padding: 10px 16px; margin-bottom: 10px;
        }}
        .metric-card {{
            text-align: center; min-width: 110px;
        }}
        .metric-label {{ font-size: 11px; color: #555; text-transform: uppercase; letter-spacing: 0.5px; }}
        .metric-value {{ font-size: 20px; font-weight: bold; color: #1a5276; }}
        .metric-unit  {{ font-size: 11px; color: #888; }}
    </style>
</head>
<body>
    <h2>Resultados Hidráulicos Q_RAS</h2>
    
    <div class="tab">
      <button class="tablinks" onclick="openTab(event, 'Transects')" id="defaultOpen">Perfiles de transectos (2D)</button>
      <button class="tablinks" onclick="openTab(event, 'Longitudinal')">Perfil longitudinal</button>
      <button class="tablinks" onclick="openTab(event, '3DView')">Vista 3D del canal</button>
    </div>

    <div id="Transects" class="tabcontent">
        <div id="selector">
            <label for="transect_select">Seleccionar un transecto : </label>
            <select id="transect_select"></select>
        </div>
        <div class="metrics-panel">
            <div class="metric-card">
                <div class="metric-label">Nivel de agua (WSE)</div>
                <div class="metric-value" id="m_wse">-</div>
                <div class="metric-unit">m</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Profundidad Máxima</div>
                <div class="metric-value" id="m_depth">-</div>
                <div class="metric-unit">m</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Ancho mojado</div>
                <div class="metric-value" id="m_width">-</div>
                <div class="metric-unit">m</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Velocidad media</div>
                <div class="metric-value" id="m_vel">-</div>
                <div class="metric-unit">m/s</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Elevación mínima</div>
                <div class="metric-value" id="m_elev_min">-</div>
                <div class="metric-unit">m</div>
            </div>
        </div>
        <div id="plot_div" style="width: 100%; height: 480px;"></div>
    </div>

    <div id="Longitudinal" class="tabcontent">
        <div id="plot_long_div" style="width: 100%; height: 600px;"></div>
    </div>

    <div id="3DView" class="tabcontent">
        <div style="margin-bottom: 10px;">
            <button onclick="toggle3DViewMode('mesh')">Vista de malla (Relleno)</button>
            <button onclick="toggle3DViewMode('lines')">Vista de líneas (Transectos)</button>
        </div>
        <div id="plot_3d_div" style="width: 100%; height: 550px;"></div>
    </div>

    <script>
        const transectData = {data_json};
        const thalwegData = {thalweg_json};
        
        function openTab(evt, tabName) {{
            var i, tabcontent, tablinks;
            tabcontent = document.getElementsByClassName("tabcontent");
            for (i = 0; i < tabcontent.length; i++) {{
                tabcontent[i].style.display = "none";
            }}
            tablinks = document.getElementsByClassName("tablinks");
            for (i = 0; i < tablinks.length; i++) {{
                tablinks[i].className = tablinks[i].className.replace(" active", "");
            }}
            document.getElementById(tabName).style.display = "block";
            evt.currentTarget.className += " active";
        }}

        // Transect Tab Logic
        const select = document.getElementById('transect_select');
        transectData.forEach((item, index) => {{
            const option = document.createElement('option');
            option.value = index;
            option.text = 'ID Transecto: ' + item.id;
            select.appendChild(option);
        }});

        function updatePlot(index) {{
            const data = transectData[index];
            if (!data) return;

            // Calcular métricas
            const minElev = Math.min(...data.elevs);
            const maxDepth = data.wse - minElev;
            const wetWidth = data.right_dist - data.left_dist;

            // Actualizar panel de métricas
            document.getElementById('m_wse').textContent    = data.wse.toFixed(3);
            document.getElementById('m_depth').textContent  = maxDepth.toFixed(3);
            document.getElementById('m_width').textContent  = wetWidth.toFixed(2);
            document.getElementById('m_vel').textContent    = data.vel !== undefined ? data.vel.toFixed(3) : '-';
            document.getElementById('m_elev_min').textContent = minElev.toFixed(3);

            const trace_ground = {{
                x: data.dists,
                y: data.elevs,
                mode: 'lines',
                name: 'Perfil del terreno',
                line: {{color: 'brown', width: 2}}
            }};

            const trace_water = {{
                x: [data.left_dist, data.right_dist],
                y: [data.wse, data.wse],
                mode: 'lines',
                name: 'Superficie del agua',
                line: {{color: 'blue', width: 2}},
                fill: 'tozeroy',
                fillcolor: 'rgba(0,0,255,0.4)'
            }};

            const layout = {{
                title: 'Perfil transversal - Transecto ' + data.id,
                xaxis: {{title: 'Distancia (m)'}},
                yaxis: {{title: 'Elevación (m)'}}
            }};

            Plotly.newPlot('plot_div', [trace_ground, trace_water], layout);
        }}

        select.addEventListener('change', (e) => {{
            updatePlot(e.target.value);
        }});

        if (transectData.length > 0) {{
            updatePlot(0);
        }}

        // Longitudinal Profile Tab
        if (thalwegData.length > 0) {{
            const d_vals = thalwegData.map(d => d.dist);
            const z_vals = thalwegData.map(d => d.elev);
            const wse_vals = thalwegData.map(d => d.wse);

            const t_thalweg = {{
                x: d_vals,
                y: z_vals,
                mode: 'lines+markers',
                name: 'Talweg (Elevación Mín)',
                line: {{color: 'brown', width: 3}}
            }};

            const t_wse = {{
                x: d_vals,
                y: wse_vals,
                mode: 'lines+markers',
                name: 'Elevación de la superficie del agua',
                line: {{color: 'blue', width: 3}},
                fill: 'tonexty',
                fillcolor: 'rgba(0,0,255,0.3)'
            }};

            const layout_long = {{
                title: 'Perfil longitudinal',
                xaxis: {{title: 'Distancia acumulada (m)'}},
                yaxis: {{title: 'Elevación (m)'}}
            }};
            Plotly.newPlot('plot_long_div', [t_thalweg, t_wse], layout_long);
        }}

        // 3D View Tab
        let traces_mesh = [];
        let traces_lines = [];
        let layout_3d = {{}};
        
        if (transectData.length > 0) {{
            // Arrays for Ground mesh
            const ground_x = [];
            const ground_y = [];
            const ground_z = [];
            
            // Arrays for Water mesh
            const water_x = [];
            const water_y = [];
            const water_z = [];

            transectData.forEach(data => {{
                // Build Mesh Points
                ground_x.push(...data.xs);
                ground_y.push(...data.ys);
                ground_z.push(...data.elevs);
                
                // Water points (follow topography exactly)
                // Add exact left bank edge
                water_x.push(data.left_x);
                water_y.push(data.left_y);
                water_z.push(data.wse);
                
                // Add submerged ground points
                for(let i=0; i < data.dists.length; i++) {{
                    if (data.dists[i] > data.left_dist && data.dists[i] < data.right_dist) {{
                        water_x.push(data.xs[i]);
                        water_y.push(data.ys[i]);
                        water_z.push(data.wse);
                    }}
                }}
                
                // Add exact right bank edge
                water_x.push(data.right_x);
                water_y.push(data.right_y);
                water_z.push(data.wse);
                
                // Build Line Traces
                traces_lines.push({{
                    x: data.xs,
                    y: data.ys,
                    z: data.elevs,
                    mode: 'lines',
                    type: 'scatter3d',
                    name: 'Terreno T-' + data.id,
                    line: {{color: 'brown', width: 4}}
                }});
                
                traces_lines.push({{
                    x: [data.left_x, data.right_x],
                    y: [data.left_y, data.right_y],
                    z: [data.wse, data.wse],
                    mode: 'lines',
                    type: 'scatter3d',
                    name: 'WSE T-' + data.id,
                    line: {{color: 'blue', width: 6}}
                }});
            }});

            traces_mesh.push({{
                x: ground_x,
                y: ground_y,
                z: ground_z,
                type: 'mesh3d',
                delaunayaxis: 'z',
                name: 'Superficie del terreno',
                color: 'saddlebrown',
                opacity: 0.8
            }});

            traces_mesh.push({{
                x: water_x,
                y: water_y,
                z: water_z,
                type: 'mesh3d',
                delaunayaxis: 'z',
                name: 'Superficie del agua',
                color: 'blue',
                opacity: 0.5
            }});

            layout_3d = {{
                title: 'Visualización 3D del canal',
                scene: {{
                    xaxis: {{title: 'X'}},
                    yaxis: {{title: 'Y'}},
                    zaxis: {{title: 'Elevación (m)'}},
                    aspectratio: {{x:1, y:1, z:0.2}}
                }}
            }};
            Plotly.newPlot('plot_3d_div', traces_mesh, layout_3d);
        }}
        
        function toggle3DViewMode(mode) {{
            if(mode === 'mesh') {{
                Plotly.react('plot_3d_div', traces_mesh, layout_3d);
            }} else {{
                Plotly.react('plot_3d_div', traces_lines, layout_3d);
            }}
        }}

        // Set default tab
        document.getElementById("defaultOpen").click();
    </script>
</body>
</html>
"""
    return html


def create_styled_raster(layer, min_val, max_val, ramp_type="velocity"):
    if not layer or not layer.isValid():
        return
    if min_val >= max_val:
        max_val = min_val + 0.1

    fnc = QgsColorRampShader()
    fnc.setColorRampType(QgsColorRampShader.Interpolated)
    items = []
    if ramp_type == "velocity":
        # Blue (low) to Red (high)
        items.append(
            QgsColorRampShader.ColorRampItem(
                min_val, QColor(0, 0, 255), str(round(min_val, 2))
            )
        )
        items.append(
            QgsColorRampShader.ColorRampItem(
                (min_val + max_val) / 2,
                QColor(255, 255, 0),
                str(round((min_val + max_val) / 2, 2)),
            )
        )
        items.append(
            QgsColorRampShader.ColorRampItem(
                max_val, QColor(255, 0, 0), str(round(max_val, 2))
            )
        )
    else:
        # Depth: Light blue (shallow) to Dark blue (deep)
        items.append(
            QgsColorRampShader.ColorRampItem(
                min_val, QColor(173, 216, 230), str(round(min_val, 2))
            )
        )
        items.append(
            QgsColorRampShader.ColorRampItem(
                max_val, QColor(0, 0, 139), str(round(max_val, 2))
            )
        )

    fnc.setColorRampItemList(items)
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(fnc)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader)
    layer.setRenderer(renderer)
    layer.triggerRepaint()


class QRasPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.actions = []
        self.menu = "&Q_RAS"
        self.dialog = None
        self.river_layer = None
        self.transects_layer = None

    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, "icon.svg")
        self.action = QAction(QIcon(icon_path), "Modelo Q_RAS", self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(self.menu, self.action)

    def unload(self):
        self.iface.removePluginMenu(self.menu, self.action)
        self.iface.removeToolBarIcon(self.action)

    def create_layer(self, name, geom_type):
        layer = QgsVectorLayer(
            f"{geom_type}?crs={self.iface.mapCanvas().mapSettings().destinationCrs().authid()}",
            name,
            "memory",
        )
        QgsProject.instance().addMapLayer(layer)
        return layer

    def create_river(self):
        if not self.river_layer or not self.river_layer.isValid():
            self.river_layer = self.create_layer("River_Centerline", "LineString")
        self.iface.setActiveLayer(self.river_layer)
        self.iface.actionAddFeature().trigger()

    def create_transects(self):
        if not self.transects_layer or not self.transects_layer.isValid():
            self.transects_layer = self.create_layer("Transects", "LineString")
        self.iface.setActiveLayer(self.transects_layer)
        self.iface.actionAddFeature().trigger()

    def run_model(self):
        if not self.transects_layer or not self.transects_layer.isValid():
            QMessageBox.warning(
                self.iface.mainWindow(),
                "Error",
                "La capa de transectos falta o está vacía.",
            )
            return

        dem_layer = self.dialog.mMapLayerComboBox.currentLayer()
        if not dem_layer:
            QMessageBox.warning(
                self.iface.mainWindow(),
                "Error",
                "Por favor seleccione una capa MDE.",
            )
            return

        Q = self.dialog.spinBoxQ.value()
        n = self.dialog.spinBoxN.value()
        S = self.dialog.spinBoxS.value()

        # Crear capa de inundacion (Shapefile original)
        flood_layer = self.create_layer("Flood_Extent", "Polygon")
        prov = flood_layer.dataProvider()
        prov.addAttributes(
            [QgsField("Transect_ID", QVariant.Int), QgsField("WSE", QVariant.Double)]
        )
        flood_layer.updateFields()

        # Puntos para interpolacion raster
        interp_layer = QgsVectorLayer(
            f"Point?crs={dem_layer.crs().authid()}", "WSE_Vel_Points", "memory"
        )
        interp_prov = interp_layer.dataProvider()
        interp_prov.addAttributes(
            [QgsField("WSE", QVariant.Double), QgsField("Vel", QVariant.Double)]
        )
        interp_layer.updateFields()

        features = list(self.transects_layer.getFeatures())
        if len(features) < 2:
            QMessageBox.warning(
                self.iface.mainWindow(),
                "Error",
                "Se necesitan al menos dos transectos para crear un polígono.",
            )
            return

        transect_results = []
        plotly_data = []
        thalweg_data = []
        interp_features = []

        cumulative_dist = 0.0
        prev_center = None
        min_vel = float("inf")
        max_vel = float("-inf")

        # Calculo por cada transecto
        for feat in features:
            geom = feat.geometry()
            profile = extract_profile(geom, dem_layer, step=1.0)
            if not profile:
                continue

            # Centroide del transecto para distancias longitudinales
            center_pt = geom.interpolate(geom.length() / 2.0).asPoint()
            if prev_center:
                dist_delta = math.hypot(
                    center_pt.x() - prev_center.x(), center_pt.y() - prev_center.y()
                )
                cumulative_dist += dist_delta
            prev_center = center_pt

            # Resolver Manning
            wse, l_pt, r_pt, vel = solve_manning(profile, Q, n, S)
            if wse is not None and l_pt and r_pt:
                # Datos Longitudinales
                min_elev = min([p[1] for p in profile])
                thalweg_data.append(
                    {"dist": cumulative_dist, "elev": min_elev, "wse": wse}
                )

                if vel < min_vel:
                    min_vel = vel
                if vel > max_vel:
                    max_vel = vel

                transect_results.append(
                    {
                        "id": feat.id(),
                        "wse": wse,
                        "left": QgsPointXY(l_pt[2], l_pt[3]),
                        "right": QgsPointXY(r_pt[2], r_pt[3]),
                    }
                )

                # Datos para la visualización en Plotly
                plotly_data.append(
                    {
                        "id": feat.id(),
                        "dists": [p[0] for p in profile],
                        "elevs": [p[1] for p in profile],
                        "xs": [p[2] for p in profile],
                        "ys": [p[3] for p in profile],
                        "wse": wse,
                        "vel": vel,
                        "min_elev": min([p[1] for p in profile]),
                        "left_dist": l_pt[0],
                        "right_dist": r_pt[0],
                        "left_x": l_pt[2],
                        "left_y": l_pt[3],
                        "right_x": r_pt[2],
                        "right_y": r_pt[3],
                    }
                )

                # Generar puntos de interpolacion a lo largo de la parte inundada del transecto
                # Velocidad local V_i ~ V_avg * (d_i / d_mean)^(2/3)
                local_points = []
                for p in profile:
                    if p[0] >= l_pt[0] and p[0] <= r_pt[0]:
                        d_i = wse - p[1]
                        if d_i < 0:
                            d_i = 0
                        local_points.append({"pt": p, "d_i": d_i})

                if local_points:
                    mean_d23 = sum(
                        [math.pow(lp["d_i"], 2.0 / 3.0) for lp in local_points]
                    ) / len(local_points)
                    if mean_d23 == 0:
                        mean_d23 = 1.0  # Evitar div/0

                    for lp in local_points:
                        p = lp["pt"]
                        d_i = lp["d_i"]
                        local_vel = vel * (math.pow(d_i, 2.0 / 3.0) / mean_d23)

                        f_pt = QgsFeature()
                        f_pt.setGeometry(
                            QgsGeometry.fromPointXY(QgsPointXY(p[2], p[3]))
                        )
                        f_pt.setAttributes([wse, local_vel])
                        interp_features.append(f_pt)

        interp_prov.addFeatures(interp_features)

        # Unir transectos para formar poligonos
        new_features = []
        for i in range(len(transect_results) - 1):
            t1 = transect_results[i]
            t2 = transect_results[i + 1]

            poly_geom = QgsGeometry.fromPolygonXY(
                [[t1["left"], t2["left"], t2["right"], t1["right"]]]
            )

            f = QgsFeature()
            f.setGeometry(poly_geom)
            f.setAttributes([t1["id"], t1["wse"]])
            new_features.append(f)

        prov.addFeatures(new_features)
        flood_layer.updateExtents()

        # Generar Rasters con Procesamiento
        if len(interp_features) > 2:
            # IMPRESCINDIBLE: Agregar la capa temporal al proyecto para que qgis:tininterpolation la encuentre por ID
            QgsProject.instance().addMapLayer(interp_layer, False)

            # Usar la extensión de los transectos en lugar del flood_layer
            self.transects_layer.updateExtents()
            extent = self.transects_layer.extent()

            pixel_size = dem_layer.rasterUnitsPerPixelX()
            if pixel_size == 0 or math.isnan(pixel_size):
                pixel_size = 1.0

            # Añadir un buffer del tamaño del píxel para asegurar que los rasters cubran los transectos por completo
            extent.setXMinimum(extent.xMinimum() - pixel_size)
            extent.setXMaximum(extent.xMaximum() + pixel_size)
            extent.setYMinimum(extent.yMinimum() - pixel_size)
            extent.setYMaximum(extent.yMaximum() + pixel_size)

            ext_str = f"{extent.xMinimum()},{extent.xMaximum()},{extent.yMinimum()},{extent.yMaximum()}"

            wse_tin_path = os.path.join(tempfile.gettempdir(), "wse_tin.tif")
            vel_tin_path = os.path.join(tempfile.gettempdir(), "vel_tin.tif")
            depth_path = os.path.join(tempfile.gettempdir(), "depth.tif")
            vel_mask_path = os.path.join(tempfile.gettempdir(), "velocity.tif")
            wse_mask_path = os.path.join(tempfile.gettempdir(), "wse_masked.tif")

            try:
                # Interpolar WSE (Index 0)
                processing.run(
                    "qgis:tininterpolation",
                    {
                        "INTERPOLATION_DATA": f"{interp_layer.id()}::~::0::~::0::~::0",
                        "METHOD": 0,
                        "EXTENT": ext_str,
                        "PIXEL_SIZE": pixel_size,
                        "OUTPUT": wse_tin_path,
                    },
                )

                # Interpolar Vel (Index 1)
                processing.run(
                    "qgis:tininterpolation",
                    {
                        "INTERPOLATION_DATA": f"{interp_layer.id()}::~::0::~::1::~::0",
                        "METHOD": 0,
                        "EXTENT": ext_str,
                        "PIXEL_SIZE": pixel_size,
                        "OUTPUT": vel_tin_path,
                    },
                )

                # Calcular Profundidad = (WSE - DEM) donde (WSE > DEM)
                wse_layer = QgsRasterLayer(wse_tin_path, "WSE")
                entry_wse = QgsRasterCalculatorEntry()
                entry_wse.ref = "wse@1"
                entry_wse.raster = wse_layer
                entry_wse.bandNumber = 1

                entry_dem = QgsRasterCalculatorEntry()
                entry_dem.ref = "dem@1"
                entry_dem.raster = dem_layer
                entry_dem.bandNumber = 1

                calc_depth = QgsRasterCalculator(
                    "(wse@1 - dem@1) * (wse@1 > dem@1)",
                    depth_path,
                    "GTiff",
                    wse_layer.extent(),
                    wse_layer.width(),
                    wse_layer.height(),
                    [entry_wse, entry_dem],
                )
                calc_depth.processCalculation()

                # Mascarar Velocidad donde Profundidad > 0
                vel_layer_in = QgsRasterLayer(vel_tin_path, "VEL")
                depth_layer_in = QgsRasterLayer(depth_path, "DEPTH")

                entry_vel = QgsRasterCalculatorEntry()
                entry_vel.ref = "vel@1"
                entry_vel.raster = vel_layer_in
                entry_vel.bandNumber = 1

                entry_depth = QgsRasterCalculatorEntry()
                entry_depth.ref = "depth@1"
                entry_depth.raster = depth_layer_in
                entry_depth.bandNumber = 1

                calc_vel = QgsRasterCalculator(
                    "vel@1 * (depth@1 > 0)",
                    vel_mask_path,
                    "GTiff",
                    vel_layer_in.extent(),
                    vel_layer_in.width(),
                    vel_layer_in.height(),
                    [entry_vel, entry_depth],
                )
                calc_vel.processCalculation()

                # Mascarar WSE donde Profundidad > 0
                calc_wse_mask = QgsRasterCalculator(
                    "wse@1 * (depth@1 > 0)",
                    wse_mask_path,
                    "GTiff",
                    wse_layer.extent(),
                    wse_layer.width(),
                    wse_layer.height(),
                    [entry_wse, entry_depth],
                )
                calc_wse_mask.processCalculation()

                # Cargar capas al proyecto y aplicar simbología
                depth_layer = QgsRasterLayer(depth_path, "Profundidad (m)")
                vel_layer = QgsRasterLayer(vel_mask_path, "Velocidad (m/s)")
                wse_final_layer = QgsRasterLayer(wse_mask_path, "Nivel de agua (WSE)")

                if depth_layer.isValid():
                    QgsProject.instance().addMapLayer(depth_layer)
                    # Get max depth for styling
                    d_prov = depth_layer.dataProvider()
                    d_stats = d_prov.bandStatistics(1, QgsRasterBandStats.All)
                    create_styled_raster(
                        depth_layer, 0.01, d_stats.maximumValue, "depth"
                    )

                if vel_layer.isValid():
                    QgsProject.instance().addMapLayer(vel_layer)
                    create_styled_raster(vel_layer, min_vel, max_vel, "velocity")

                if wse_final_layer.isValid():
                    QgsProject.instance().addMapLayer(wse_final_layer)
                    w_prov = wse_final_layer.dataProvider()
                    w_stats = w_prov.bandStatistics(1, QgsRasterBandStats.All)
                    create_styled_raster(
                        wse_final_layer, 0.01, w_stats.maximumValue, "depth"
                    )

            except Exception as e:
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    "Error Raster",
                    f"Error al crear los rasters de velocidad/profundidad : {str(e)}",
                )

        if plotly_data:
            html_content = generate_plotly_html(plotly_data, thalweg_data)
            temp_html = os.path.join(tempfile.gettempdir(), "qras_report.html")
            with open(temp_html, "w", encoding="utf-8") as f:
                f.write(html_content)
            webbrowser.open("file://" + temp_html.replace("\\", "/"))

        QMessageBox.information(
            self.iface.mainWindow(),
            "Éxito",
            "El modelo hidráulico ha finalizado con éxito.",
        )

    def run(self):
        if not self.dialog:
            self.dialog = QRasDialog(self.iface.mainWindow())
            self.dialog.btnCreateRiver.clicked.connect(self.create_river)
            self.dialog.btnCreateTransects.clicked.connect(self.create_transects)
            self.dialog.btnModel.clicked.connect(self.run_model)

        self.dialog.show()
