# Data products and preparation

Place source directories directly under `data/GEODATACUBE_ZARR_openEO/`.
Keep the source read-only. The original profiles cover six stores. The full
builder also reads the 2023 land-cover map, giving seven input paths.

| Family | Input directories | Output under `data/updated/` |
|---|---|---|
| Orthophoto | `Geodatacube_orto2024.zarr`, `Geodatacube_orto2025.zarr` | `Geodatacube_orto_2024_2025.zarr` |
| Sentinel-2 | `Geodatacube_S22024_2025.zarr` | `Geodatacube_S22024_2025.zarr` |
| nDSM | `Geodatacube_nDSM2024.zarr`, `Geodatacube_nDSM2025.zarr` | `Geodatacube_nDSM_2024_2025.zarr` |
| Land cover | `GeoDataCube_cobertes-sol-v1r0-2023.zarr`, `cobertes-sol-v1r0-2024_openEO.zarr` | `GeoDataCube_cobertes-sol-v1r0-2023_2024.zarr` |

## Build and inspect

1. Inspect [source profiles](../notebooks/00_data_inventory.ipynb).
   Check extent, resolution, valid time coordinates, fill values and inner chunks.
2. Follow the [build commands](../scripts/README.md) with a fresh destination.
3. Run [verification](../notebooks/01_data_preparation.ipynb). Expect two annual
   slices for orthophoto, heights and land cover. Sentinel-2 uses named
   `bands` including B04 and B08. Orthophoto order is RED, GRN, BLU, NIR.
4. Build [overviews](reproducibility.md#prepare-a-viewer-tree) in `data/optimised/`.
   Keep the same IDs in both trees and on the corresponding S3 prefixes.

## Interpret with care

- Orthophoto, heights and labels use EPSG:25831. Sentinel-2 uses EPSG:32631.
  Align grids before cross-product arithmetic. Use nearest-neighbour sampling
  for class codes. A code of 0 is background in the land-cover workflow.
- Inspect actual valid timestamps before counting observations. A historical
  Sentinel profile includes padded time positions. Check the latest prepared
  data rather than assuming every storage position represents an acquisition.
- A historical repair filled a damaged 2025 orthophoto shard with zeros.
  Inspect `geoaicubes_damaged_shards` and exclude affected pixels. See the
  [recorded bounds](../notebooks/REPORT_UPDATED.md#orto-merge-caveats).
- The [historical profiles](reports/README.md) include earlier layouts.
  In particular the archived land-cover JSON has no time axis. Confirm the
  two-date merge before selecting training labels.
