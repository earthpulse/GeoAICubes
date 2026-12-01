"""Zarr inventory API models (Step 1 D2). Wired to routes in I4."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ZarrStoreStatus = Literal["ok", "error"]


class InventoryVariable(BaseModel):
    name: str
    dtype: str
    shape: list[int]
    logical_mib: float | None = None
    encoding_chunks: dict[str, int] = Field(default_factory=dict)
    nodata: float | int | None = None
    scale_factor: float | None = None
    add_offset: float | None = None


class InventoryOnDisk(BaseModel):
    encoded_bytes: int
    encoded_mib: float
    file_count: int


class InventoryZarrRoot(BaseModel):
    zarr_format: int | None = None
    consolidated: str | None = None
    root_attrs_keys: list[str] = Field(default_factory=list)


class InventoryPerfWindows(BaseModel):
    px_256_side_m: float
    m640_square_px: int


class InventoryPhysicalArray(BaseModel):
    name: str
    shape: list[int] | None = None
    dtype: str | None = None
    dims: list[str] | None = None
    chunk_shape: list[int] | None = None
    shard_inner_chunk_shape: list[int] | None = None
    num_chunks: int | None = None
    fill_value: float | int | str | None = None
    codec_names: list[str] = Field(default_factory=list)
    compression_detail: list[str] = Field(default_factory=list)
    logical_bytes_per_inner_chunk: int | None = None


class InventoryProbeTimings(BaseModel):
    first_scalar_read_ms: float | None = None
    first_window_read_ms: float | None = None
    first_window_logical_bytes: int | None = None


class StorePerformanceProfile(BaseModel):
    """Performance-oriented layout and probe data (``notebooks/utils.zarr_perf_inventory``)."""

    on_disk: InventoryOnDisk | None = None
    zarr_root: InventoryZarrRoot | None = None
    pixel_size_m: dict[str, float | None] = Field(default_factory=dict)
    perf_windows: InventoryPerfWindows | None = None
    primary_variable: str | None = None
    physical_arrays: list[InventoryPhysicalArray] = Field(default_factory=list)
    open_ms: float | None = None
    probe: InventoryProbeTimings | None = None


class InventoryExtent(BaseModel):
    bbox: tuple[float, float, float, float] = Field(
        ...,
        description="[minx, miny, maxx, maxy] in extent.crs",
    )
    crs: str


class InventoryTime(BaseModel):
    dim: str
    values: list[str] | None = None
    start: str | None = None
    end: str | None = None
    count: int | None = None


RenderMode = Literal["rgb", "single", "categorical"]


class ExtraDimInfo(BaseModel):
    name: str
    kind: Literal["nominal", "ordinal", "datetime"]
    labels: list[str]


class RenderDefaults(BaseModel):
    mode: RenderMode
    sel: dict[str, list[str]] = Field(default_factory=dict)
    bidx: list[int] | None = None
    rescale: list[tuple[float, float]]
    colormap_name: str | None = None
    colormap: dict[int, list[int]] | None = None


class LegendEntry(BaseModel):
    value: int
    label: str
    color: str


class RenderCapability(BaseModel):
    modes: list[RenderMode]
    variable: str
    extra_dims: list[ExtraDimInfo]
    defaults: RenderDefaults
    legend: list[LegendEntry] = Field(default_factory=list)
    primary: bool = False


class InventoryLevel(BaseModel):
    """One resolution level available for tiling.

    ``group`` is ``None`` for the base array, otherwise the zarr group to pass as
    ``?group=`` (or leave unset so the API picks it from the zoom).
    """

    name: str
    group: str | None = None
    resolution: float = Field(description="metres per pixel")
    factor: int = 1


class ZarrStoreInventory(BaseModel):
    id: str
    uri: str
    path: str
    status: ZarrStoreStatus
    error: str | None
    dims: list[str]
    variables: list[InventoryVariable]
    crs: str | None
    extent: InventoryExtent | None
    time: InventoryTime | None = None
    nodata: dict[str, float | int | None]
    chunks: dict[str, dict[str, int]]
    tile_url_template: dict[str, str]
    render_capabilities: dict[str, RenderCapability] = Field(default_factory=dict)
    levels: list[InventoryLevel] = Field(
        default_factory=list,
        description="Resolution levels; empty when the store has no overviews",
    )
    performance: StorePerformanceProfile | None = Field(
        default=None,
        description="Zarr layout, storage footprint, and optional read probes",
    )


class ZarrInventoryList(BaseModel):
    stores: list[ZarrStoreInventory]
    count: int
