# ICGC GeoDataCube Zarr inventory — main findings

> Source inventory snapshot. The current build also requires the 2023 land-cover map. See [input names](../docs/data.md).

**Scope:** access and performance · frozen metadata for [performance-benchmarks.md](../docs/performance-benchmarks.md).

**Sources:** `zarr_perf_inventory()` ([utils.py](utils.py), schema in [zarr_perf_inventory_report.md](zarr_perf_inventory_report.md)) run on the local ICGC delivery under `data/GEODATACUBE_ZARR_openEO/`. Machine-readable outputs: [reports/*.json](reports/).

**Caveat:** Open and read timings in each JSON file are **single local SSD probes** (warm OS cache likely). They support sanity checks only, not I0/I1 acceptance numbers. Repeat on cold/warm cache, remote S3/HTTP, and the benchmark protocol before locking API/viewer limits.

---

## Executive summary

| Finding | Implication |
|--------|-------------|
| All six demo stores are **Zarr v3** with **inline consolidated** `zarr.json` | Good for few round trips once on object storage; promote consolidation in production inventory. |
| **Sharding** is universal on `data`: outer chunks + **512×512 inner** tiles (ortho also bundles **4 bands** per inner tile) | Small map windows still touch multiband chunks on ortho (**read amplification**). Benchmarks must log **wire bytes**, not only logical window size. |
| **Orthophotos** dominate footprint (~**33.8 GiB**, **653** files each) with modest compression (~12% vs uncompressed) | Remote latency and listing cost matter; orto drives storage and I2 scan tests. |
| **Sentinel-2 4D** cube is **~1.2 GiB** on disk vs **~28 GiB** logical (**~23×** compression) | Excellent storage efficiency; time dimension chunked as **one step per outer chunk** (240 steps) suits date scrubbing (I3). |
| **CRS split:** orto / nDSM / labels → **EPSG:25831**; Sentinel → **EPSG:32631** | Reprojection or explicit CRS in API/viewer; do not assume one grid for cross-layer maths without alignment checks. |
| **Shared 10 m / 1 m extent** on Sentinel, nDSM, and land-cover grid; orto is **0.25 m** on the same geographic bbox (different pixel dimensions) | Use `perf_windows` per layer when sizing I1 (256² px) vs “640 m square” (geographic) windows. |
| **`fill_value` = 0** on Zarr arrays but **`attrs_nodata` is null** in xarray for all main variables | Confirm with ICGC whether 0 is nodata or valid DN before masking in NDVI/training (I3, A1). |
| **xarray `encoding["chunks"]` reports inner shard size (512)**, while `arrays_physical` in JSON shows **outer** chunk shape (e.g. 4096) | When comparing layouts, use JSON `arrays_physical` + `zarr.json`; do not rely on xarray chunk display alone. |

---

## Store catalog (frozen 2025-11 local copy)

| Label | Store (basename) | CRS | Resolution (m) | Logical grid | On disk (MiB) | Files | Outer `data` chunks | Inner shard |
|-------|------------------|-----|----------------|--------------|---------------|-------|---------------------|-------------|
| orto2024 | `Geodatacube_orto2024.zarr` | EPSG:25831 | 0.25 | 4 × 78 400 × 128 000 `uint8` | 33 757.7 | 653 | (4, 4096, 4096) | (4, 512, 512) |
| orto2025 | `Geodatacube_orto2025.zarr` | EPSG:25831 | 0.25 | same as 2024 | 33 622.4 | 653 | same | same |
| ndsm2024 | `Geodatacube_nDSM2024.zarr` | EPSG:25831 | 1.0 | 19 600 × 32 000 `float32` | 1 546.1 | 87 | (2048, 4096) | (512, 512) |
| ndsm2025 | `Geodatacube_nDSM2025.zarr` | EPSG:25831 | 1.0 | same as 2024 | 1 431.7 | 87 | same | same |
| sentinel4D | `Geodatacube_S22024_2025.zarr` | EPSG:32631 | 10.0 | 240 × 10 × 1 960 × 3 200 `uint16` | 1 221.2 | 187 | (1, 10, 1024, 1024) | (1, 10, 256, 256) |
| label | `GeoDataCube_cobertes-sol-v1r0-2023.zarr` | EPSG:25831 | 1.0 | 19 600 × 32 000 `uint8` | 18.5 | 47 | (4096, 4096) | (512, 512) |

**Extents (logical, metres):**

- Orto: ~(427 000, 4 611 300) – (459 000, 4 630 900) at 0.25 m (sub-pixel coordinate origin).
- nDSM / label: same corner bounds at **1 m** steps (half-pixel offset vs orto).
- Sentinel: ~(427 000, 4 611 310) – (458 990, 4 630 900) at **10 m** (note ~10 m shift on east/north vs 1 m products).

**Time coverage:** only Sentinel — **240** steps from **2024-01-01** through **2025-10-01** (`time` dimension). All other layers are static.

**Compression:** Blosc + **ZSTD level 7** on `data` (bitshuffle on `uint8` ortho/label, shuffle on `float32`/`uint16`). Orto 2024/2025 on-disk sizes differ by &lt;0.4% with identical layout and logical size (~38 281 MiB uncompressed).

---

## Physical layout and I/O behaviour

### Zarr v3 + sharding

Every main `data` array uses codec `sharding_indexed` with an inner chunk grid of **512×512** pixels (plus band/time dimensions where present). Outer chunks group many inner tiles (e.g. orto **64 MiB** logical per outer chunk; **1 MiB** per inner tile including all 4 bands).

**Orto read amplification:** dimension order is `bands, y, x`. A 256×256 window on **one band** still lives inside inner chunks sized `(4, 512, 512)` — expect up to **four bands** decoded per touched inner tile. RGB or NDVI from red+NIR requires multiple band indices but may not reduce decoded bytes if bands share chunks.

**Sentinel read amplification:** outer chunk is `(1, 10, 1024, 1024)` — one date, **all 10 bands**. A single-band I1 window still pulls the full band group for each inner `(1, 10, 256, 256)` tile. Favour measuring **one band vs RGB vs all bands** explicitly in I1.

**Temporal chunking (Sentinel):** `time` chunk size **1** in the outer shape → **1 920** spatial-time outer chunks (240 × 2 × 4). Good for **one-date** map tiles and series that hop dates; less ideal for reads that merge many dates in one spatial chunk.

### File count vs bytes

| Layer | Files | MiB | MiB / file (avg) |
|-------|------:|----:|-----------------:|
| Orto | 653 | ~33 700 | ~52 |
| Sentinel | 187 | ~1 221 | ~6.5 |
| nDSM | 87 | ~1 490 | ~17 |
| Label | 47 | ~19 | ~0.4 |

Orto’s **653** objects (chunks + metadata) is the main candidate for **HTTP/S3 latency** sensitivity in I0 (open) and I2 (random window order). Label is tiny on disk but still **40** outer chunks at 1 m — enough for tile and training-chip tests at 1 m.

### Benchmark window helpers (`logical.perf_windows`)

Fixed pixel windows mean different **ground extents** per product ([performance review §1](zarr_perf_inventory_report.md#logicalperf_windows)):

| Layer | 256 px edge (m) | 640 m square (px side) |
|-------|----------------:|-----------------------:|
| Orto 0.25 m | 64 | 2 560 |
| nDSM / label 1 m | 256 | 640 |
| Sentinel 10 m | 2 560 | 64 |

Use **256² px** for cross-format storage comparisons at equal pixel count; use **640 m geographic** squares when emulating user map selections (V1–V5).

---

## Metadata gaps to close before ML and STAC

1. **Nodata:** Zarr `fill_value` is **0** (or 0.0) everywhere; xarray reports **`attrs_nodata`: null**. Land-cover and height products may use 0 as a real or missing code — confirm class table and mask rules with ICGC (G1).
2. **Reflectance scaling:** Sentinel `scale_factor` / `add_offset` are **null** in inventory JSON — verify band calibration before NDVI (I3) and document in API inventory.
3. **Band naming:** Orto exposes a string coordinate `bands` (4 channels); Sentinel uses integer `band` (10). Freeze band→wavelength mapping for RGB and NDVI tests.
4. **Chunk reporting:** Production `geoaicubes.io.inventory` should expose **outer chunk + inner shard** from `zarr.json`, not only xarray’s inner 512 — aligns notebook schema with API (see [zarr_perf_inventory_report.md § Relation to geoaicubes](zarr_perf_inventory_report.md#relation-to-geoaicubes-inventory-api)).

---

## Local probe timings (indicative only)

| Label | `open_ms` | `first_scalar_read_ms` | 256² window `ms` | Window logical bytes |
|-------|----------:|-----------------------:|-----------------:|---------------------:|
| orto2024 | 20.5 | 6.6 | 7.6 | 65 536 (1 band) |
| orto2025 | 20.1 | 5.8 | 6.9 | 65 536 |
| ndsm2024 | 14.0 | 6.1 | 7.4 | 262 144 |
| ndsm2025 | 14.7 | 5.9 | 6.6 | 262 144 |
| sentinel4D | 11.9 | 4.1 | 4.5 | 131 072 (1 band, 1 time) |
| label | 11.5 | 3.4 | 4.1 | 65 536 |

Opens are **11–21 ms** locally with consolidated metadata — useful for I0 baselines. Window reads do **not** yet quantify decompressed vs wire bytes or multiband amplification.

---

## Recommended next steps

Aligned with [performance-benchmarks.md](../docs/performance-benchmarks.md):

1. **I0 / I1** on orto2024 and sentinel4D: 256² and 1024² windows, single band vs RGB, interior vs chunk-boundary windows; log chunks touched and bytes on wire (MinIO then EOTDL).
2. **I3** NDVI field series on sentinel4D with explicit nodata/mask rules once confirmed; held-out field geometry from ICGC notebook.
3. **V1** tile path: orto at 256 px XYZ vs 640 m geographic selection; Sentinel date scrub with `time` chunk size 1.
4. **A1 / A2** label layer at 1 m: chip reads aligned to **512** inner shards; compare with coarser orto chips for context.
5. Promote this JSON schema fields into `src/geoaicubes/io/inventory.py` and `GET /api/v1/inventory/zarr` (encoded size, shard inner shape, `perf_windows`, codecs).

---

## Related files

| Path | Role |
|------|------|
| [zarr_perf_inventory_report.md](zarr_perf_inventory_report.md) | Field dictionary for each JSON key |
| [reports/](reports/) | Per-store `*_report.json` |
| [00_data_inventory.ipynb](00_data_inventory.ipynb) | Notebook that generated the reports |
| [docs/performance-benchmarks.md](../docs/performance-benchmarks.md) | I0–I5, A1–A3, V1–V5 test definitions |