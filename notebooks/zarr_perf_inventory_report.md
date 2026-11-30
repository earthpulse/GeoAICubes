# Zarr performance inventory report

This document explains the dictionary returned by `zarr_perf_inventory()` in `utils.py`. Use it when exploring ICGC GeoDataCube stores in `00_icgc_data.ipynb` and when freezing metadata for [D1.3 performance work](../references/geodatacubes-performance-review.md).

## How you get a report

```python
from utils import zarr_perf_inventory

report = zarr_perf_inventory(path_to_store, label="orto 2024")
# Same structure, no printed tables:
report = zarr_perf_inventory(path, verbose=False)
```

To persist for benchmarks or filing:

```python
import json
from pathlib import Path

Path("orto_2024_inventory.json").write_text(
    json.dumps(report, indent=2, default=str)
)
```

Optional flags:

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `open_dataset` | `True` | If `False`, only on-disk + `zarr.json` (no `logical`, `variables`, or read timings). |
| `first_read` | `True` | If `False`, skip `first_scalar_read_ms` and `first_window_read` (still opens the dataset when `open_dataset=True`). |
| `verbose` | `True` | Print human summary and pandas tables. |

---

## Top-level keys

| Key | Always present? | Meaning |
|-----|-----------------|---------|
| `store` | Yes | Absolute path to the `.zarr` directory. |
| `label` | Yes | Short name you passed (or the store basename). |
| `on_disk` | If directory exists | Encoded size on local filesystem. |
| `zarr_root` | If `zarr.json` or `.zmetadata` exists | Store format and consolidation. |
| `arrays_physical` | If v3 inline consolidated metadata | Per-array layout from `zarr.json` (not from xarray). |
| `open_ms` | If `open_dataset=True` | Wall time to `xr.open_zarr` (milliseconds). |
| `logical` | If `open_dataset=True` | Scientific grid and semantics from xarray. |
| `variables` | If `open_dataset=True` | One entry per data variable in the Dataset. |
| `first_scalar_read_ms` | If `first_read=True` | Time to read one pixel (all dims index 0). |
| `first_window_read` | If grid ≥ 256×256 and `first_read=True` | Time and size of a fixed 256×256 probe. |

---

## `on_disk`

Measures the **stored** footprint on disk (compressed files + metadata), not the uncompressed array size xarray shows in the notebook.

| Field | Meaning |
|-------|---------|
| `encoded_bytes` | Sum of file sizes under the store directory. |
| `encoded_mib` | Same in mebibytes (1024²). |
| `file_count` | Number of files (chunks, shards, JSON, indexes). Many small files can hurt remote latency even when total MiB is modest. |

Compare `encoded_mib` to `variables[].logical_mib` to see compression ratio at a glance (orto is heavily compressed; logical ~40 GiB vs ~33 GiB on disk is store-dependent).

---

## `zarr_root`

Parsed from the store root metadata file.

| Field | Meaning |
|-------|---------|
| `zarr_format` | `2` or `3`. ICGC delivery uses **v3**. |
| `consolidated` | e.g. `inline` — full array metadata embedded in `zarr.json` so clients need fewer round trips (important on S3/HTTP). |
| `root_attrs_keys` | Top-level attribute names on the dataset group (e.g. `bounds`, `transform`, `dtype`). |

---

## `arrays_physical`

One object per Zarr **array** in consolidated metadata (`data`, `bands`, `x`, `y`, `spatial_ref`, …). This is the **physical** layout; it drives I/O cost.

| Field | Meaning |
|-------|---------|
| `shape` | Array shape in storage order. |
| `dtype` | Stored dtype (`uint8`, `uint16`, …). |
| `dims` | Dimension names, same order as `shape`. |
| `chunk_shape` | **Outer** chunk grid: the unit Zarr addresses in the store (often one file or one shard object per chunk). |
| `fill_value` | Value used for missing/unwritten cells in that array. For `data`, often `0` — check whether that is nodata or a valid DN. |
| `codec_names` | Codec chain at the array level (e.g. `sharding_indexed`, `zstd`). |
| `shard_inner_chunk_shape` | When sharding is used, the **inner** chunk inside each shard — this is often what a single read/decompress step touches. |
| `compression_detail` | Human-readable Blosc/ZSTD settings when present. |
| `chunk_counts_per_dim` | `ceil(size / chunk_size)` per dimension. |
| `num_chunks` | Product of chunk counts (number of outer chunks). |
| `logical_bytes_per_array_chunk` | Uncompressed bytes if you fully materialize one **outer** chunk. |
| `logical_bytes_per_inner_chunk` | Same for one **inner** shard chunk (when sharding applies). |

### Chunks vs sharding (orto example)

For `Geodatacube_orto2024.zarr`, `data` might show:

- `chunk_shape`: `(4, 4096, 4096)` — bands + spatial outer unit.
- `shard_inner_chunk_shape`: `(4, 512, 512)` — compressed pieces inside the shard.

A 256×256 map window that fits in one inner tile still may decode **all four bands** because the band dimension is size 4 in each chunk. That is **read amplification** (see performance review §2).

Printed table columns map as: `shard_inner` → `shard_inner_chunk_shape`, `fill` → `fill_value`, `codecs` → `codec_names`.

---

## `logical`

What the dataset **means** for analysis and serving, from xarray after open.

| Field | Meaning |
|-------|---------|
| `crs` | Best-effort EPSG code from `spatial_ref` (e.g. `EPSG:25831` orto, `EPSG:32631` Sentinel). |
| `extent_xy` | `(minx, miny, maxx, maxy)` from x/y coordinates (metres for UTM). |
| `pixel_size_m` | `x` and `y` ground resolution in metres from GeoTransform / `transform`. |
| `dims` | Dimension lengths (`bands`, `y`, `x`, or `time`, `band`, …). |
| `coords` | Coordinate name → dtype string. |
| `dataset_attrs` | Copy of common global attrs: `bounds`, `transform`, `width`, `height`, `count`, `dtype`. |
| `primary_variable` | Largest data variable by element count (usually `data`). |
| `time` | See below; `null` for static layers (orto). |
| `perf_windows` | Derived helpers for D1.3 window sizes (see below). |

### `logical.time`

| Field | Meaning |
|-------|---------|
| `dim` | Name of the time dimension (`time`, `t`, …). |
| `count` | Number of time steps. |
| `start` / `end` | ISO timestamps of first and last valid step. |
| `values` | Full list of step timestamps if `count ≤ 48`; omitted for long series. |

### `logical.perf_windows`

Ties pixel size to the fixed windows in `geodatacubes-performance-review.md`:

| Field | Meaning |
|-------|---------|
| `256_px_side_m` | Edge length in metres of a 256×256 pixel square at native resolution (e.g. 64 m for 25 cm orto). |
| `640_m_square_px` | Side length in **pixels** of a 640 m geographic square (e.g. 2560 px at 25 cm). |

Use these when designing I1 (256² vs 1024² windows) and viewer tile tests.

---

## `variables`

List of scientific arrays (typically one main `data` array).

| Field | Meaning |
|-------|---------|
| `name` | Variable name in the Dataset. |
| `dims` | Tuple of dimension names in order (e.g. `bands, y, x` or `time, band, y, x`). **Order matters** for chunk alignment. |
| `dtype` | In-memory dtype xarray uses (e.g. `uint8`, `uint16`). |
| `shape` | Length per dimension. |
| `logical_mib` | Uncompressed size `nbytes / 1024²` if you loaded the whole array. |
| `xarray_encoding_chunks` | Chunk size per dimension as xarray reports in `encoding["chunks"]` — should match `arrays_physical.data.chunk_shape` when metadata is consistent. |
| `attrs_nodata` | `_FillValue` / `missing_value` / `nodata` from attrs or encoding; may be `null` even when Zarr `fill_value` is 0. |
| `scale_factor` / `add_offset` | CF scaling; important for Sentinel DN → reflectance (`value = scale * raw + offset`). |
| `attrs_sample_keys` | First 20 attribute keys on the variable (grid_mapping, masks, etc.). |

---

## Read probes (timing)

These are **single-run hints** on your machine (OS cache, SSD). Not a substitute for I0/I1 benchmark protocol.

| Field | Meaning |
|-------|---------|
| `open_ms` | Time until the Dataset is open (metadata + lazy arrays). |
| `first_scalar_read_ms` | Time to `.isel` index 0 on every dimension and read one scalar — first touch of real data. |
| `first_window_read` | Object with: |
| → `selection` | Indexers used (256×256 in `y`/`x`, first band/time if present). |
| → `logical_bytes` | Uncompressed size of the requested slice (not wire bytes). |
| → `ms` | Time to `.compute()` that slice. |

For fair D1.3 numbers, follow the review: cold/warm cache, repeats, remote endpoint, and wire-byte logging.

---

## Example report shape (abbreviated)

```json
{
  "store": "/…/Geodatacube_orto2024.zarr",
  "label": "orto 2024",
  "on_disk": {
    "encoded_bytes": 35380944512,
    "encoded_mib": 33757.66,
    "file_count": 653
  },
  "zarr_root": {
    "zarr_format": 3,
    "consolidated": "inline",
    "root_attrs_keys": ["bounds", "conventions", "count", "crs", "dtype", "height", "transform", "width"]
  },
  "arrays_physical": {
    "data": {
      "shape": [4, 78400, 128000],
      "chunk_shape": [4, 4096, 4096],
      "shard_inner_chunk_shape": [4, 512, 512],
      "num_chunks": 640,
      "fill_value": 0
    }
  },
  "open_ms": 141.46,
  "logical": {
    "crs": "EPSG:25831",
    "extent_xy": [427000.125, 4611300.125, 458999.875, 4630899.875],
    "pixel_size_m": {"x": 0.25, "y": 0.25},
    "perf_windows": {"256_px_side_m": 64.0, "640_m_square_px": 2560},
    "primary_variable": "data",
    "time": null
  },
  "variables": [ { "name": "data", "logical_mib": 38147.09, "xarray_encoding_chunks": {"bands": 4, "y": 4096, "x": 4096} } ],
  "first_scalar_read_ms": 7.1,
  "first_window_read": {
    "logical_bytes": 65536,
    "ms": 3.84
  }
}
```

---

## Relation to `geoaicubes` inventory API

`src/geoaicubes/io/inventory.py` exposes a similar **logical** subset via `GET /api/v1/inventory/zarr` (CRS, extent, time, chunks, nodata). The notebook report adds:

- On-disk encoded size and file count
- Zarr v3 codecs and **shard inner** chunks from `zarr.json`
- Quick open/read probes
- `perf_windows` for benchmark design

When the library inventory is extended for production, this JSON schema is a useful reference for which exploration fields are worth promoting.

---

## Related files

| File | Role |
|------|------|
| `notebooks/utils.py` | `zarr_perf_inventory`, `flatten_zarr_dict` |
| `notebooks/00_icgc_data.ipynb` | Runs inventory on all demo stores |
| `references/geodatacubes-performance-review.md` | I0–I5, A1–A3, V1–V5 test definitions |