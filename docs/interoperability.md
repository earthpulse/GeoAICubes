# STAC and openEO

## STAC catalog (`catalog/`) and STAC API (`/api/v1/stac`)

Two artefacts from one metadata source:

| | What it is | Where |
|---|---|---|
| **Static catalog** | A tree of JSON documents. Any host serves it; publishable to S3/EOTDL. | `catalog/` (committed) |
| **STAC API** | A *service* over those same files: Landing Page, conformance, collections, items. | `GET /api/v1/stac` |

The API is a view, not a second catalog — it reads the committed files, so the two
cannot drift. It implements **Core + Collections**, matching the
[EOTDL STAC API](https://api.eotdl.com/stac):

```
GET /api/v1/stac                                    Landing Page (conformsTo + links)
GET /api/v1/stac/conformance                        conformsTo
GET /api/v1/stac/api                                OpenAPI (service-desc)
GET /api/v1/stac/api.html                           Swagger UI (service-doc)
GET /api/v1/stac/collections                        collections
GET /api/v1/stac/collections/{cid}                  one collection
GET /api/v1/stac/collections/{cid}/items            FeatureCollection
GET /api/v1/stac/collections/{cid}/items/{itemId}   one Item (GeoJSON)
GET /api/v1/stac/catalog.json                       the static documents, unchanged
```

A bare `/api/v1/stac/` returns the Landing Page, not a 404 — that root URI is a
resource in STAC API, and its `conformsTo` is how a client knows what it may ask for.

`GEOAICUBES_STAC__API=false` disables the API layer and serves the files only.

Item Search is deliberately **not** declared: it would oblige a `/search` endpoint and
switch STAC Browser into search mode, which has nothing to filter here.

```bash
make stac-build         # uv run geoaicubes stac build
make stac-validate      # stac-valid over every document
make stac-validate-api  # official conformance suite (API must be running)
make stac-inspect STORE=data/optimised/Geodatacube_orto_2024_2025.zarr
```

**The generator is not tied to these four stores.** It reads what a store can prove
and takes only the rest as input, so a new cube is a rebuild, not a code change:

| Read from the Zarr store | Supplied, because a store cannot know it |
|---|---|
| CRS (`spatial_ref`, `proj:code`, WKT) | `title`, `description` |
| Extent, shape, pixel size | `license` |
| Pyramid levels (`multiscales.layout`) | `datetime` **only when there is no time axis** |
| Dimensions and coordinate labels | `classes` legend for a categorical raster |
| Band labels, `p2`/`p98` stretch (`geoaicubes stats`) | `rgb_bands` if common names are ambiguous |
| Nodata (`_FillValue`) | `nodata` override if metadata disagrees with the data |
| Datetime range (from `time`) | `platform`, `instrument`, `provenance` |

`stac build` prompts for the gaps when run interactively and accepts every one as a
flag otherwise (`--store`, `--base-url`, `--no-interactive`). Library callers get the
same thing: `geoaicubes.stac.build_catalog_tree(CatalogSpec, [StoreSpec, ...], out)`.

Run `stac inspect <store>` to see, before writing anything, whether a cube is fully
describable and which parameters you still need to supply.

**STAC Browser.** Point it at either the Landing Page (API) or the static root:

```bash
# API: enables conformance-aware behaviour
SB_catalogUrl="http://localhost:8000/api/v1/stac" npm start

# Static catalog (if the API layer is disabled or hosted elsewhere)
SB_catalogUrl="http://localhost:8000/api/v1/stac/catalog.json" npm start
```

The hosted instance works too — `https://planetlabs.github.io` is in the default
`GEOAICUBES_CORS_ORIGINS`, and `make api` sources `config/.env.example`.

### URLs: relative by default, so the artefact is portable

The committed catalog contains **no host**. Document links are relative
(`items/x.json`, `catalog.json`), so the same files are correct on localhost, staging
and the public deployment with no rebuild. `stac-js` resolves them against each
document's own URL, and STAC Browser derives `catalogUrl` from the root link.

Two exceptions, both deliberate:

| Link | Form | Why |
|---|---|---|
| `xyz` (web map) | `/tiles/zarr/tiles/...?url=<store id>` | `StacLayer` uses it **as written**, never absolutised. The tiler resolves the store id server-side, so the template is host-independent and does not leak where bytes live. |
| `assets[].href` | `/data/<store>/` or `s3://...` | A Zarr store is a directory, not a file, so it has no honest relative form. |

To serve the `assets` hrefs over HTTP, the API mounts the Zarr tree read-only at
`/data` when `GEOAICUBES_STAC__SERVE_DATA=true`. Without that, assets fall back to the
`GEOAICUBES_S3__*` bucket URI (which is what you want once the cubes are on EOTDL).

If the catalog is served from a **different origin** than the API (a CDN, an S3 static
site, or STAC Browser on another host), set `GEOAICUBES_STAC__BASE_URL` to that origin
and every link becomes absolute:

```bash
GEOAICUBES_STAC__BASE_URL=https://cubes.example.org make stac-build
# -> https://cubes.example.org/api/v1/stac/items/....json
#    https://cubes.example.org/tiles/zarr/tiles/{z}/{x}/{y}.png?url=...
```

The browser origin must be listed in `GEOAICUBES_CORS_ORIGINS`, since tiles are fetched
from the browser.

GeoDataCubes source: https://datacloud.icgc.cat/datacloud/geodatacubes/

## Repeat the Sentinel-2 analysis

Open [notebook 05](../notebooks/05_interoperability.ipynb) from a fresh kernel.
The resolver checks the prepared Sentinel-2 store first, then the original
directory. Prefer the prepared store with named bands. Inspect the selected
path and the Item before running the graph.

1. Select Field1 and the June 2024 interval. The local workflow tries the
   Zarr Item and can materialise a small NetCDF subset for compatible readers.
   Record which path actually succeeded.
2. Calculate NDVI from B08 and B04, then reduce over time. Check local results
   against Xarray for the same bounds and valid pixels. Inspect the graph
   and generated files under `notebooks/reports/`.
3. For an optional remote comparison, launch Jupyter from the root with
   `GEOAICUBES_INTEROP__RUN_CDSE=1 .venv/bin/jupyter lab notebooks`.
   Authenticate through OIDC. A disabled or failed remote step provides no
   remote measurement.
4. Compare the same interval on CDSE Sentinel-2 L2A. A mean of individual
   scene indices can differ from an index on a monthly composite. Cropping
   arrays to common dimensions does not align their grids. Reproject and
   match masks before drawing quantitative conclusions.

Running a remote graph against the CDSE collection does not publish the
local stores. External publication requires accessible assets, correct links,
agreed usage terms and a separate access check.
