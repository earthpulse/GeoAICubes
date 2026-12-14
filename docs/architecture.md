# Architecture and ownership

Start with the [component diagram](../README.md#how-the-components-fit-together).
A store ID is the Zarr directory name. Its location depends on the active storage
configuration. This lets the application use the same names on disk and S3.

| Change or inspect | Implementation | Boundary |
|---|---|---|
| Source-specific transforms | [demo](../src/geoaicubes/demo/) | ICGC names, class codes, annual stacks and example fields |
| Discovery and reads | [config](../src/geoaicubes/config.py), [io](../src/geoaicubes/io/) | Local path or S3 mapper, then Xarray |
| Derived products | [processing](../src/geoaicubes/processing/) | Shared feature extraction, predictions and change operations |
| Benchmarks | [perf](../src/geoaicubes/perf/) | Scenarios, readers, manifests, rows and aggregation |
| Web access | [API](../src/geoaicubes/api/) and [viewer](../apps/viewer/) | Inventory metadata and rendered tiles over HTTP |
| Discovery metadata | [STAC](../src/geoaicubes/stac/) | Static documents read by the API |
| Analytical workflows | [interop](../src/geoaicubes/interop/) | Subsets, STAC references and openEO results |
| Operator commands | [CLI](../src/geoaicubes/cli.py) | Entry points shared with [Make](../Makefile) |

## Following a map request

1. The browser requests the inventory. The API resolves the configured root
   and reads store metadata. A store can fail validation while the API is healthy.
2. The viewer combines a tile template with a date, bands and rendering options.
   The API selects a suitable overview for the zoom and returns a PNG.
3. The inventory cache avoids repeated metadata scans. The tile cache reuses
   rendered images. Inspect them separately when diagnosing slow requests.
4. Adding a local prediction requires an inventory refresh. Regenerate the
   static STAC catalogue separately if that product should also be discoverable there.

Preparation and training run outside the web service. A user browsing tiles
does not need the training environment or access to model weights.
