# Operational scripts

Run from the root after [setup](../docs/setup.md). Check [input names](../docs/data.md)
and reserve a clean output directory. The builder writes complete Zarr stores.

```bash
.venv/bin/python scripts/build_data_updates.py --source data/GEODATACUBE_ZARR_openEO --output data/updated --log-file logs/build_data_updates.log
```

Use `--only sentinel` for one family or `--skip-orto` to defer the largest
merge. Resolve checksum failures from an intact source when possible.
Only use `--allow-damaged-chunks` for a deliberate repair. It can replace
unreadable data with fill values. Record the affected area and inspect the
[outputs](../notebooks/01_data_preparation.ipynb) before building overviews.

| Tool | Purpose |
|---|---|
| `check-ports.sh` | Check for conflicting local listeners |
| `check-cloud-env.sh` | Validate remote-bucket credentials before cloud compose overlay |
| `check-stack.sh` | Inspect containers and reachability via `make check-stack` |
| `bench_workers.py` | Start local servers and measure tile requests at different worker counts |

See [deployment](../docs/deployment.md) for the default stack (`make up-d` / `make down`).
