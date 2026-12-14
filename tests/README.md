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

## Interpreting a check

Record the revision, storage mode and which integration tests were skipped.
Unit checks alone cannot confirm the presence of real stores. Use the
[viewer walkthrough](e2e/scenarios/ui.md) with the intended data to check
the selected dates and zoom levels. For experiment outputs review
[manifest and coverage checks](../docs/reproducibility.md#check-selections-and-coverage).
