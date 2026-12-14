# Learn GeoAICubes

Follow [setup](../docs/setup.md) and open each notebook with a fresh kernel
working in `notebooks/`. Run shell commands from the repository root unless
the guide explicitly changes directory. Each notebook starts from files on disk.
There is no shared kernel state to preserve.

| Tutorial | Required inputs | What you will produce |
|---|---|---|
| [00 · Inventory](00_data_inventory.ipynb) | Original stores and interactive map | Profile JSON, footprints and previews |
| [01 · Preparation](01_data_preparation.ipynb) | Four normalised stores built by the [preparation script](../scripts/README.md) | Updated profile JSON and visual checks |
| [02 · Python access](02_data_access.ipynb) | Prepared Sentinel-2 and land cover | RGB, NDVI and a legend lookup |
| [03 · Performance](03_performance.ipynb) | Both local trees, optional S3 credentials | Interactive timing tables |
| [04 · Land cover](04_ai_demo.ipynb) | Orthophotos, labels, Sentinel-2 for inspection, [ML environment](../docs/ai.md) | RF model, training diagnostics and prediction layers |
| [05 · Interoperability](05_interoperability.ipynb) | Local Sentinel-2 and catalogue, optional CDSE login | NDVI graph and comparisons |

**First visit with prepared data:** start at 02. For a read-only tour without
data, open the [recorded evidence](../docs/reports/README.md).
For repeatable timings use the [CLI experiment recipes](../docs/reproducibility.md).

## Before running cells

- 00 pauses for manual map selections. Choose small extents to bound memory.
- 00 and 01 refresh tracked profiles. Review diffs for local paths before sharing.
- 03 reads S3 when `config/.env` exists. Set `HAS_CLOUD = False` in setup for a local session.
- 04 contains optional GPU work and writes. You can skip the U-Net sections for RF.
  For saved weights run inference externally and jump to the output cells after imports.
- 05 writes under `reports/`. Export the CDSE flag before starting Jupyter if needed.

## Supporting files

`utils.py` handles notebook plots and inventory helpers. `data_updates.py`
exposes the shared preparation functions. `interop_openeo_helpers.py` connects the
portable workflow to notebook plots. The local `src/` contains the Lightning data
module, segmentation module and patch selection helpers for `train.py` and
`unet_inference.py`. The installable library is [geoaicubes](../src/geoaicubes/).
