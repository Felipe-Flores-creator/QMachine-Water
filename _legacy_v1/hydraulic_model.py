import math
from qgis.core import QgsGeometry, QgsPointXY

def extract_profile(transect_geom, dem_layer, step=1.0):
    """
    Extrae el perfil de elevación a lo largo de una geometría de línea.
    Retorna una lista de tuplas (distancia, elevación, x, y).
    """
    length = transect_geom.length()
    profile = []
    
    # Raster provider
    provider = dem_layer.dataProvider()
    
    for d in range(int(length) + 1):
        if d > length: d = length
        point_geom = transect_geom.interpolate(d)
        if not point_geom: continue
        
        pt = point_geom.asPoint()
        
        # Muestrear el DEM
        value, res = provider.sample(pt, 1)
        if res:
            profile.append((d, value, pt.x(), pt.y()))
            
    return profile

def calculate_conveyance(profile, wse):
    """
    Calcula el Área (A) y el Perímetro Mojado (P) para una elevación de superficie de agua dada.
    profile: list of (dist, elev, x, y)
    wse: Water Surface Elevation
    Retorna (A, P, left_point, right_point)
    """
    A = 0.0
    P = 0.0
    
    water_points = []
    
    for i in range(len(profile) - 1):
        d1, z1, x1, y1 = profile[i]
        d2, z2, x2, y2 = profile[i+1]
        
        # Si ambos puntos están bajo el agua
        if z1 <= wse and z2 <= wse:
            h1 = wse - z1
            h2 = wse - z2
            dist = d2 - d1
            A += 0.5 * (h1 + h2) * dist
            P += math.hypot(dist, z2 - z1)
            water_points.append(profile[i])
            water_points.append(profile[i+1])
            
        # Intersección: z1 bajo el agua, z2 sobre el agua
        elif z1 <= wse and z2 > wse:
            fraction = (wse - z1) / (z2 - z1)
            d_int = d1 + fraction * (d2 - d1)
            x_int = x1 + fraction * (x2 - x1)
            y_int = y1 + fraction * (y2 - y1)
            h1 = wse - z1
            dist = d_int - d1
            A += 0.5 * h1 * dist
            P += math.hypot(dist, wse - z1)
            water_points.append(profile[i])
            water_points.append((d_int, wse, x_int, y_int))
            
        # Intersección: z1 sobre el agua, z2 bajo el agua
        elif z1 > wse and z2 <= wse:
            fraction = (wse - z2) / (z1 - z2)
            d_int = d2 - fraction * (d2 - d1)
            x_int = x2 - fraction * (x2 - x1)
            y_int = y2 - fraction * (y2 - y1)
            h2 = wse - z2
            dist = d2 - d_int
            A += 0.5 * h2 * dist
            P += math.hypot(dist, wse - z2)
            water_points.append((d_int, wse, x_int, y_int))
            water_points.append(profile[i+1])
            
    if len(water_points) == 0:
        return 0, 0, None, None
        
    water_points.sort(key=lambda item: item[0])
    left_pt = water_points[0]
    right_pt = water_points[-1]
    
    return A, P, left_pt, right_pt

def solve_manning(profile, Q, n, S, tol=0.01, max_iter=1000):
    """
    Resuelve la ecuación de Manning para encontrar la WSE (Water Surface Elevation) y la Velocidad.
    Q = (1/n) * A * (A/P)^(2/3) * S^(1/2)
    """
    if not profile:
        return None, None, None, None
        
    min_elev = min([p[1] for p in profile])
    max_elev = max([p[1] for p in profile])
    
    wse_low = min_elev
    wse_high = max_elev
    
    best_wse = min_elev
    best_left = None
    best_right = None
    best_A = 0
    
    # Bisección simple para encontrar la profundidad normal
    for _ in range(max_iter):
        wse_mid = (wse_low + wse_high) / 2.0
        A, P, l_pt, r_pt = calculate_conveyance(profile, wse_mid)
        
        if P == 0 or A == 0:
            Q_calc = 0
        else:
            R = A / P
            Q_calc = (1.0 / n) * A * math.pow(R, 2.0/3.0) * math.sqrt(S)
            
        if abs(Q_calc - Q) < tol:
            vel = Q / A if A > 0 else 0
            return wse_mid, l_pt, r_pt, vel
            
        if Q_calc < Q:
            wse_low = wse_mid
        else:
            wse_high = wse_mid
            
        best_wse = wse_mid
        best_left = l_pt
        best_right = r_pt
        best_A = A
        
    vel = Q / best_A if best_A > 0 else 0
    return best_wse, best_left, best_right, vel
