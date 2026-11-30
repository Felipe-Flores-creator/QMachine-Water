# Q-RAS – Modelación hidráulica 1D estilo HEC-RAS para QGIS

Plugin para QGIS 4 (compatible también con QGIS ≥ 3.34) que reproduce el flujo de trabajo de
HEC-RAS para **flujo permanente 1D**, con redes de ríos, estructuras en línea y herramientas
de diseño hidráulico.

## Flujo de trabajo (igual que en HEC-RAS)

| HEC-RAS | Q-RAS |
|---|---|
| Ventana principal (Proyecto/Plan/Geometría/Flujo) | `Q-RAS (ventana principal)` |
| Geometric Data | **Editar > Datos geométricos** |
| Junctions | **Editar > Uniones entre tramos** |
| Inline Structures | **Editar > Estructuras en línea (vertederos / compuertas)** |
| Steady Flow Data + Boundary Conditions | **Editar > Datos de flujo permanente** |
| Steady Flow Analysis | **Ejecutar > Análisis de flujo permanente** (F5) |
| Hydraulic Design Functions | **Ejecutar > Herramientas de diseño hidráulico** |
| Cross Section / Profile / Rating Curve / X-Y-Z Plot | Menú **Ver** |
| Profile Output Table (Standard Table 1, 2…) | **Ver > Tablas de resultados** |
| RAS Mapper / HEC-GeoRAS | **GIS > RAS Mapper** |

### Pasos rápidos
1. **Probar sin datos:** *Archivo > Cargar proyecto de ejemplo* (un tramo) o
   *Cargar ejemplo de red (unión + vertedero)* → F5 → *Ver*.
2. **Con un MDE propio (RAS Mapper):**
   1. *Capas de geometría*: crear capas y dibujar los ejes (aguas arriba → aguas abajo, campos
      River/Reach), bancas y líneas de flujo opcionales; o *Generar cortes XS* automáticamente.
   2. *Importar a Q-RAS*: elegir MDE, eje y cortes → se extraen estación-elevación, River
      Station, bancas, longitudes LOB/Canal/ROB y n. Si hay varios ejes que se tocan en sus
      extremos, se crean las **uniones** automáticamente.
   3. Revisar en *Datos geométricos*, agregar vertederos, definir caudales y condiciones de
      borde, calcular.
   4. *Mapas de resultados*: rasters de WSE, profundidad y velocidad + polígono de inundación.
3. Guardar como `*.qras` (JSON con geometría, uniones, estructuras, flujo, plan y resultados).

## Motor hidráulico (`engine/`, sin dependencias de QGIS)
- Ecuación de energía por **paso estándar**; Sf por conveyance promedio; longitud ponderada por caudal.
- Subdivisión LOB / Canal / ROB y por cambios de n; n compuesto en el canal; coeficiente α.
- Pérdidas por contracción/expansión; profundidad **crítica** (mínimo de energía específica).
- Régimen **subcrítico, supercrítico y mixto** (fuerza específica, detección de resalto).
- **Redes de tramos**: confluencias y bifurcaciones (método de energía) con
  **optimización del reparto de caudal** en bifurcaciones de dos tramos.
- **Estructuras en línea**: vertedero con perfil de cresta (C·L·H^1.5, sumergencia de
  Villemonte) y compuertas (libre / orificio sumergido / vertedero sobre el umbral).
- **Distribución horizontal de velocidades** por franjas (reparto por conveyance, como HEC-RAS).
- **Diseño hidráulico** (`engine/design.py`): socavación por contracción (Laursen), en pilas
  (CSU/HEC-18) y en estribos (Froehlich, HIRE); canal uniforme (Manning); capacidad de
  transporte de sedimentos (Meyer-Peter & Müller, Engelund-Hansen).
- Bordes: nivel conocido, profundidad normal (pendiente), crítica.
- Áreas inefectivas, diques (levees), n horizontal, muros verticales en extremos, interpolación de secciones.
- Unidades SI o US Customary.

## Pruebas
```
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_engine.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_qgis_integration.py
```

## Limitaciones actuales
No incluye (todavía) puentes ni alcantarillas, estructuras laterales, flujo no permanente ni
modelación 2D. Las redes deben ser dendríticas (sin lazos cerrados).
Q-RAS no está afiliado al USACE/HEC; verifique los resultados antes de usarlos en diseño.
