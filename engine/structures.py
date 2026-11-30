# -*- coding: utf-8 -*-
"""
Estructuras en línea (Inline Structures de HEC-RAS): vertedero con perfil de
cresta arbitrario y compuertas, ubicados entre dos secciones de un tramo.

Hidráulica (flujo permanente, régimen subcrítico):
  * Vertedero:  Q = C · L · H^1.5   por cada segmento de la cresta, con H la
    carga de energía aguas arriba sobre la cresta (EG − z_cresta).
  * Sumergencia del vertedero (Villemonte):
        Qs = Q · (1 − (Hd/Hu)^1.5)^0.385
  * Compuertas (tipo sluice gate):
      - nivel aguas arriba bajo el labio de la compuerta → vertedero sobre el
        umbral (Q = Cw · W · H^1.5)
      - descarga libre       → Q = Cd · W · B · √(2g·H),  H = EG − z_umbral
      - descarga sumergida   → Q = Co · W · B · √(2g·(EG − WSd))   (orificio)
  * El nivel aguas arriba es el mayor entre el que exige la estructura y el que
    da la ecuación de energía sin estructura (estructura ahogada), igual que
    HEC-RAS cuando la estructura queda sumergida.
"""
import math

WEIR_SHAPES = {"broad": "Cresta ancha", "ogee": "Ogee (perfil Creager)", "sharp": "Pared delgada"}
WEIR_DEFAULT_C = {"SI": {"broad": 1.44, "ogee": 2.10, "sharp": 1.84},
                  "US": {"broad": 2.60, "ogee": 3.80, "sharp": 3.33}}


class InlineStructure:
    def __init__(self, rs, name="", crest=None, weir_c=None, shape="broad", gates=None,
                 width=5.0, units="SI"):
        self.rs = float(rs)
        self.name = name or ""
        self.crest = [[float(s), float(z)] for s, z in (crest or [])]
        self.shape = shape if shape in WEIR_SHAPES else "broad"
        self.weir_c = float(weir_c) if weir_c else WEIR_DEFAULT_C.get(units, WEIR_DEFAULT_C["SI"])[self.shape]
        self.width = float(width or 0.0)   # ancho (largo en el sentido del flujo) del muro
        self.gates = []
        for g in gates or []:
            self.gates.append({
                "name": g.get("name", ""),
                "count": int(g.get("count", 1) or 1),
                "width": float(g.get("width", 1.0)),
                "height": float(g.get("height", 1.0)),
                "invert": float(g.get("invert", 0.0)),
                "opening": float(g.get("opening", g.get("height", 1.0))),
                "cd": float(g.get("cd", 0.6)),
                "co": float(g.get("co", 0.8)),
            })
        self.crest.sort(key=lambda p: p[0])

    # ------------------------------------------------------------------ I/O
    def to_dict(self):
        return {"rs": self.rs, "name": self.name, "crest": self.crest, "shape": self.shape,
                "weir_c": self.weir_c, "width": self.width, "gates": self.gates}

    @classmethod
    def from_dict(cls, d, units="SI"):
        return cls(d["rs"], d.get("name", ""), d.get("crest"), d.get("weir_c"),
                   d.get("shape", "broad"), d.get("gates"), d.get("width", 5.0), units)

    def label(self):
        s = ("%.4f" % self.rs).rstrip("0").rstrip(".")
        return "%s%s" % (s, " (%s)" % self.name if self.name else "")

    @property
    def crest_min(self):
        zs = [z for _, z in self.crest]
        zs += [g["invert"] for g in self.gates]
        return min(zs) if zs else None

    @property
    def weir_crest(self):
        zs = [z for _, z in self.crest]
        return min(zs) if zs else None

    @property
    def crest_max(self):
        zs = [z for _, z in self.crest]
        return max(zs) if zs else None

    # ------------------------------------------------------------ hydraulics
    @staticmethod
    def _submergence(hu, hd):
        if hu <= 0:
            return 0.0
        if hd <= 0:
            return 1.0
        r = min(hd / hu, 1.0)
        return max(1.0 - r ** 1.5, 0.0) ** 0.385

    def weir_flow(self, eg, tw):
        """Caudal sobre la cresta del vertedero para la energía aguas arriba
        ``eg`` y el nivel aguas abajo ``tw``. Devuelve (Q, sumergencia máx)."""
        if len(self.crest) < 2:
            return 0.0, 0.0
        q = 0.0
        smax = 0.0
        for (s1, z1), (s2, z2) in zip(self.crest[:-1], self.crest[1:]):
            L = s2 - s1
            if L <= 0:
                continue
            nsub = 8
            for k in range(nsub):
                zm = z1 + (z2 - z1) * (k + 0.5) / nsub
                hu = eg - zm
                if hu <= 0:
                    continue
                hd = tw - zm
                f = self._submergence(hu, hd)
                if hd > 0:
                    smax = max(smax, hd / hu)
                q += self.weir_c * (L / nsub) * hu ** 1.5 * f
        return q, smax

    def gate_flow(self, eg, tw, g):
        """Caudal por un grupo de compuertas. Devuelve (Q, tipo de flujo)."""
        Q = 0.0
        mode = "seca"
        for gate in self.gates:
            W = gate["width"] * gate["count"]
            B = min(gate["opening"], gate["height"])
            z0 = gate["invert"]
            hu = eg - z0
            if hu <= 0 or W <= 0 or B <= 0:
                continue
            lip = z0 + B
            if eg <= lip:
                f = self._submergence(hu, tw - z0)
                Q += self.weir_c * W * hu ** 1.5 * f
                mode = "vertedero (compuerta)"
            elif tw <= lip:
                Q += gate["cd"] * W * B * math.sqrt(2 * g * hu)
                mode = "compuerta libre"
            else:
                Q += gate["co"] * W * B * math.sqrt(2 * g * max(eg - tw, 0.0))
                mode = "orificio sumergido"
        return Q, mode

    def total_flow(self, eg, tw, g):
        qw, sub = self.weir_flow(eg, tw)
        qg, mode = self.gate_flow(eg, tw, g)
        return qw + qg, qw, qg, sub, mode

    def headwater(self, U, Q, tw, solver):
        """Nivel de agua en la sección aguas arriba (U) que hace pasar el
        caudal Q por la estructura con nivel aguas abajo ``tw``.
        Devuelve (ws, dict con el detalle) o (None, None) si no controla."""
        g = solver.g
        zc = self.crest_min
        if zc is None:
            return None, None

        def f(ws):
            eg = solver.energy(U, ws, Q)
            qt, qw, qg, sub, mode = self.total_flow(eg, tw, g)
            return qt - Q, (eg, qt, qw, qg, sub, mode)

        lo = max(tw, U.zmin + 1e-3, zc)
        flo, _ = f(lo)
        if flo >= 0:
            return None, None          # la estructura no limita el paso del caudal
        hi = lo + 1.0
        for _ in range(60):
            fhi, _ = f(hi)
            if fhi >= 0:
                break
            hi = lo + (hi - lo) * 2.0
        else:
            return None, None
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            fm, _ = f(mid)
            if fm < 0:
                lo = mid
            else:
                hi = mid
            if hi - lo < 1e-5:
                break
        ws = 0.5 * (lo + hi)
        _, (eg, qt, qw, qg, sub, mode) = f(ws)
        if qw > 0 and sub > 0.05:
            wmode = "vertedero (sumergencia %.0f %%)" % (100 * sub)
        elif qw > 0:
            wmode = "vertedero libre"
        else:
            wmode = ""
        return ws, {"eg": eg, "q_weir": qw, "q_gates": qg, "submergence": sub,
                    "mode": ", ".join(m for m in (wmode, mode if qg > 0 else "") if m)}
