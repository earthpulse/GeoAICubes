"""ICGC demo Zarr derivations under ``data/updated/`` (uses ``io.zarr_derive``)."""

from __future__ import annotations

from pathlib import Path

import xarray as xr

from geoaicubes.config import StorageConfigError, lookup_env, project_root
from geoaicubes.demo.cobertes_v1r0 import (
    ICGC_COBERTES_V1R0_CLASSES,
    mcsc_v1r0_palette_rgba,
)
from geoaicubes.io import zarr_derive as zd

UPDATED_STORES: dict[str, str] = {
    "cobertes": "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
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

# Full MCSC v1r0 raster taxonomy (41 classes). Prefer this over the old 16-entry summary.
DEMO_COBERTES_CLASSES = ICGC_COBERTES_V1R0_CLASSES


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
    """Stack the annual orthophotos on (time, bands, y, x).

    The source order is preserved and the band labels are corrected.
    Only enable allow_damaged_chunks for an explicit repair. Consult the
    damaged-shard metadata before using filled pixels as training inputs."""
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
    """Write the 2024 and 2025 height grids as (time, y, x).

    Inputs must share a spatial grid. Return the destination store path."""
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
    """Write the Sentinel-2 cube with a named bands coordinate.

    Use a separate output directory because both stores share a basename.
    An available orthophoto provides the encoding template for band names."""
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
        ICGC_COBERTES_V1R0_CLASSES,
        palette_rgba=mcsc_v1r0_palette_rgba(),
        long_name="land cover class (cobertes del sòl v1r0)",
        derived_note="merged cobertes 2023+2024; MCSC v1r0 41-class colormap + legend",
    )


def build_cobertes_merged(
    source_root: Path,
    output_root: Path,
    *,
    year_a: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
    year_b: str = "cobertes-sol-v1r0-2024_openEO.zarr",
    out_name: str = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
) -> Path:
    """Merge 2023+2024 cobertes on ``time`` and attach categorical legend attrs."""
    return zd.merge_zarr_on_time(
        [source_root / year_a, source_root / year_b],
        ["2023-01-01", "2024-01-01"],
        output_root / out_name,
        prepare=_transform_cobertes,
        dim_order=("time", "y", "x"),
        data_chunks=(1, 512, 512),
        data_shards=(1, 4096, 4096),
        derived_note="merged cobertes 2023+2024; MCSC v1r0 41-class colormap + legend",
    )


def build_cobertes_with_legend(
    source_root: Path,
    output_root: Path,
    *,
    src_name: str = "GeoDataCube_cobertes-sol-v1r0-2023.zarr",
    out_name: str = "GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr",
) -> Path:
    """Backward-compatible alias: merge 2023+2024 when the 2024 source is present."""
    year_b = "cobertes-sol-v1r0-2024_openEO.zarr"
    if (source_root / year_b).is_dir():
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
