# How the optimised Zarr stores are built

Physical specification of `data/optimised/` and `s3://geoaicubes/optimised`, element by
element, with what each store already had in `data/updated/` and what was added.

Companion to [`performance-optimised-report.md`](./performance-optimised-report.md), which
measures the result. This document explains the construction.

| | |
|---|---|
| Date | 2026-12-01 |
| Source | `data/updated/` — read-only |
| Output | `data/optimised/` — local, replicated to `s3://geoaicubes/optimised` |
| Command | `geoaicubes optimise build` → `optimise stats` → `optimise geozarr` → `optimise verify` |
| Extra disk | **~1.2 GB** on 70 GB of base data (~1.7 %) |

---

## 0. The one structural decision

**The base arrays were not touched.** Every store in the optimised tree is a hard-link
replica of the delivered store, plus new sibling groups under `overviews/`. Not one array
byte was rewritten, and no chunk, shard, codec or dtype was changed.

That is deliberate. Chunk and shard geometry was benchmarked and every alternative was
equal or worse (§5). The optimisation is **additive resolution levels**, not a rebuild.

```
Geodatacube_orto_2024_2025.zarr/
├── data/                 ← L0, hard-linked from data/updated, unchanged
├── bands/  time/  x/  y/  spatial_ref/
├── overviews/            ← NEW
│   ├── L8/data           ← 2 m
│   └── L64/data          ← 16 m
└── zarr.json             ← extended attributes (§4)
```

A replica costs no disk because the files are hard links. `du` reports 71 GB for the tree;
the real additional usage is 1.2 GB.

---

## 1. Base storage layout — unchanged

Verified identical in both trees. `Zarr v3`, `sharding_indexed` codec.

Note the two chunk shapes: `chunk_grid` is the **outer stored object** (the shard), and the
sharding codec's `chunk_shape` is the **inner decode unit**. This inversion is a common
source of confusion and is why `perf/readers.py` exposes `inner_chunk_map` and
`outer_chunk_map` separately.

| Store | Shape | dtype | Inner chunk | Outer shard | Bytes/object (raw) |
|---|---|---|---|---:|---:|
| `orto` | (2, 4, 78400, 128000) | uint8 | (1, 4, 512, 512) | (1, 4, 4096, 4096) | 64 MiB |
| `s2` | (240, 10, 1960, 3200) | uint16 | (1, 10, 256, 256) | (1, 10, 1024, 1024) | 20 MiB |
| `nDSM` | (2, 19600, 32000) | float32 | (1, 512, 512) | (1, 2048, 4096) | 32 MiB |
| `cobertes` | (19600, 32000) | uint8 | (512, 512) | (4096, 4096) | 16 MiB |

Observations that matter for the design:

- **`time` is always inner-chunk 1.** Each acquisition is independently addressable and
  append-friendly. A new date writes new objects and never rewrites old ones.
- **Spatial chunks are 512² or 256²**, sized so a 256 px tile window touches one object
  where aligned.
- **Shards are 4–16× the chunk side**, keeping object count manageable: `orto` has 1294
  objects instead of ~50 000 unsharded chunks.

### Compression — unchanged

| Store | Codec | Level | Shuffle | typesize |
|---|---|---:|---|---:|
| `orto` | blosc/zstd | 7 | bitshuffle | 1 |
| `cobertes` | blosc/zstd | 7 | bitshuffle | 1 |
| `s2` | blosc/zstd | 7 | byte shuffle | 2 |
| `nDSM` | blosc/zstd | 7 | byte shuffle | 4 |

Bitshuffle is used where the dtype is one byte (high bit locality); byte shuffle where it
is multi-byte. The earlier proposal to drop to level 3 was measured and rejected — level 7
compresses better with no read penalty at these sizes.

**This was already correct in the delivered stores and was left alone.**

---

## 2. What was added: overview levels

Two levels per store, written as sibling groups inside the existing Zarr hierarchy.

| Store | L0 | L8 | L64 | L8 size | L64 size |
|---|---|---|---|---|---:|---:|
| `orto` | 0.25 m | **2 m** | **16 m** | 1.1 GB | 16 MB |
| `nDSM` | 1 m | **8 m** | **64 m** | 67 MB | 1.2 MB |
| `s2` | 10 m | **80 m** | **640 m** | 35 MB | 2.8 MB |
| `cobertes` | 1 m | **8 m** | **64 m** | 1.7 MB | 132 KB |

### 2.1 Why factors of 8 and 64, not a power-of-two ladder

Only two levels are reachable by the demo zoom range. A six-level ladder (2, 4, 8, 16, 32,
64) would cost ~33 % of base storage (~23 GB) for zooms nothing requests.

At Montseny (41.75 °N), a z13 tile is ~19 m/px and z16 is ~2.4 m/px. For `orto` that means
z13 wants ~16 m and z16 wants ~2 m — exactly L64 and L8. The two chosen factors cover the
whole useful range at 1.7 % overhead.

### 2.2 Level chunking

Each level is chunked to be **one to a few objects per tile**, not to match the parent:

| Level | Shape | Inner chunk | Outer shard |
|---|---|---|---|
| `orto` L8 | (2, 4, 9800, 16000) | (1, 1, 512, 512) | (1, 1, 512, 512) |
| `orto` L64 | (2, 4, 1225, 2000) | (1, 1, 512, 512) | (1, 1, 512, 512) |
| `nDSM` L8 | (2, 2450, 4000) | (1, 512, 512) | (1, 512, 512) |
| `s2` L8 | (22, 10, 245, 400) | (1, 1, 245, 400) | (1, 1, 245, 400) |

Two decisions there:

- **Bands are split to `(1, 1, y, x)` at `orto` L8/L64.** A tile request selects three
  bands; reading them as three objects is cheaper than decoding a 4-band object, and the
  level is small enough that the extra objects do not matter.
- **Small levels collapse the spatial chunk to the whole array** (`nDSM` L64, `s2` L64).
  Splitting a 306 × 500 array into 512² chunks would create empty objects.

Levels are **not sharded beyond one chunk** where the array fits in one chunk — sharding
adds an index fetch per read, which is only worth paying when it prevents a large object
count.

### 2.3 Resampling — chosen by data type

| Store | Method | Why |
|---|---|---|
| `orto` | `average` | Continuous imagery; a mean preserves radiometry |
| `nDSM` | `average` | Continuous elevation |
| `s2` | `average` | Continuous reflectance |
| `cobertes` | **`nearest`** | Categorical class codes |

`cobertes` must never be averaged. Averaging class codes invents classes that were never in
the source — a mean of codes 11 (forest) and 14 (open space) is 12.5, which is not a class.
`infer_resampling` detects this from `geoaicubes_class_table` or `flag_values` attributes and
refuses to average.

Both methods are **nodata-aware**: averaging uses `nanmean`, so a block that is entirely
nodata produces NaN rather than 0.

### 2.4 Georeferencing — the failure this prevents

Each level carries its own `GeoTransform` and its own `x`/`y` pixel-centre coordinates:

```
L0  GeoTransform = 427000.0  0.25  0.0  4630900.0  0.0  -0.25
L8  GeoTransform = 427000.0  2.0   0.0  4630900.0  0.0  -2.0
L64 GeoTransform = 427000.0  16.0  0.0  4630900.0  0.0  -16.0
```

A level that inherits the parent's transform **writes successfully and then renders
blank**, raising `WindowError` only at tile time. That happened twice during development.
`optimise verify` now asserts that each level's `GeoTransform` pixel size matches its
coordinate step, so the build fails loudly instead of shipping a dead level.

Coordinates are trimmed to whole blocks before striding. Without that, a dimension not
divisible by the factor (`19600 % 64 ≠ 0`) yields one extra coordinate value, the attach
fails, and the level silently loses its `y` axis.

### 2.5 Streaming build — memory bound

Levels are built by reading the parent in **4096 px 2-D tiles**, not whole dates.

`orto` is 37 GiB per date with 4 bands; two dates is 75 GiB and the process was OOM-killed
before this was added. Row strips were worse in a different way — 128000 px wide means any
strip spans every shard in its row, costing a full shuffle per strip (0.62 s each, ~50 min
for the store). 2-D tiling gives 0.74 s per tile, ~8 min for `orto` L8, at ~1 GiB peak RSS.

---

## 3. Statistics — new

Every store now carries per-band distribution statistics in the data array's attributes.

```
geoaicubes_stats = {"store": "...", "bands": [
  {"index": 2, "label": "B04", "p2": 1.0, "p98": 1560.0, "min": ..., "max": ..., ...}]}
```

### Why this was necessary, not cosmetic

The render default was inferred from **dtype alone**:

```
uint8  → (0, 255)
uint16 → (0, 65535)
float  → (0, 3000)
```

Both of the last two were wrong for this data:

| Store | Old stretch | Actual p2–p98 | Result before |
|---|---|---|---|
| `nDSM` | (0, 3000) | **−0.27 – 21.24** | rendered **black** |
| `s2` B04 | (0, 65535) | **1 – 1560** | rendered near-black |
| `s2` B08 | (0, 65535) | **482 – 4572** | rendered near-black |
| `orto` RED | (0, 255) | **17 – 233** | washed out |

`nDSM` spans −7.1 to 22.7 m. Against a `(0, 3000)` stretch every real value sat in the
bottom 0.8 % of the range — hence a black tile. `render.py` now prefers `geoaicubes_stats`
over the dtype guess, and falls back to the dtype default only when a store carries none.

p2/p98 rather than min/max because min/max include the nodata sentinel and single-pixel
outliers.

Computed by sampling ~2 M pixels per band on a stride grid — within ~0.1 % of the exact
percentile at a fraction of the cost on 40 Gpix stores.

**Scope limit:** these are whole-store statistics. Accurate for the demo bbox; at planetary
scale the distribution is dominated by the commonest land cover and per-region statistics
would be needed.

---

## 4. Metadata — new

### 4.1 GeoZarr conventions

Three composable, UUID-identified conventions on the root group:

```json
"zarr_conventions": [
  {"name": "multiscales", "uuid": "d35379db-…"},
  {"name": "proj",        "uuid": "f17cb550-…"},
  {"name": "spatial",     "uuid": "689b58e2-…"}
],
"multiscales": {"layout": [
  {"asset": "0",            "spatial:transform": [0.25,0,427000,0,-0.25,4630900], "spatial:shape": [78400,128000]},
  {"asset": "overviews/L8", "derived_from": "0",            "transform": {"scale": [8,8]},  "spatial:transform": [2,0,…]},
  {"asset": "overviews/L64","derived_from": "overviews/L8", "transform": {"scale": [8,8]},  "spatial:transform": [16,0,…]}
]},
"proj:code": "EPSG:25831"
```

Two details that are easy to get wrong:

- **`scale` is relative to `derived_from`**, not to the base. L64 derived from L8 is a scale
  of 8, not 64. Absolute resolution lives in `spatial:transform`.
- **`spatial:transform` is the 6-element GDAL-ordered affine** `[dx, 0, x0, 0, dy, y0]`.

Pinned to spec **v0.1** (classification *Pilot*). The schema URL carries the version tag, so
a future v1 is a metadata-only re-pin. The convention is designed to be safely ignorable —
a non-GeoZarr reader is unaffected, which is asserted by a test.

The tiler prefers `multiscales.layout` when present: one metadata read gives every level's
resolution, instead of opening each group.

### 4.2 `nDSM` CRS repair — applied to both trees

The delivered store declared itself as:

```
LOCAL_CS["ETRS89 / UTM zone 31N", UNIT["metre",1], AXIS[...]]
```

`LocalCS` is an **engineering CRS** — no datum, no ellipsoid, no authority. The name suggests
UTM 31N but the type says otherwise, and PROJ refuses to transform to or from it:

```
rasterio._err.CPLE_NotSupportedError:
  Cannot find coordinate operations from 'EPSG:3857' to
  { "type": "EngineeringCRS", "datum": { "name": "Unknown engineering datum" } }
```

Every `nDSM` tile failed. The array data was already correct ETRS89 / UTM 31N — only the
declaration was wrong — so this is a metadata splice, not a reprojection:

| | Before | After |
|---|---|---|
| CRS type | `LOCAL_CS` (engineering) | `PROJCS` (projected) |
| `epsg_code` | absent | `25831` |
| Reprojectable | no | yes |

Applied to `data/updated` **and** `data/optimised`, because both are served. Metadata only;
zero array bytes touched.

> The API must be restarted after this change — the store cache holds consolidated metadata
> for the process lifetime, and a running container keeps serving the old WKT.

---

## 5. What was considered and rejected

Measured, not assumed. These were all in earlier proposals.

| Change | Measurement | Verdict |
|---|---|---|
| `T_chunk = 2` on `s2` | NDVI `n1` 0.56×, AI `batched` 0.49×, `chips_w4` 0.72× | **Loss** — halves requests, doubles bytes |
| Temporal sharding at `T_chunk = 1` | 22 dates: 44 RT → 44 RT | No effect on reads |
| Unsharding / smaller shards | 256² chip: 1 RT → 2 RT when sharded | Sharding *adds* reads by design |
| Splitting bands into 4-band chunks | 2-band read: 2 RT → 4 RT | Multiplies requests |
| zstd level 3 | Level 7 gave 1.32× vs 1.17× ratio, no read penalty | Keep 7 |
| Six-level pyramid | ~23 GB for zooms nothing requests | Two levels only |
| Region partitioning | No evidence; large effort | Out of scope |

The pattern is consistent: **request count dominates and bytes are nearly irrelevant** on
this endpoint (`corr(time, RT) = 0.86` vs `corr(time, MB) = 0.07`). Only changes that reduce
round-trips can help, and only the pyramid does.

---

## 6. Summary — what was already there vs what is new

| Element | `data/updated` | `data/optimised` |
|---|---|---|
| Zarr v3 + sharding | ✅ present | unchanged |
| `time` inner chunk = 1 | ✅ present | unchanged |
| Spatial chunk 256²/512² | ✅ present | unchanged |
| Shard 4–16× chunk | ✅ present | unchanged |
| blosc/zstd level 7 + shuffle | ✅ present | unchanged |
| dtype choices | ✅ present | unchanged |
| Base array bytes | — | **untouched, hard-linked** |
| Overview levels L8 / L64 | ❌ absent | **new — the entire optimisation** |
| Per-level `GeoTransform` | ❌ n/a | **new** |
| Nodata-aware mean / nearest | ❌ n/a | **new** |
| Per-band p2/p98 stats | ❌ absent | **new** |
| GeoZarr multiscales/proj/spatial | ❌ absent | **new** |
| `nDSM` valid CRS | ❌ `LOCAL_CS` | **repaired** |
| Streaming build | ❌ n/a | **new** (4096 px tiles, ~1 GiB peak) |

**In one sentence:** the delivered stores were already well built at the chunk and codec
level — the optimisation adds precomputed resolution levels and the metadata needed to serve
and style them, at 1.7 % storage cost and without touching a single base-array byte.

---

## 7. Reproducing

```bash
# build levels (idempotent; --overwrite to rebuild)
uv run geoaicubes optimise build --all --levels 8,64

# per-band statistics (runs on both trees)
uv run geoaicubes optimise stats --all

# GeoZarr attributes (additive, safe to re-run)
uv run geoaicubes optimise geozarr --all

# the gate: fails if a level is blank or mis-georeferenced
uv run geoaicubes optimise verify --levels 8,64
```

`optimise verify` asserts, per level: coordinates exist and have ≥ 2 pixels, the coordinate
step is positive and finite, `GeoTransform` matches it to 1e-6, and a sampled slice is not
entirely zero. That last check is what catches a level that writes fine and renders blank.
