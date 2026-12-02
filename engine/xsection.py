# -*- coding: utf-8 -*-
"""
Sección transversal (Cross Section) al estilo HEC-RAS.

Convenciones (iguales a HEC-RAS):
  * Las estaciones crecen de izquierda a derecha mirando aguas abajo.
  * La sección se divide en LOB (margen izquierda), canal principal y ROB
    (margen derecha) mediante las estaciones de banca.
  * Las longitudes de tramo (LOB / Canal / ROB) guardadas en una sección son
    las distancias hasta la siguiente sección AGUAS ABAJO.
  * Los coeficientes de contracción/expansión de una sección se aplican al
    tramo comprendido entre ella y la sección aguas abajo.
  * Los extremos de la sección se prolongan con muros verticales si el nivel
    de agua los supera (HEC-RAS hace lo mismo y emite una advertencia).
"""
import math
import numpy as np

ZONE_L, ZONE_C, ZONE_R = 0, 1, 2
ZONE_NAMES = ("LOB", "Canal", "ROB")

_DEFAULTS = dict(
    desc="",
    bank_l=None,
    bank_r=None,
    n_l=0.06,
    n_c=0.035,
    n_r=0.06,
    n_horiz=None,      # [[estación_inicio, n], ...] variación horizontal de n
    len_l=0.0,
    len_c=0.0,
    len_r=0.0,
    cc=0.1,
    ce=0.3,
    ineff=None,        # {"l_sta","l_elev","r_sta","r_elev"} áreas inefectivas
    levee=None,        # {"l_sta","l_elev","r_sta","r_elev"} diques (levees)
    coords=None,       # [[x, y], ...] polilínea de corte en el SRC de la geometría
    interp=False,      # sección interpolada
)


def _num(v):
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


class CrossSection:
    """Sección transversal con sus propiedades hidráulicas."""

    def __init__(self, rs, sta, elev, **kw):
        self.rs = float(rs)
        self.sta = [float(s) for s in sta]
        self.elev = [float(z) for z in elev]
        for k, v in _DEFAULTS.items():
            val = kw.get(k, None)
            setattr(self, k, v if val is None else val)
        self.prepare()

    # ------------------------------------------------------------------ I/O
    def to_dict(self):
        d = {"rs": self.rs, "sta": list(self.sta), "elev": list(self.elev)}
        for k in _DEFAULTS:
            d[k] = getattr(self, k)
        return d

    @classmethod
    def from_dict(cls, d):
        kw = {k: d.get(k) for k in _DEFAULTS}
        return cls(d["rs"], d["sta"], d["elev"], **kw)

    def copy(self):
        import copy
        return CrossSection.from_dict(copy.deepcopy(self.to_dict()))

    # ------------------------------------------------------------ preparing
    def prepare(self):
        """Valida los datos y precalcula los segmentos de terreno."""
        if len(self.sta) < 2 or len(self.sta) != len(self.elev):
            raise ValueError("La sección RS %s necesita al menos 2 puntos "
                             "estación-elevación." % self.rs_label())
        pts = sorted(zip(self.sta, self.elev), key=lambda p: p[0])
        self.sta = [p[0] for p in pts]
        self.elev = [p[1] for p in pts]
        x = np.array(self.sta, dtype=float)
        z = np.array(self.elev, dtype=float)

        # Estaciones de banca
        bl = _num(self.bank_l)
        br = _num(self.bank_r)
        if bl is None:
            bl = x[0]
        if br is None:
            br = x[-1]
        bl = min(max(bl, x[0]), x[-1])
        br = min(max(br, x[0]), x[-1])
        if bl > br:
            bl, br = br, bl
        self.bank_l, self.bank_r = float(bl), float(br)

        # Variación horizontal de n
        nh = None
        if self.n_horiz:
            nh = sorted([[float(a), float(b)] for a, b in self.n_horiz
                         if _num(a) is not None and _num(b) not in (None, 0)])
            if not nh:
                nh = None
        self.n_horiz = nh

        self.ineff = self._clean_lr(self.ineff)
        self.levee = self._clean_lr(self.levee)

        # Puntos de quiebre: se insertan para que cada segmento quede
        # completamente dentro de una subdivisión.
        breaks = {bl, br}
        if nh:
            breaks.update(a for a, _ in nh)
        for dct in (self.ineff, self.levee):
            if dct:
                for key in ("l_sta", "r_sta"):
                    if dct.get(key) is not None:
                        breaks.add(dct[key])
        for b in sorted(breaks):
            if x[0] < b < x[-1] and not np.any(np.abs(x - b) < 1e-9):
                i = int(np.searchsorted(x, b))
                zb = z[i - 1] + (z[i] - z[i - 1]) * (b - x[i - 1]) / (x[i] - x[i - 1])
                x = np.insert(x, i, b)
                z = np.insert(z, i, zb)
        self._x, self._z = x, z
        self._x1, self._x2 = x[:-1], x[1:]
        self._z1, self._z2 = z[:-1], z[1:]
        self._dx = self._x2 - self._x1
        self._dz = self._z2 - self._z1
        xm = 0.5 * (self._x1 + self._x2)
        self._xm = xm
        nseg = len(xm)

        zone = np.full(nseg, ZONE_C, dtype=int)
        zone[xm < bl - 1e-9] = ZONE_L
        zone[xm > br + 1e-9] = ZONE_R
        self._zone = zone

        nseg_vals = np.empty(nseg)
        if nh:
            starts = np.array([a for a, _ in nh])
            vals = np.array([b for _, b in nh])
            idx = np.searchsorted(starts, xm, side="right") - 1
            idx[idx < 0] = 0
            nseg_vals[:] = vals[idx]
        else:
            nseg_vals[zone == ZONE_L] = float(self.n_l)
            nseg_vals[zone == ZONE_C] = float(self.n_c)
            nseg_vals[zone == ZONE_R] = float(self.n_r)
        self._n = nseg_vals

        sub = np.zeros(nseg, dtype=int)
        sid = 0
        for i in range(1, nseg):
            if zone[i] != zone[i - 1] or (zone[i] != ZONE_C and
                                          abs(nseg_vals[i] - nseg_vals[i - 1]) > 1e-12):
                sid += 1
            sub[i] = sid
        self._sub = sub
        self._nsub = sid + 1
        self._sub_zone = np.array([zone[sub == j][0] for j in range(self._nsub)])
        self._sub_n = np.array([nseg_vals[sub == j][0] for j in range(self._nsub)])
        chm = zone == ZONE_C
        self._ch_multi_n = bool(chm.any() and np.ptp(nseg_vals[chm]) > 1e-12)

        # Máscaras de diques / áreas inefectivas
        def mask(dct, side):
            if not dct or dct.get(side + "_sta") is None or dct.get(side + "_elev") is None:
                return None
            s = dct[side + "_sta"]
            return (xm < s) if side == "l" else (xm > s)
        self._lev_l = mask(self.levee, "l")
        self._lev_r = mask(self.levee, "r")
        self._ine_l = mask(self.ineff, "l")
        self._ine_r = mask(self.ineff, "r")

        self.zmin = float(z.min())
        inch = (x >= bl - 1e-9) & (x <= br + 1e-9)
        self.ch_min = float(z[inch].min()) if inch.any() else self.zmin
        self.zmax = float(z.max())
        self.lob_elev = float(np.interp(bl, x, z))
        self.rob_elev = float(np.interp(br, x, z))

    @staticmethod
    def _clean_lr(d):
        if not d:
            return None
        out = {k: _num(d.get(k)) for k in ("l_sta", "l_elev", "r_sta", "r_elev")}
        if all(v is None for v in out.values()):
            return None
        return out

    def rs_label(self):
        s = ("%.4f" % self.rs).rstrip("0").rstrip(".")
        return s + ("*" if self.interp else "")

    # ---------------------------------------------------------- hydraulics
    def _dry_mask(self, ws):
        dry = np.zeros(len(self._xm), dtype=bool)
        if self._lev_l is not None and ws < self.levee["l_elev"]:
            dry |= self._lev_l
        if self._lev_r is not None and ws < self.levee["r_elev"]:
            dry |= self._lev_r
        return dry

    def _inactive_mask(self, ws, dry):
        ina = dry.copy()
        if self._ine_l is not None and ws <= self.ineff["l_elev"]:
            ina |= self._ine_l
        if self._ine_r is not None and ws <= self.ineff["r_elev"]:
            ina |= self._ine_r
        return ina

    def props(self, ws, kc=1.0):
        """Propiedades hidráulicas para el nivel de agua ``ws``.

        kc = 1.0 (SI) o 1.486 (sistema inglés) en la ecuación de Manning.
        """
        d1 = ws - self._z1
        d2 = ws - self._z2
        dx = self._dx
        n = len(dx)
        a = np.zeros(n)
        p = np.zeros(n)
        t = np.zeros(n)
        m = np.zeros(n)
        wl = np.full(n, np.inf)
        wr = np.full(n, -np.inf)

        both = (d1 > 0) & (d2 > 0)
        if both.any():
            a1, a2, ddx = d1[both], d2[both], dx[both]
            a[both] = 0.5 * (a1 + a2) * ddx
            p[both] = np.hypot(ddx, self._dz[both])
            t[both] = ddx
            m[both] = ddx * (a1 * a1 + a1 * a2 + a2 * a2) / 6.0
            wl[both] = self._x1[both]
            wr[both] = self._x2[both]
        o1 = (d1 > 0) & (d2 <= 0)
        if o1.any():
            a1 = d1[o1]
            w = a1 / (a1 - d2[o1]) * dx[o1]
            a[o1] = 0.5 * a1 * w
            p[o1] = np.hypot(w, a1)
            t[o1] = w
            m[o1] = w * a1 * a1 / 6.0
            wl[o1] = self._x1[o1]
            wr[o1] = self._x1[o1] + w
        o2 = (d2 > 0) & (d1 <= 0)
        if o2.any():
            a2 = d2[o2]
            w = a2 / (a2 - d1[o2]) * dx[o2]
            a[o2] = 0.5 * a2 * w
            p[o2] = np.hypot(w, a2)
            t[o2] = w
            m[o2] = w * a2 * a2 / 6.0
            wl[o2] = self._x2[o2] - w
            wr[o2] = self._x2[o2]

        # Muros verticales en los extremos
        wall_l = max(ws - self._z[0], 0.0)
        wall_r = max(ws - self._z[-1], 0.0)
        p[0] += wall_l
        p[-1] += wall_r

        dry = self._dry_mask(ws)
        act = ~self._inactive_mask(ws, dry)
        actf = act.astype(float)

        nsub = self._nsub
        A_s = np.bincount(self._sub, weights=a * actf, minlength=nsub)
        P_s = np.bincount(self._sub, weights=p * actf, minlength=nsub)
        T_s = np.bincount(self._sub, weights=t * actf, minlength=nsub)
        K_s = np.zeros(nsub)
        for j in range(nsub):
            A, P = A_s[j], P_s[j]
            if A <= 0 or P <= 0:
                continue
            nn = self._sub_n[j]
            if self._sub_zone[j] == ZONE_C and self._ch_multi_n:
                sel = (self._sub == j) & act
                pw = p[sel]
                if pw.sum() > 0:
                    nn = (np.sum(pw * self._n[sel] ** 1.5) / pw.sum()) ** (2.0 / 3.0)
            K_s[j] = kc / nn * A * (A / P) ** (2.0 / 3.0)

        A_z = [float(A_s[self._sub_zone == zz].sum()) for zz in range(3)]
        K_z = [float(K_s[self._sub_zone == zz].sum()) for zz in range(3)]
        P_z = [float(P_s[self._sub_zone == zz].sum()) for zz in range(3)]
        T_z = [float(T_s[self._sub_zone == zz].sum()) for zz in range(3)]
        A_t = sum(A_z)
        K_t = sum(K_z)
        alpha = 1.0
        if K_t > 1e-30 and A_t > 1e-12:
            pos = A_s > 0
            alpha = A_t ** 2 * float(np.sum(K_s[pos] ** 3 / A_s[pos] ** 2)) / K_t ** 3
            alpha = max(alpha, 1.0)

        wet = (t > 0) & ~dry
        wet_l = float(wl[wet].min()) if wet.any() else None
        wet_r = float(wr[wet].max()) if wet.any() else None
        # Área mojada por zona incluyendo las áreas inefectivas (almacenan agua
        # aunque no conduzcan caudal); excluye lo que está detrás de un dique.
        Aw_s = np.bincount(self._sub, weights=a * (~dry), minlength=nsub)
        Aw_z = [float(Aw_s[self._sub_zone == zz].sum()) for zz in range(3)]
        return {
            "A": A_t, "K": K_t, "P": sum(P_z), "T": sum(T_z),
            "A_z": A_z, "K_z": K_z, "P_z": P_z, "T_z": T_z, "Aw_z": Aw_z,
            "alpha": alpha, "mom": float(np.sum(m * actf)),
            "T_wet": float(np.sum(t * (~dry))),
            "wet_l": wet_l, "wet_r": wet_r,
            "extended": wall_l > 0 or wall_r > 0,
        }

    # ------------------------------------------------- velocity distribution
    def _slice_geom(self, a, b, ws):
        """Área, perímetro mojado y ancho superficial del agua entre las
        estaciones a y b (incluye los muros verticales de los extremos)."""
        x = self._x
        z = self._z
        inner = x[(x > a) & (x < b)]
        xs_ = np.concatenate([[a], inner, [b]])
        zs_ = np.interp(xs_, x, z)
        x1, x2, z1, z2 = xs_[:-1], xs_[1:], zs_[:-1], zs_[1:]
        d1, d2 = ws - z1, ws - z2
        dx = x2 - x1
        A = P = T = 0.0
        for i in range(len(dx)):
            if dx[i] <= 0:
                continue
            if d1[i] > 0 and d2[i] > 0:
                A += 0.5 * (d1[i] + d2[i]) * dx[i]
                P += math.hypot(dx[i], z2[i] - z1[i])
                T += dx[i]
            elif d1[i] > 0 >= d2[i] or d2[i] > 0 >= d1[i]:
                dd = d1[i] if d1[i] > 0 else d2[i]
                w = dd / (dd - min(d1[i], d2[i])) * dx[i]
                A += 0.5 * dd * w
                P += math.hypot(w, dd)
                T += w
        # paredes verticales del terreno (estaciones repetidas)
        vert = np.where(np.abs(np.diff(x)) < 1e-12)[0]
        for k in vert:
            xv = x[k]
            if a - 1e-9 <= xv < b - 1e-9 or (abs(xv - b) < 1e-9 and abs(b - x[-1]) < 1e-9):
                lo, hi = min(z[k], z[k + 1]), max(z[k], z[k + 1])
                P += max(min(ws, hi) - lo, 0.0)
        if abs(a - x[0]) < 1e-9:
            P += max(ws - z[0], 0.0)
        if abs(b - x[-1]) < 1e-9:
            P += max(ws - z[-1], 0.0)
        return A, P, T

    def velocity_distribution(self, ws, Q, kc=1.0, nslices=(5, 10, 5)):
        """Distribución horizontal de velocidades como en HEC-RAS: cada zona
        (LOB, canal, ROB) se divide en franjas de igual ancho; el caudal de la
        zona se reparte según la conveyance de cada franja (q = Qz·K/ΣK) y la
        velocidad es q/A. Devuelve una lista de dicts
        {a, b, zone, area, q, v, depth, active}."""
        pr = self.props(ws, kc)
        Kz = pr["K_z"]
        Ktot = pr["K"]
        if Ktot <= 0:
            return []
        Qz = [Q * k / Ktot for k in Kz]
        x0, x1 = float(self._x[0]), float(self._x[-1])
        wl = pr["wet_l"] if pr["wet_l"] is not None else x0
        wr = pr["wet_r"] if pr["wet_r"] is not None else x1
        limits = ((x0, self.bank_l), (self.bank_l, self.bank_r), (self.bank_r, x1))
        out = []
        for zone, ((a, b), ns) in enumerate(zip(limits, nslices)):
            a, b = max(a, wl), min(b, wr)
            if b - a <= 1e-9 or ns <= 0:
                continue
            edges = np.linspace(a, b, int(ns) + 1)
            recs = []
            for s0, s1 in zip(edges[:-1], edges[1:]):
                A, P, T = self._slice_geom(s0, s1, ws)
                sm = np.array([0.5 * (s0 + s1)])
                _, depth, nn, act, dry = self.local_point_info(sm, ws)
                active = bool(act[0]) and A > 0 and P > 0
                K = kc / float(nn[0]) * A * (A / P) ** (2.0 / 3.0) if active else 0.0
                recs.append({"a": float(s0), "b": float(s1), "zone": zone, "area": A,
                             "K": K, "active": active, "depth": float(depth[0])})
            ksum = sum(r["K"] for r in recs)
            for r in recs:
                r["q"] = Qz[zone] * r["K"] / ksum if ksum > 0 else 0.0
                r["v"] = r["q"] / r["area"] if r["area"] > 0 and r["active"] else 0.0
                out.append(r)
        return out

    # ------------------------------------------------------------- mapping
    def local_point_info(self, stations, ws):
        """Para un arreglo de estaciones devuelve (cota_terreno, profundidad,
        n, activo, seco) — usado por el mapeo de velocidades."""
        s = np.asarray(stations, dtype=float)
        zg = np.interp(s, self._x, self._z)
        depth = np.maximum(ws - zg, 0.0)
        if self.n_horiz:
            starts = np.array([a for a, _ in self.n_horiz])
            vals = np.array([b for _, b in self.n_horiz])
            idx = np.searchsorted(starts, s, side="right") - 1
            idx[idx < 0] = 0
            nn = vals[idx]
        else:
            nn = np.where(s < self.bank_l, float(self.n_l),
                          np.where(s > self.bank_r, float(self.n_r), float(self.n_c)))
        dry = np.zeros(len(s), dtype=bool)
        ina = np.zeros(len(s), dtype=bool)
        if self.levee:
            if self.levee["l_sta"] is not None and self.levee["l_elev"] is not None \
                    and ws < self.levee["l_elev"]:
                dry |= s < self.levee["l_sta"]
            if self.levee["r_sta"] is not None and self.levee["r_elev"] is not None \
                    and ws < self.levee["r_elev"]:
                dry |= s > self.levee["r_sta"]
        if self.ineff:
            if self.ineff["l_sta"] is not None and self.ineff["l_elev"] is not None \
                    and ws <= self.ineff["l_elev"]:
                ina |= s < self.ineff["l_sta"]
            if self.ineff["r_sta"] is not None and self.ineff["r_elev"] is not None \
                    and ws <= self.ineff["r_elev"]:
                ina |= s > self.ineff["r_sta"]
        depth[dry] = 0.0
        active = (~dry) & (~ina) & (depth > 0)
        return zg, depth, nn, active, dry
