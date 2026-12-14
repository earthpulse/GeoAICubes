# Read a cube from Python

With [storage configured](setup.md), run this from the root or a notebook kernel.

```python
from geoaicubes import list_cubes, load_cube

name = "Geodatacube_S22024_2025.zarr"
if name not in list_cubes():
    raise FileNotFoundError(name)
with load_cube(name, chunks={}) as ds:
    print(ds.sizes, ds.bands.values)
    window = ds["data"].isel(y=slice(512, 768), x=slice(512, 768))
    pair = window.sel(time="2024-06-01", bands=["B04", "B08"]).astype("float32").load()

red, nir = pair.sel(bands="B04"), pair.sel(bands="B08")
ndvi = (nir - red) / (nir + red).where(nir + red != 0)
print(float(ndvi.mean(skipna=True)))
```

Use `isel` for positions and `sel` for coordinate labels. For a bounding box in the cube CRS inspect axis order first. On descending northings use `y=slice(north, south)`. Inspect nodata and quality flags before interpreting means.

| Choice | Consequence |
|---|---|
| `chunks=None` | Xarray backend indexing without Dask. Useful for small windows. |
| `chunks={}` | Dask uses backend-preferred chunks. Subset before computing. |
| `access=StoreAccess.filesystem("data/updated")` | Explicit local tree, independent of discovery mode |
| `mode="s3"` | Read the configured bucket and prefix with the same ID |

Import `StoreAccess` from `geoaicubes.config`. Pass the same access object to listing and opening. Leave `consolidated=True` for prepared stores. Load results inside the context manager to keep them available afterwards. [Continue with RGB, categorical metadata and overviews](../notebooks/02_data_access.ipynb).
