"""MCSC cobertes del sòl v1r0 — raster class codes, labels, and ICGC portal colours.

Labels match the 41-class legend in ICGC's GeoDataCube access notebook
(``data/GEODATACUBE_ZARR_openEO/GeoDataCube_access_XARRAYvsZARR_cat``).
Colours are the official ``rgb_list`` for raster values ``0``–``41``.
"""

from __future__ import annotations

# Catalan labels, code = raster uint8 (1–41 trainable; 0 = background / nodata).
ICGC_COBERTES_V1R0_CLASSES: dict[int, str] = {
    0: "No data / background",
    1: "Conreus herbacis",
    2: "Horta, vivers i conreus forçats",
    3: "Vinyes",
    4: "Oliverars",
    5: "Altres conreus llenyosos",
    6: "Conreus en transformació",
    7: "Boscos densos d'Aciculifolis",
    8: "Boscos densos de Caducifolis, Planifolis",
    9: "Boscos densos d'Esclerofil·les i Laurifolis",
    10: "Matollar",
    11: "Boscos clars d'Aciculifolis",
    12: "Boscos clars de Caducifolis, Planifolis",
    13: "Boscos clars d'Esclerofil·les i Laurifolis",
    14: "Prats i Herbassars",
    15: "Bosc de Ribera",
    16: "Sòl nu Forestal",
    17: "Zones Cremades",
    18: "Roquissars i Congestes",
    19: "Platges",
    20: "Zones Humides",
    21: "Casc Urbà",
    22: "Eixample",
    23: "Zones Urbanes Laxes",
    24: "Edificacions aïllades en l'Espai Rural",
    25: "Àrees Residencials aïllades",
    26: "Zones Verdes Urbanes",
    27: "Zones Industrials, Comercials i/o Serveis",
    28: "Zones Esportives i de Lleure",
    29: "Zones d'Extracció Minera i/o Abocadors",
    30: "Zones en Transformació",
    31: "Xarxa Viària",
    32: "Sòl nu Urbà",
    33: "Zones Aeroportuàries",
    34: "Xarxa Ferroviària",
    35: "Zones Portuàries",
    36: "Embassaments",
    37: "Llacs i Llacunes",
    38: "Cursos d'Aigua",
    39: "Basses",
    40: "Canals Artificials",
    41: "Mar",
}

# RGB from ICGC notebook ``rgb_list``: index ``code - 1`` for raster class ``code`` (1…41).
_MCSC_RGB_FULL: tuple[tuple[int, int, int], ...] = (
    (255, 255, 0),
    (204, 255, 51),
    (175, 91, 21),
    (128, 128, 0),
    (205, 205, 0),
    (255, 255, 204),
    (51, 204, 51),
    (102, 255, 51),
    (128, 128, 0),
    (150, 125, 95),
    (25, 230, 30),
    (180, 255, 155),
    (170, 165, 0),
    (195, 195, 160),
    (0, 255, 155),
    (255, 150, 50),
    (40, 40, 40),
    (121, 121, 122),
    (245, 223, 120),
    (50, 150, 255),
    (50, 150, 255),
    (255, 0, 125),
    (255, 83, 205),
    (255, 164, 226),
    (255, 200, 226),
    (255, 180, 180),
    (15, 55, 0),
    (115, 0, 85),
    (98, 0, 196),
    (37, 75, 75),
    (255, 0, 240),
    (173, 170, 202),
    (255, 230, 230),
    (103, 98, 154),
    (74, 70, 110),
    (47, 45, 70),
    (111, 111, 255),
    (0, 0, 220),
    (0, 0, 100),
    (24, 95, 148),
    (18, 70, 109),
    (0, 210, 210),
)
_MAX_CODE = max(ICGC_COBERTES_V1R0_CLASSES)


def _mcsc_rgb_for_code(code: int) -> tuple[int, int, int]:
    """Map raster class code to an ICGC notebook ``rgb_list`` row."""
    if code == _MAX_CODE:
        return _MCSC_RGB_FULL[_MAX_CODE]
    return _MCSC_RGB_FULL[code - 1]


def mcsc_v1r0_palette_rgba() -> tuple[tuple[int, int, int, int], ...]:
    """RGBA palette indexed by raster class code (0 = transparent nodata)."""
    rows: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)] * (_MAX_CODE + 1)
    for code in range(1, _MAX_CODE + 1):
        r, g, b = _mcsc_rgb_for_code(code)
        rows[code] = (r, g, b, 255)
    return tuple(rows)


def assert_mcsc_metadata_consistency() -> None:
    """Raise if class table and palette lengths diverge."""
    n = len(ICGC_COBERTES_V1R0_CLASSES)
    if len(_MCSC_RGB_FULL) != _MAX_CODE + 1:
        msg = f"MCSC colours ({len(_MCSC_RGB_FULL)}) vs class codes 0..{_MAX_CODE}"
        raise ValueError(msg)
    if set(ICGC_COBERTES_V1R0_CLASSES) != set(range(n)):
        msg = f"MCSC class codes must be contiguous 0..{n - 1}"
        raise ValueError(msg)