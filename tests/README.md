# Tests layout

| Path | Runner | Purpose |
|------|--------|---------|
| `tests/unit/` | `pytest` | Fast unit tests (open Zarr via `geoaicubes.io.inventory.open_dataset_for_tests`) |
| `tests/integration/` | `pytest` | API and stack integration (e.g. `TestClient`) |
| `tests/e2e/` | Manual browser check | User workflow (catalog, scenarios, browser) |

## pytest (CI and local)

```bash
make test     # integration + unit only
make check    # ruff + format check + make test
```

`pytest` does **not** collect under `tests/e2e/` (see `[tool.pytest.ini_options]` in `pyproject.toml`).

## User workflow (e2e)

```text
Terminal:  make up    # keep running
Browser:   follow e2e/scenarios/ui.md
```

Details: [`tests/e2e/README.md`](e2e/README.md)