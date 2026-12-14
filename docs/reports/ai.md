# Recorded land-cover metrics

These values describe one training workflow on 2024 labels. Use [training instructions](../ai.md) for a new run.

| Model | Evaluation | Metric | Value |
|---|---|---|---:|
| RF | Five training folds | Accuracy, mean ± standard deviation | 0.2107 ± 0.0014 |
| RF | Five training folds | Macro F1, mean ± standard deviation | 0.1907 ± 0.0021 |
| RF | Held-out pixels | Accuracy | 0.2125 |
| RF | Held-out pixels | Macro F1 | 0.1921 |
| U-Net | Spatial validation region | Macro IoU | 0.0986 |

RF values come from the saved training output before clearing notebook displays. U-Net is the recorded validation value for the selected checkpoint. Its weights and training log are stored separately. Verify the original run's `val_iou` before attributing this value to a checkpoint.

RF sampled pixels and U-Net validation windows have different spatial dependencies. Ranking the models requires a common independent test area, consistent masks and the same metric. These scores do not establish prediction accuracy on 2025 images.
