# Optimised stores (`data/optimised`)

`geoaicubes optimise` builds resolution levels for the demo cubes and writes them to a
**separate** tree, so the delivered data under `GEOAICUBES_LOCAL__ROOT` is never
modified. After building levels, use **`make compare-up`** to open viewers on
`data/updated` vs `data/optimised` in parallel (see [Side-by-side compare stacks](deployment.md#side-by-side-compare-stacks-updated-vs-optimised)).

| Setting | Default | Meaning |
|---|---|---|
| `GEOAICUBES_LOCAL__ROOT` | `data/optimised` | API / viewer / Compose demo tree |
| `GEOAICUBES_SOURCE__ROOT` | `data/updated` | Source stores for `geoaicubes optimise` (read-only) |
| `GEOAICUBES_OPTIMISED__ROOT` | `data/optimised` | Where optimise writes levels |

```bash
# One store
uv run geoaicubes optimise build --store Geodatacube_orto_2024_2025.zarr --levels 8,64

# Everything, rebuilding levels that already exist
uv run geoaicubes optimise build --all --levels 8,64 --overwrite

# Catch a level that would render blank
uv run geoaicubes optimise verify --levels 8,64

uv run geoaicubes optimise list
```

Each store is reproduced at the target by **hard-linking** the existing arrays (no
meaningful extra disk) and levels are added as subgroups:

```
data/optimised/Geodatacube_orto_2024_2025.zarr/
├── data/                 # L0, hard-linked
└── overviews/
    ├── L8/data           # 2 m from a 0.25 m parent
    └── L64/data          # 16 m
```

Two levels cover the demo zoom range: **L8** (2 m) for z14–z16 and **L64** (16 m) for
z10–z13. A six-level ladder adds ~33 % storage for zooms nothing requests.

Measured on `orto` through the rio-tiler path, one z13 tile:

| Served from | Latency | Round-trips | Bytes |
|---|---:|---:|---:|
| L0 0.25 m | 3268 ms | 1800 | 795.7 MB |
| L64 16 m | **60 ms** | **8** | **0.66 MB** |

Levels must be **subgroups**, not sibling arrays: a sibling with a different `y`/`x`
size makes `xr.open_zarr` raise `conflicting sizes for dimension 'y'`. Each level also
needs its own `GeoTransform` — one that inherits the parent's writes fine and then
renders blank, which is what `optimise verify` catches.

### Serving levels

`rio-tiler`'s `XarrayReader` has no multiscale support: it reads whatever array it is
handed. So `api/tiles.py` exposes `tile_group_for(src_path, tile_z=...)`, which maps
zoom to a level from the levels' real resolutions:

| Zoom | Source resolution | Level served |
|---|---|---|
| 10–12 | 1 m (`cobertes`, `nDSM`) | `overviews/L64` or `L8` |
| 13–14 | 1 m | `overviews/L8` |
| 16+ | 1 m | base array (native) |
| 10–11 | 10 m (`s2`) | `overviews/L8` |
| 12+ | 10 m (`s2`) | base array |

A level is only used when its resolution is **at least as fine as** the tile's, so
`s2` at z13 reads its 10 m base rather than upsampling an 80 m overview. An explicit
`?group=` always wins, and `auto_level=false` disables selection. The inventory
advertises the available levels per store in a `levels` field.

Selection is memoised (`io/levels.py`): it is deterministic per `(store, zoom,
tilesize, prefer)` and reading `multiscales.layout` cost 4.1 ms on every request
before it was cached. `build_level` clears the memo, so a process that builds a
pyramid and then serves it does not keep a decision made before the levels existed.

`tilesize` participates in the selection because a 512 px tile needs half the ground
resolution of a 256 px one for the same footprint. That is what makes the viewer's
`tileSize: 512` + `zoomOffset: -1` land on exactly the level the 256 px configuration
would have picked — same bytes read, a quarter of the requests.

### Tile response cache

A repeated tile — same `z/x/y`, store version, bands, time, rescale and output format —
is served from memory rather than re-rendered (`api/tile_cache.py`). Measured on
`orto`: **139 ms → ~2 ms**.

| Piece | Why it is not just `hash(url)` |
|---|---|
| Canonical key | Query is parsed, so parameter *order* does not create a duplicate entry |
| Repeated values keep order | `sel=bands=RED&sel=bands=GRN` and the reverse are different images |
| Store version in the key | `optimise` rewrites `overviews/` in place; without it a rebuild serves stale tiles forever |
| Single-flight | A cold 1920×1080 viewport is ~35 concurrent misses of the same tile |
| `Cache-Control` + `ETag` | Lets the browser skip the request; `If-None-Match` gets a `304` |

Sized by **bytes**, not entries, so one store's large PNGs cannot evict another's:
512 MiB ≈ 3000 tiles ≈ 75 viewports at 113 KiB/tile.

```bash
curl -s localhost:8000/health/cache   # hits, misses, bytes, budget
```

### Change tiles (on-the-fly diff)

`GET /tiles/change/WebMercatorQuad/{z}/{x}/{y}.png` renders the difference between two
reads of (possibly) two stores as one 0/1 tile. Both sides are named with an `a_`/`b_`
prefix, so a store can be compared against **itself at another date**:

```bash
curl -s -D - -o /tmp/change.png \
  "localhost:8000/tiles/change/WebMercatorQuad/14/8289/6092.png\
?a_url=GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr&a_variable=data&a_sel=time=2023-01-01\
&b_url=GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr&b_variable=data&b_sel=time=2024-01-01\
&tilesize=512"
# X-Geoaicubes-Change-Comparable / X-Geoaicubes-Change-Changed report the pixel counts
```

In the viewer it is the **Change detection** panel on the focused side: pick a target
and the **Layer / Change** switch below it flips that pane between its own imagery and
the diff. The other pane keeps showing imagery throughout. The target is remembered
while toggled off, so flipping back does not ask for the date again.
The diff itself lives in `processing/change.py` (shared with the materialised D2.2
change map), the route in `api/change_tiles.py`.

| Decision | Reason |
|---|---|
| `1` changed / `0` same / transparent elsewhere | `0` is fully transparent so the basemap (or the other pane) reads through unchanged area |
| PNG only, `webp` → 400 | rio-tiler's WebP is lossy at q75 and would blend the 0/1 boundary into off-legend colours |
| One shared pyramid level for both sides | `overviews/L8` is 8 m in `cobertes` but 2 m in `orto`; levels are paired by *resolution*, not by name, or every class boundary reads as change |
| Background classes excluded | `0` is "No data / background" and the stores carry no `_FillValue`, so without this "newly mapped" is reported as "reclassified" |
| Cache key versions **every** `*_url` | a two-store tile must invalidate when *either* store is rebuilt, not just the first |
| Out-of-bounds → transparent 200 | the pair can have different extents; Leaflet shows a broken tile for anything else |

Cost: one change tile reads **two** windows, so a cold viewport is ~2× a normal one.
Warm it is ~2 ms, and a flat mask compresses to ~1–4 KiB.

Disable with `GEOAICUBES_TILE_CACHE__MB=0` or `GEOAICUBES_TILE_CACHE__ENABLED=false`.

**Viewer transport.** The map requests 512 px WebP at `zoomOffset: -1`, so the URL zoom
is one below the map zoom and the footprint is unchanged. Measured over a cold
1920×1080 viewport at map zoom 13 on `orto`:

| Configuration | Requests | Render | Payload |
|---|---:|---:|---:|
| 256 px PNG (Leaflet default) | 35 | 5343 ms | 4.13 MiB |
| **512 px WebP (shipped)** | 15 | **3217 ms** | **0.72 MiB** |
| 512 px PNG | 15 | 3560 ms | 6.99 MiB |

So: ~40 % less render time and **5.7× less traffic**. PNG at 512 px is the one
configuration to avoid — it costs more bytes than the 256 px path it replaces.

Categorical layers stay PNG: rio-tiler's WebP is lossy by default, so class
boundaries would blend into colours that are not on the legend.

Panning is deferred to `moveend` (`updateWhenIdle: true`), which stops a slow drag
from queuing several viewports of tiles that are discarded on arrival. Zoom still
fires immediately, and Leaflet aborts the superseded tiles itself
(`TileLayer._abortLoading`); the API does not cancel the work, it finishes and populates
the cache, so panning back is instant.

Building is bounded in memory: reads happen in 4096 px 2-D tiles, not whole dates.
A 0.25 m `orto` date is 37 GiB, and a row strip across its 128000-px width forces a
full shuffle per strip (measured 0.62 s each, ~50 min per store). Tiling brings that
to ~4 min at ~1 GiB peak.

Empty time steps are dropped while building (`s2` is shaped 240 with 22 real
acquisitions).

### GeoZarr metadata

Every built store also carries OGC GeoZarr convention attributes, written additively
alongside the `geoaicubes_*` keys:

```bash
uv run geoaicubes optimise geozarr --all          # or --store NAME
```

Three conventions are declared in `zarr_conventions`:

| Convention | Key | Content |
|---|---|---|
| `multiscales` | `multiscales.layout` | levels with `derived_from` and relative `transform.scale` |
| `proj` | `proj:code` | `EPSG:xxxx` |
| `spatial` | `spatial:transform`, `spatial:bbox` | absolute affine per level |

`spatial:transform` is the 6-element GDAL-ordered affine `[dx, 0, x0, 0, dy, y0]`.
The per-level absolute transform is the piece our first pyramid build got wrong, which
is why `optimise verify` asserts it.

Pinned to spec **v0.1** — classification *Pilot*: the schema URL carries a version tag
and v1 is expected before the end of 2026 with breaking changes possible, so re-pinning
is a metadata-only update. The convention is designed to be safely ignorable, so
non-GeoZarr readers (including `rio-tiler`) are unaffected; a test asserts this.

The tiler reads `multiscales.layout` when present — one metadata read carrying each
level's resolution, instead of opening every group — and falls back to directory
scanning for stores built before this existed.
