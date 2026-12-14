# HTTP API

Start a [local or cloud stack](deployment.md). The default base address is
`http://localhost:8000`. Use [interactive API docs](http://localhost:8000/docs)
for parameter schemas and example requests.

```bash
base=http://localhost:8000
curl -fsS "$base/health"
curl -fsS "$base/api/v1/inventory/zarr"
curl -fsS "$base/api/v1/stac/collections"
curl -fsS "$base/health/cache"
```

A successful health check establishes reachability. Inspect each store's status,
time coordinates, available bands and tile URL template separately. If a store
is missing, check the root visible **inside** the container. After a rebuild,
request `/api/v1/inventory/zarr?refresh=true` to refresh metadata.

For a reproducible tile request select a layer in the [viewer](viewer.md),
open the browser network panel and copy the PNG request including its query
parameters. Save the store ID, date index, band order, zoom and tile coordinates.
Use the inventory template when automating this request. A host path may differ
from the path available to the API.

- `/tiles/zarr/tiles/WebMercatorQuad/{z}/{x}/{y}.png` renders a single layer.
- `/tiles/change/WebMercatorQuad/{z}/{x}/{y}.png` compares two selections.
  Inspect the comparable and changed pixel counts in the response headers.
- [Rendering options and example requests](optimisation.md#change-tiles-on-the-fly-diff)
  cover shared resolution, caching and transparent pixels.
- [STAC routes](interoperability.md) expose versioned metadata independently of live inventory.
