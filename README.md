# QMachine-Water – Modelación hidráulica 1D estilo HEC-RAS para QGIS

Plugin para QGIS 4 (compatible también con QGIS ≥ 3.34) que reproduce el flujo de trabajo de
HEC-RAS para **flujo permanente y no permanente 1D**, con redes de ríos, estructuras en línea,
rotura de presas y herramientas de diseño hidráulico. Pensado para funcionar bien en un PC
normal.

> **Antes llamado Q-RAS.** Los proyectos `*.qras` existentes se abren sin cambios.

## Instalación
- **Desde QGIS:** *Complementos > Administrar e instalar complementos*, buscar **QMachine-Water**.
- **Desde un ZIP:** *Complementos > Administrar e instalar complementos > Instalar a partir de ZIP*
  con el archivo `QMachine_Water-<versión>.zip`.
- Para armar el ZIP desde este repositorio: `python scripts/build_zip.py` (queda en `dist/`).

Manual paso a paso (en español): `Manual_Q_RAS_paso_a_paso.pdf`.

## Flujo de trabajo (igual que en HEC-RAS)

| HEC-RAS | QMachine-Water |
|---|---|
| Ventana principal (Proyecto/Plan/Geometría/Flujo) | `QMachine-Water (ventana principal)` |
| Geometric Data | **Editar > Datos geométricos** |
| Junctions | **Editar > Uniones entre tramos** |
| Inline Structures | **Editar > Estructuras en línea (vertederos / compuertas)** |
| Bridges / Culverts | **Editar > Puentes y alcantarillas** |
| Steady Flow Data + Boundary Conditions | **Editar > Datos de flujo permanente** |
| Steady Flow Analysis | **Ejecutar > Análisis de flujo permanente** (F5) |
| Basin model (HEC-HMS, simplificado) | **Editar > Hidrología (lluvia–caudal)** |
| Calibración de n (Automated n Value Calibration) | **Ejecutar > Calibración automática de n** |
| Sediment Data + Quasi-Unsteady Flow + Sediment Analysis | **Ejecutar > Transporte de sedimentos (lecho móvil)** |
| Non-Newtonian / Mud and Debris Flow (unsteady) | **Editar > Datos de flujo no permanente > pestaña Tipo de fluido** |
| HEC-RAS Controller / scripting | `engine/scripting.py`, `python -m QMachine_Water.engine.cli` (**Ayuda > Scripting**) |
| Unsteady Flow Data | **Editar > Datos de flujo no permanente** |
| Unsteady Flow Analysis | **Ejecutar > Análisis de flujo no permanente** (F6) |
| Stage and Flow Hydrographs / animación | **Ver > Hidrogramas y animación** |
| Dam Breach (Inline Structure) | **Editar > Estructuras en línea**, grupo *Rotura (brecha)* |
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
   2. *Importar a QMachine-Water*: elegir MDE, eje y cortes → se extraen estación-elevación, River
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
- **Puentes** (`engine/crossings.py`): tablero con cota superior e inferior y pilas. Flujo
  bajo por el método de energía (control crítico en la abertura, clase B) y por **Yarnell**
  (forma de pila), tomando la respuesta de mayor energía como HEC-RAS; flujo a **presión**
  (compuerta u orificio) y **vertimiento sobre el tablero** con sumergencia.
- **Alcantarillas** circulares o de cajón, uno o varios barriles: control de **entrada**
  (ecuaciones de FHWA HDS-5 con sus coeficientes por tipo de entrada) y de **salida**
  (pérdidas de entrada, fricción y salida), el mayor de ambos; **sobrevertimiento del camino**.
  Puentes y alcantarillas funcionan igual en flujo permanente y no permanente.
- **Distribución horizontal de velocidades** por franjas (reparto por conveyance, como HEC-RAS).
- **Diseño hidráulico** (`engine/design.py`): socavación por contracción (Laursen), en pilas
  (CSU/HEC-18) y en estribos (Froehlich, HIRE); canal uniforme (Manning); capacidad de
  transporte de sedimentos (Meyer-Peter & Müller, Engelund-Hansen).
- Bordes: nivel conocido, profundidad normal (pendiente), crítica.
- Áreas inefectivas, diques (levees), n horizontal, muros verticales en extremos, interpolación de secciones.
- Unidades SI o US Customary.

### Flujo no permanente (`engine/unsteady.py`)
- Ecuaciones de **Saint-Venant** completas en **malla alternada semi-implícita**: niveles en las
  secciones y velocidades entre ellas; advección descentrada que conserva el momentum
  (Stelling & Duinmeijer, 2003); gravedad y fricción implícitas; sistema de niveles resuelto
  con el **Newton anidado de Casulli** (matriz M, converge siempre).
- Diseñado para los casos en que el esquema de Preissmann de HEC-RAS suele fallar:
  **pendientes fuertes, régimen mixto con resaltos móviles, roturas de presa y cauces que se
  secan**. Δt automático (Courant de la velocidad ≤ 0,9) con el Δt del usuario como máximo.
- Almacenamiento por zona (LOB / canal / ROB, incluidas las áreas inefectivas): **balance de
  masa exacto**, informado al final de cada simulación.
- Condiciones de borde: hidrograma de caudal o de nivel, profundidad normal, curva de
  descarga; uniones con nivel común; caudales laterales; vertederos, compuertas, puentes y
  alcantarillas con flujo en ambos sentidos; **brecha** de rotura (Fread) con parámetros sugeridos por **Froehlich (2008)**.
- Condición inicial con el motor de flujo permanente + calentamiento.
- Resultados: envolvente máxima e instantes como perfiles (gráficos, tablas y RAS Mapper),
  hidrogramas por sección y **animación del perfil** en el tiempo.
- Validado contra la solución exacta de **Stoker** (rotura instantánea con choque) y con
  pruebas de conservación, onda de crecida, supercrítico, resalto, red y rotura de presa
  (`tests/test_unsteady.py`).

### Hidrología lluvia–caudal (`engine/hydrology.py`)
- **Tormenta de diseño**: tabla de lluvia, distribución **SCS tipo II** de 24 h o **bloques
  alternos** desde una curva IDF i = a/(d+b)^c.
- **Pérdidas** por subcuenca: **número de curva SCS** (λ ajustable), **Green-Ampt** con
  encharcamiento (texturas de Rawls et al., 1983) o pérdida inicial y constante; % impermeable.
- **Hidrograma unitario adimensional del SCS** (t_lag = 0,6·Tc, volumen exacto), Tc por
  California o Kirpich; **caudal base** constante o con recesión.
- Los hidrogramas se envían al flujo no permanente como condición de borde aguas arriba o
  caudal lateral (varias subcuencas en un punto se suman). Validado en `tests/test_hydrology.py`.

### Calibración automática del n (`engine/calibration.py`)
- Ajusta **factores** que multiplican el n (cauce y planicies, o un solo factor; para todo el
  modelo o **por tramo**), conservando las diferencias entre secciones.
- Contra **marcas de crecida / niveles por perfil** (flujo permanente) o **hidrogramas de nivel**
  medidos (flujo no permanente). Mínimos cuadrados acotados (SciPy `least_squares`) en escala
  logarítmica; sin SciPy, búsqueda por coordenadas. Pocas decenas de corridas.
- Informa RMSE, sesgo y error máximo antes y después, y el rango de n resultante.

### Transporte de sedimentos con lecho móvil (`engine/sediment.py`)
- Ecuación de **Exner** con flujo **cuasi no permanente** (bloques de caudal constante, como
  HEC-RAS): la hidráulica es el flujo permanente de QMachine-Water (con puentes, alcantarillas,
  vertederos y uniones) y se recalcula cuando el lecho cambia más que una fracción de la
  profundidad. Paso de tiempo adaptativo; balance de masa exacto.
- Funciones de transporte: **Meyer-Peter & Müller**, **Wong & Parker**, **Engelund-Hansen** y
  **Wilcock & Crowe**. Varias fracciones granulométricas con **capa activa de Hirano**
  (acorazamiento y afinamiento) y ocultamiento tipo Egiazaroff.
- Aporte aguas arriba en equilibrio (× factor, sobre el lecho inicial), curva Qs = a·Q^b o
  agua clara; límite de erosión; opción de transporte no equilibrado (longitud h·U/ω).
- Resultados: perfil y cambio del lecho en el tiempo, volúmenes, caudal sólido, D50 superficial;
  el lecho final se puede **aplicar a la geometría**. Validado en `tests/test_sediment.py`
  (equilibrio, agua clara, pendiente de equilibrio analítica con sobrecarga, acorazamiento,
  vertedero, confluencia, SI = US).

### Flujos de detritos y de barro (`engine/debris.py`)
- El flujo no permanente acepta un **fluido no newtoniano**: la pendiente de fricción de
  Saint-Venant se reemplaza por la de la reología elegida.
  - **Bingham cuadrático** (O'Brien y Julien, 1988; el modelo de FLO-2D) para barros y flujos
    hiperconcentrados: Sf = τy/(γm·R) + K·η·u/(8·γm·R²) + n²·u²/R^(4/3), con τy y η de la
    tabla de materiales según la concentración Cv, o valores propios.
  - **Voellmy** (el modelo de RAMMS) para flujos de detritos granulares: Sf = μ + u²/(ξ·R).
- La tensión de fluencia (o μ) es un umbral implícito: la masa se **detiene** y deja un
  **depósito** donde la pendiente no alcanza a vencerla. Los hidrogramas de agua se pueden
  multiplicar por 1/(1 − Cv). Courant con la celeridad de las ondas.
- Resultados: profundidad, velocidad, h·v y **presión de impacto** máximas, y espesor final por
  sección. Validado en `tests/test_debris.py` (flujo uniforme Bingham y Voellmy exactos, capa
  estática h = τy/(γm·S), detención donde S < μ, factor de volumen, SI = US).

### Scripting y línea de comandos
```python
from QMachine_Water.engine import scripting as qr
p = qr.load("mi_rio.qras")            # o qr.current_project() dentro de QGIS
qr.run_steady(p)
qr.export_csv(qr.results_table(p), "resultados.csv")
qr.sweep(p, "flow_factor", [0.8, 1.0, 1.2], rs=975)      # escenarios
qr.calibrate(p, qr.read_observations_csv("marcas.csv", p), apply=True)
qr.run_sediment(p, inflow={"type": "none"}, series=[{"duration_h": 240, "q": 120}])
qr.set_fluid(p, "voellmy", mu=0.1, xi=500); qr.run_unsteady(p)   # flujo de detritos
qr.export_csv(qr.debris_table(p), "detritos.csv")
```
```
python -m QMachine_Water.engine.cli run       mi_rio.qras --csv resultados.csv
python -m QMachine_Water.engine.cli calibrate mi_rio.qras marcas.csv --zones both --save calibrado.qras
python -m QMachine_Water.engine.cli sweep     mi_rio.qras --param n_factor --values 0.9 1 1.1 --rs 975
python -m QMachine_Water.engine.cli sediment  mi_rio.qras --clear-water --csv lecho.csv
python -m QMachine_Water.engine.cli run       quebrada.qras --unsteady --fluid bingham --cv 0.45
```

## Pruebas
```
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_engine.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_unsteady.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_crossings.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_hydrology.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_calibration.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_sediment.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_debris.py
"C:\Program Files\QGIS 4.0.3\bin\python-qgis.bat" tests\test_qgis_integration.py
```

## Limitaciones actuales
No incluye (todavía) estructuras laterales ni modelación 2D. Cabe una sola estructura entre
dos secciones (agregue una sección intermedia si necesita dos). Los puentes no modelan
estribos esviados ni el método de momentum de HEC-RAS. En
flujo no permanente las compuertas mantienen una abertura fija durante la simulación. Las redes deben ser dendríticas (sin lazos cerrados).
En sedimentos, el cambio del lecho es uniforme en el ancho mojado (veneer), sin transporte en
las planicies fuera de los límites móviles. En flujos de detritos la concentración es constante
(no se separa el sedimento del agua), el flujo es 1D por los transectos (sin abanico 2D) y las
estructuras usan las fórmulas del agua.
QMachine-Water no está afiliado al USACE/HEC; verifique los resultados antes de usarlos en diseño.

## Licencia
GPL-2.0-or-later (ver `LICENSE`).
