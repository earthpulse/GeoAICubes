"""ICGC demo Zarr derivations under ``data/updated/`` (uses ``io.zarr_derive``)."""

from __future__ import annotations

from pathlib import Path

import xarray as xr

from geoaicubes.config import StorageConfigError, lookup_env, project_root
from geoaicubes.io import zarr_derive as zd

UPDATED_STORES: dict[str, str] = {
    "cobertes": "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
    "sentinel": "Geodatacube_S22024_2025.zarr",
    "ndsm": "Geodatacube_nDSM_2024_2025.zarr",
    "orto": "Geodatacube_orto_2024_2025.zarr",
}

DEMO_ORTO_BANDS = ("RED", "GRN", "BLU", "NIR")

DEMO_S2_BAND_NAMES = (
    "B02",
    "B03",
    "B04",
    "B05",
    "B06",
    "B07",
    "B08",
    "B8A",
    "B11",
    "B12",
)

DEMO_COBERTES_CLASSES: dict[int, str] = {
    0: "No data / background",
    1: "Artificial surfaces",
    2: "Urban fabric",
    3: "Industrial, commercial, transport",
    4: "Mines, dumps, construction",
    5: "Artificial non-agricultural",
    6: "Agricultural areas",
    7: "Arable land",
    8: "Permanent crops",
    9: "Pastures",
    10: "Heterogeneous agriculture",
    11: "Forest and semi-natural",
    12: "Forests",
    13: "Scrub and herbaceous",
    14: "Open spaces with little vegetation",
    15: "Wetlands",
    16: "Water bodies",
}

_DEMO_COBERTES_PALETTE: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 0, 0),
    (128, 128, 128, 255),
    (220, 20, 60, 255),
    (255, 69, 0, 255),
    (210, 105, 30, 255),
    (255, 215, 0, 255),
    (255, 250, 205, 255),
    (255, 255, 0, 255),
    (255, 165, 0, 255),
    (173, 255, 47, 255),
    (154, 205, 50, 255),
    (34, 139, 34, 255),
    (0, 100, 0, 255),
    (107, 142, 35, 255),
    (189, 183, 107, 255),
    (0, 139, 139, 255),
    (0, 0, 255, 255),
)


def resolve_source_root(explicit: Path | None) -> Path:
    """Raw ICGC per-year delivery (not the demo ``data/updated`` tree)."""
    if explicit is not None:
        return explicit.resolve()
    raw = lookup_env("GEOAICUBES_SOURCE__ROOT")
    if raw:
        return Path(raw).resolve()
    msg = (
        "Pass --source to the ICGC delivery Zarr root, or set GEOAICUBES_SOURCE__ROOT "
        "(per-year stores). GEOAICUBES_LOCAL__ROOT is the runtime demo tree only."
    )
    raise StorageConfigError(msg)


def default_output_root() -> Path:
    return (project_root() / "data" / "updated").resolve()


def _transform_orto_bands(ds: xr.Dataset) -> xr.Dataset:
    return zd.assign_band_labels(ds, DEMO_ORTO_BANDS)


def build_orto_merged(
    source_root: Path,
    output_root: Path,
    *,
    year_a: str = "Geodatacube_orto2024.zarr",
    year_b: str = "Geodatacube_orto2025.zarr",
    out_name: str = "Geodatacube_orto_2024_2025.zarr",
    allow_damaged_chunks: bool = False,
) -> Path:
    return zd.merge_zarr_on_time(
        [source_root / year_a, source_root / year_b],
        ["2024-01-01", "2025-01-01"],
        output_root / out_name,
        prepare=_transform_orto_bands,
        dim_order=("time", "bands", "y", "x"),
        data_chunks=(1, 4, 512, 512),
        data_shards=(1, 4, 4096, 4096),
        derived_note=(
            "merged orto 2024+2025; bands coord RED,GRN,BLU,NIR (storage order)"
        ),
        allow_damaged_chunks=allow_damaged_chunks,
    )


def build_ndsm_merged(
    source_root: Path,
    output_root: Path,
    *,
    year_a: str = "Geodatacube_nDSM2024.zarr",
    year_b: str = "Geodatacube_nDSM2025.zarr",
    out_name: str = "Geodatacube_nDSM_2024_2025.zarr",
) -> Path:
    return zd.merge_zarr_on_time(
        [source_root / year_a, source_root / year_b],
        ["2024-01-01", "2025-01-01"],
        output_root / out_name,
        dim_order=("time", "y", "x"),
        data_chunks=(1, 512, 512),
        data_shards=(1, 2048, 4096),
        derived_note="merged nDSM 2024+2025",
    )


def _transform_sentinel(ds: xr.Dataset) -> xr.Dataset:
    return zd.relabel_band_dimension(
        ds,
        DEMO_S2_BAND_NAMES,
        from_dim="band",
        to_dim="bands",
        dim_order=("time", "bands", "y", "x"),
        string_width=4,
    )


def build_sentinel_renamed(
    source_root: Path,
    output_root: Path,
    *,
    src_name: str = "Geodatacube_S22024_2025.zarr",
    out_name: str = "Geodatacube_S22024_2025.zarr",
) -> Path:
    src = source_root / src_name
    merge_encoding: dict[str, dict] = {}
    orto_ref = source_root / "Geodatacube_orto2024.zarr"
    if orto_ref.is_dir():
        with xr.open_zarr(orto_ref) as orto:
            if "bands" in orto.variables:
                enc_bands = dict(orto["bands"].encoding)
                merge_encoding["bands"] = zd.encoding_subset(enc_bands)

    def transform(ds: xr.Dataset) -> xr.Dataset:
        out = _transform_sentinel(ds)
        out.attrs["geoaicubes_derived"] = (
            "band dim renamed to bands with Sentinel-2 names"
        )
        return out

    with xr.open_zarr(src) as tpl, xr.open_zarr(src) as raw:
        derived = transform(raw)
        enc = zd.encoding_from_template(
            tpl,
            derived,
            data_chunks=(1, 10, 256, 256),
            data_shards=(1, 10, 1024, 1024),
        )
        enc.pop("band", None)
        enc.pop("bands", None)
        enc.update(merge_encoding)
        return zd.write_zarr_v3(derived, output_root / out_name, enc)


def _transform_cobertes(ds: xr.Dataset) -> xr.Dataset:
    return zd.attach_categorical_metadata(
        ds,
        "data",
        DEMO_COBERTES_CLASSES,
        palette_rgba=_DEMO_COBERTES_PALETTE,
        long_name="land cover class (cobertes del sòl v1r0)",
        derived_note="cobertes with colormap + legend attrs (demo)",
    )


def build_cobertes_merged(
    source_root: Path,
    output_root: Path,
    *,
    year_a: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
    year_b: str = "cobertes-sol-v1r0-2024_openEO.zarr",
    out_name: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
) -> Path:
    """Merge 2023+2024 cobertes on ``time`` and attach categorical legend attrs.

    Output keeps the historical store id used by inventory/STAC/tests; the cube
    now has ``time`` labels ``2023-01-01`` and ``2024-01-01``.
    """
    return zd.merge_zarr_on_time(
        [source_root / year_a, source_root / year_b],
        ["2023-01-01", "2024-01-01"],
        output_root / out_name,
        prepare=_transform_cobertes,
        dim_order=("time", "y", "x"),
        data_chunks=(1, 512, 512),
        data_shards=(1, 4096, 4096),
        derived_note="merged cobertes 2023+2024; colormap + legend attrs (demo)",
    )


def build_cobertes_with_legend(
    source_root: Path,
    output_root: Path,
    *,
    src_name: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
    out_name: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
) -> Path:
    """Backward-compatible alias: merge 2023+2024 when the 2024 source is present."""
    year_b = "cobertes-sol-v1r0-2024_openEO.zarr"
    if (source_root / year_b).is_dir() and src_name.endswith("2023.zarr"):
        return build_cobertes_merged(
            source_root,
            output_root,
            year_a=src_name,
            year_b=year_b,
            out_name=out_name,
        )
    return zd.derive_zarr(
        source_root / src_name,
        output_root / out_name,
        _transform_cobertes,
    )


def build_all(
    source_root: Path | None = None,
    output_root: Path | None = None,
    *,
    include_orto: bool = True,
) -> dict[str, Path]:
    source_root = resolve_source_root(source_root)
    output_root = (output_root or default_output_root()).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    done: dict[str, Path] = {}
    done["cobertes"] = build_cobertes_merged(source_root, output_root)
    done["sentinel"] = build_sentinel_renamed(source_root, output_root)
    done["ndsm"] = build_ndsm_merged(source_root, output_root)
    if include_orto:
        done["orto"] = build_orto_merged(source_root, output_root)
    return done
