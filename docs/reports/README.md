# Recorded results

These snapshots can be read without opening a cube. Use the paired comparison for layout decisions and the [experiment recipes](../reproducibility.md) for new runs.

| Question | Evidence | Interpretation |
|---|---|---|
| What arrived? | [Original inventory](../../notebooks/REPORT.md) and [profiles](../../notebooks/reports/) | Source metadata and single read probes |
| What changed? | [Preparation notes](../../notebooks/REPORT_UPDATED.md) and [profiles](../../notebooks/reports_updated/) | Historical snapshot, including repair bounds |
| How are fields defined? | [Profile schema](../../notebooks/zarr_perf_inventory_report.md) | Physical chunks, logical shape and window sizes |
| What was the starting point? | [Baseline study](../performance-report.md) and [aggregated rows](../../notebooks/REPORT_PERF.md) | Initial bottlenecks before building overviews |
| Which layouts were built? | [Construction record](../optimised-zarr-build-report.md) | Arrays, metadata, compression and disk usage |
| How did reads change? | [Paired comparison](../performance-optimised-report.md) | Matched local and S3 results and missing cases |
| Which NDVI graph ran? | [Local graph](../../notebooks/reports/interop_local_ndvi_graph.json), [CDSE graph](../../notebooks/reports/interop_cdse_ndvi_graph.json) and [raster](../../notebooks/reports/interop_cdse_ndvi.tif) | Compare the processing steps and input products separately |
| How did the classifiers perform? | [RF and U-Net metrics](ai.md) | Different evaluation splits and metrics |

Profiles and generated tables stay next to the notebooks that consume or refresh them. Raw benchmark directories, weights and checkpoints are separate. Keep single inventory timings separate from repeated benchmark samples.
