"""GeoZarr + STAC interoperability with openEO (subset, export bridge, STAC helpers).

Process-specific graphs (e.g. Sentinel NDVI) belong in application or ``demo`` code.
Use :mod:`geoaicubes.interop.openeo` for generic ``load_stac`` / NetCDF bridge loading.
"""

from geoaicubes.interop.export import export_openeo_netcdf
from geoaicubes.interop.layout import MultibandLayout, resolve_multiband_layout
from geoaicubes.interop.stac import (
    item_overview_dataframe,
    load_item,
    materialize_item_with_asset_hrefs,
)
from geoaicubes.interop.subset import (
    CubeSubset,
    spatial_extent_to_wgs84,
    subset_dataset,
)

__all__ = [
    "CubeSubset",
    "MultibandLayout",
    "export_openeo_netcdf",
    "item_overview_dataframe",
    "load_item",
    "materialize_item_with_asset_hrefs",
    "resolve_multiband_layout",
    "spatial_extent_to_wgs84",
    "subset_dataset",
]
