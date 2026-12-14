# Land-cover classification

[Notebook 04](../notebooks/04_ai_demo.ipynb) contains the Random Forest
workflow, U-Net diagnostics and final conversion to map layers. If you have
predictions already, skip training and start with publication.

## Environment and inputs

Start in the root. Set up [Jupyter](setup.md) and confirm that the local tree
has both orthophoto years and land-cover dates. The notebook also opens
Sentinel-2 for inspection. Check that the last label slice is 2024 and the
first two orthophoto slices are 2024 and 2025 respectively.

```bash
uv sync --locked --extra notebooks
test -f .env || cp config/.env.example .env
uv pip install --python .venv/bin/python -r notebooks/requirements-unet.txt
source .venv/bin/activate
cd notebooks
mkdir -p artifacts checkpoints
uv pip freeze > artifacts/environment.txt
```

The segmentation package is an optional supplement outside the lockfile.
Skip its installation for RF only. Capture the resolved environment before
training. Use the activated Python directly to avoid resynchronising away
the supplement. Start Jupyter with `jupyter lab` in this directory.

## Training paths

| Choice | Random Forest | U-Net |
|---|---|---|
| Input per prediction unit | Four-band 4 × 4 orthophoto patch | 256 × 256 orthophoto patch for 64 × 64 labels |
| Sampling | Up to 10,000 pixels per class, grouped reads | Random training windows outside the validation region |
| Model | 200 trees | ResNet-18 encoder, focal loss, 42 output channels |
| Evaluation | 80/20 stratified split, five folds on training only, seed 42 | Fixed validation region and macro IoU ignoring background 0 |
| Persistent output | `artifacts/rf_landcover_orto_patch4.joblib` | `checkpoints/*.ckpt` and `lightning_logs/` |

For RF run exploration, RF data loading and RF training in order. Keep the
feature column order with the estimator. The notebook reads the full label
plane into RAM. Each inference worker may load several GB of model state.

For U-Net use [train.py](../notebooks/train.py) from `notebooks/`:

```bash
python train.py
```

This uses one GPU, mixed precision, 16 workers, batches of 64, 500 samples per
epoch and 20 epochs at a learning rate of 0.0003. The encoder defaults to
ImageNet weights, which may require a download. The best validation IoU
selects the checkpoint. The notebook overfit diagnostic disables checkpointing.
See [recorded metrics](reports/ai.md) for what can be compared.

## Inference on 2025

Use trusted model files only. Replace the checkpoint filename below with the
selected file. Without `--full`, the scripts default to limited work. Use
`--out-store` to keep exploratory writes separate from complete predictions.

```bash
python rf_inference.py --full
python unet_inference.py --full --checkpoint checkpoints/MODEL.ckpt
```

RF uses the saved feature order. U-Net supports `--device auto`, `cpu`, `cuda`
and `mps` for inference. Both default to orthophoto time index 1. Check dates
before processing a different tree.

## Publication

Place both complete stores in `notebooks/artifacts/`:

- `GeoDataCube_cobertes-rf-orto-2025.zarr`
- `GeoDataCube_cobertes-unet-orto-2025.zarr`

Run the notebook imports and final publication cell. Verify the configured
local root first. It writes the corresponding `cobertes-ai-rf` and
`cobertes-ai-unet` products there, adds categorical metadata and rebuilds
overviews. Preserve earlier outputs before replacing them. Refresh the
[inventory](api.md) and compare the two layers in the [viewer](viewer.md).
