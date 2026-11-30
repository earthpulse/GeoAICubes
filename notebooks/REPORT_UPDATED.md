# Derived GeoDataCube Zarr inventory — main findings

**Deliverable context:** D1.2 library / D1.3 access and performance · demo-ready layers under `data/updated/` for API, viewer, and STAC.

**Sources:** `zarr_perf_inventory()` ([utils.py](utils.py), schema in [zarr_perf_inventory_report.md](zarr_perf_inventory_report.md)) on stores built by [`scripts/build_data_updates.py`](../scripts/build_data_updates.py) from `data/GEODATACUBE_ZARR_openEO/`. Machine-readable outputs: [reports_updated/*.json](reports_updated/). Regenerate via [`01_data_updates.ipynb`](01_data_updates.ipynb).

**Caveat:** Open and read timings in each JSON file are **single local SSD probes** (warm OS cache likely). They support sanity checks only, not I0/I1 acceptance numbers. The orto merged store open time (~136 ms) is an outlier versus source-year stores (~20 ms) in [REPORT.md](REPORT.md)—repeat on cold/warm cache and after consolidation checks.

---

## Executive summary

| Finding | Implication |
|--------|-------------|
| **Four derived stores** replace six source-year products (orto and nDSM merged on `time`; cobertes and Sentinel rewritten in place under `data/updated/`) | Demo config and `GEOAICUBES_STORAGE__*` should point at `data/updated/` when exercising band names, legends, and multi-year stacks. |
| **Band semantics fixed:** ortho `bands` → `RED,GRN,BLU,NIR`; Sentinel `band` → **`bands`** with **`B02`…`B12`** string coordinate | Viewer/API can use stable band keys for RGB and NDVI; aligns with `src/geoaicubes/demo/icgc_derived.py`. |
| **Cobertes** carries **`geoaicubes_colormap`**, **`geoaicubes_legend`**, **`geoaicubes_class_table`**, and CF **`flag_*`** attrs | TiTiler-style rendering and training chip legends without hard-coded class tables in the frontend. |
| **nDSM** is a **2-step** temporal stack (**2024-01-01**, **2025-01-01**); encoded size ≈ sum of source years (~**2 978 MiB**) | Change detection and height deltas can use one store; `time` chunk size **1** suits year toggling. |
| **Orto merge** adds `time` + band labels but inventory shows **`time` count = 1** while **on-disk size ≈ 2×** one source ortho year (~**67.4 GiB**) | Reconcile metadata, footprint, and notebook previews before G1 freeze; see [Orto merge caveats](#orto-merge-caveats). |
| **One damaged source shard** on `Geodatacube_orto2025.zarr` was filled with **0** during merge (`geoaicubes_damaged_shards`) | Mask or exclude that window in demos; confirm with ICGC whether source delivery should be re-cut. |
| Layout remains **Zarr v3**, **inline consolidated** metadata, **sharding** with **512×512** inner tiles (plus band/time axes where present) | Same I/O amplification lessons as [REPORT.md](REPORT.md); outer chunk shapes preserved on Sentinel/nDSM rewrites. |
| **CRS unchanged:** orto / nDSM / cobertes → **EPSG:25831**; Sentinel → **EPSG:32631** | Cross-layer maths still needs explicit alignment/reprojection. |

---

## Derivation catalog (local `data/updated/`, Nov 2025)

| Label | Store (basename) | CRS | Res (m) | Primary `data` shape | Time | On disk (MiB) | Files | Outer `data` chunks | Inner shard |
|-------|------------------|-----|---------|----------------------|------|---------------|-------|---------------------|-------------|
| orto_merged | `Geodatacube_orto_2024_2025.zarr` | EPSG:25831 | 0.25 | 1 × 4 × 78 400 × 128 000 `uint8` | 1 step† | 67 354.9 | 1294 | (1, 4, 4096, 4096) | (1, 4, 512, 512) |
| ndsm_merged | `Geodatacube_nDSM_2024_2025.zarr` | EPSG:25831 | 1.0 | 2 × 19 600 × 32 000 `float32` | 2 | 2 977.8 | 169 | (1, 2048, 4096) | (1, 512, 512) |
| sentinel_updated | `Geodatacube_S22024_2025.zarr` | EPSG:32631 | 10.0 | 240 × 10 × 1 960 × 3 200 `uint16` | 240 | 1 106.5 | 189 | (1, 10, 1024, 1024) | (1, 10, 256, 256) |
| cobertes_updated | `GeoDataCube_cobertes-sol-v1r0-2023.zarr` | EPSG:25831 | 1.0 | 19 600 × 32 000 `uint8` | static | 18.5 | 47 | (4096, 4096) | (512, 512) |

†Orto `time` coordinate and `data` shape report **one** step (`2024-01-01` only) despite build intent for 2024+2025; see below.

**Extents (logical, metres)** match the source delivery (half-pixel / 10 m offsets unchanged):

- Orto: ~(427 000.1, 4 611 300.1) – (459 000.0, 4 630 899.9) at **0.25 m**.
- nDSM / cobertes: ~(427 000.5, 4 611 300.5) – (458 999.5, 4 630 899.5) at **1 m**.
- Sentinel: ~(427 000.0, 4 611 310.0) – (458 990.0, 4 630 900.0) at **10 m**.

**Time coverage:**

- **Sentinel:** 240 steps **2024-01-01** – **2025-10-01** (unchanged span).
- **nDSM:** 2 steps **2024-01-01**, **2025-01-01**.
- **Orto:** JSON reports 1 step; root attrs claim merge of 2024+2025.
- **Cobertes:** static 2023 product.

---

## What changed vs source Zarrs

| Product | Build step | Metadata / schema |
|---------|------------|---------------------|
| Cobertes | Copy + attrs | `geoaicubes_derived`, class table, colormap, legend JSON, `flag_meanings` / `flag_values`, `long_name` |
| Sentinel-2 | Relabel + rewrite | Dim `band` → `bands`; coordinate values `B02`…`B12`; `geoaicubes_derived` on root; `bands` vlen-utf8 auxiliary array |
| nDSM | `merge_zarr_on_time` | Single store `Geodatacube_nDSM_2024_2025.zarr`; `geoaicubes_derived`; xarray **`attrs_nodata`: NaN** on `data` |
| Orto | `merge_zarr_on_time` + band labels | `bands` `RED,GRN,BLU,NIR`; dim order `(time, bands, y, x)`; `geoaicubes_derived`; optional damage log attrs |

**Footprint vs [REPORT.md](REPORT.md) (source tree):**

| Layer | Source (2 stores where applicable) | Updated | Notes |
|-------|--------------------------------------|---------|--------|
| Orto | ~67.4 GiB total (2× ~33.8 GiB) | 67 355 MiB, 1294 files | ~same bytes as two sources; logical shape still one year |
| nDSM | ~2 978 MiB | 2 978 MiB | Sum preserved |
| Sentinel | ~1 221 MiB | 1 106 MiB | ~9% smaller after rewrite |
| Cobertes | ~18.5 MiB | 18.5 MiB | Grid unchanged; richer attrs |

---

## Physical layout and I/O behaviour

### Zarr v3 + sharding

Derived `data` arrays keep the same sharding pattern as the ICGC delivery: **Blosc ZSTD-7** inside **`sharding_indexed`** inner tiles of **512** pixels (and full band/time groups per inner tile where applicable).

**Orto read amplification:** dimension order `(time, bands, y, x)`. A 256×256 window on one band still lives in inner chunks `(1, 4, 512, 512)` — expect up to **four bands** decoded per touched inner tile (unchanged from source ortho).

**Sentinel read amplification:** outer chunk `(1, 10, 1024, 1024)` — one date, all **10** bands. Band naming does not change chunk grouping; I1 should still measure single-band vs RGB vs all-band decode cost.

**nDSM temporal chunking:** outer `time` chunk **1** with **2** steps → two spatial-time outer chunks per spatial tile column. Good for year-on-year height comparison at map zoom.

### File count vs bytes

| Layer | Files | MiB | MiB / file (avg) |
|-------|------:|----:|-----------------:|
| Orto merged | 1294 | 67 355 | ~52 |
| Sentinel updated | 189 | 1 106 | ~5.9 |
| nDSM merged | 169 | 2 978 | ~17.6 |
| Cobertes updated | 47 | 18.5 | ~0.4 |

Orto remains the latency-sensitive store for I0/I2 once published to MinIO/EOTDL.

### Benchmark window helpers (`logical.perf_windows`)

| Layer | 256 px edge (m) | 640 m square (px side) |
|-------|----------------:|-----------------------:|
| Orto 0.25 m | 64 | 2 560 |
| nDSM / cobertes 1 m | 256 | 640 |
| Sentinel 10 m | 2 560 | 64 |

---

## Metadata improvements for API and viewer

1. **Band coordinates** are human-readable on ortho and Sentinel; use these in `GET /api/v1/inventory/zarr` and tile requests instead of integer band indices.
2. **Land-cover rendering:** read `geoaicubes_colormap` / `geoaicubes_legend` on cobertes `data` (class **0** omitted from legend per derive helper).
3. **Provenance:** root `geoaicubes_derived` strings document each transformation for STAC `description` / lineage fields.
4. **Chunk reporting:** JSON `arrays_physical` + `zarr.json` remain authoritative over xarray `encoding["chunks"]` (still reports inner **512**).

**Still open (unchanged from source inventory):**

- Sentinel `scale_factor` / `add_offset` remain **null** in JSON — confirm reflectance scaling before NDVI (I3).
- Cobertes Zarr `fill_value` **0** with **`attrs_nodata`: null** — class 0 is explicitly “No data / background” in the class table; agree mask rules with ICGC (G1).

---

## Orto merge caveats

1. **Damaged shard:** root `geoaicubes_damaged_shards` records one **`Geodatacube_orto2025.zarr`** shard (checksum mismatch) filled with **0** at region `y` 36 864–40 960, `x` 12 288–16 384 (bands 0–4, `time_index` 1 in source). Build used `--allow-damaged-chunks` (see `logs/build_data_updates_orto_repair.log`).
2. **Time dimension:** `zarr.json` and inventory JSON show `data` shape **`[1, 4, 78400, 128000]`** and `time` length **1**, while encoded size and file count are both ~**2×** a single source ortho year. Treat year-on-year ortho demos as **blocked** until `01_data_updates.ipynb` checks and a rebuild confirm **`time` = 2** with expected coordinates.
3. **Compression:** merged orto **on-disk** (~67 GiB) exceeds **logical** single-year uncompressed (~38.3 GiB) in the inventory — investigate re-encode settings before publishing the full orto stack to object storage.

---

## Local probe timings (indicative only)

| Label | `open_ms` | `first_scalar_read_ms` | 256² window `ms` | Window logical bytes |
|-------|----------:|-----------------------:|-----------------:|---------------------:|
| orto_merged | 135.7 | 68.4 | 15.1 | 65 536 (1 band, 1 time) |
| ndsm_merged | 11.4 | 7.0 | 8.4 | 262 144 (`time=0`) |
| sentinel_updated | 14.0 | 14.3 | 13.0 | 131 072 (1 band, 1 time) |
| cobertes_updated | 8.2 | 6.3 | 5.7 | 65 536 |

Relative to source-year probes in [REPORT.md](REPORT.md), cobertes/nDSM/Sentinel window reads are in the same ballpark; orto **open** and **scalar** reads are much higher on this pass—profile consolidated metadata size and cache state before using these as I0 baselines.

---

## Recommended next steps

1. **Orto:** fix `time` length / footprint mismatch; re-merge or validate coordinates; document damaged tile in README or `references/` when AOI is frozen (G1).
2. **D1.2:** wire `UPDATED_STORES` paths and band/legend attrs into `src/geoaicubes/io/inventory.py` and demo Compose env (`data/updated/`).
3. **D1.3 I1/I3:** run NDVI and chip reads on `sentinel_updated` and `cobertes_updated` using named bands and legend attrs.
4. **Publication:** after orto fix, benchmark MinIO/EOTDL reads for merged orto (largest object count) and merged nDSM (2-step time).

---

## Related files

| Path | Role |
|------|------|
| [zarr_perf_inventory_report.md](zarr_perf_inventory_report.md) | Field dictionary for each JSON key |
| [reports_updated/](reports_updated/) | Per-store `*_report.json` |
| [01_data_updates.ipynb](01_data_updates.ipynb) | Build verification, previews, report regeneration |
| [REPORT.md](REPORT.md) | Source delivery inventory (`data/GEODATACUBE_ZARR_openEO/`) |
| [../scripts/build_data_updates.py](../scripts/build_data_updates.py) | CLI builder for `data/updated/` |
| [../src/geoaicubes/demo/icgc_derived.py](../src/geoaicubes/demo/icgc_derived.py) | Derivation definitions and demo band/class tables |