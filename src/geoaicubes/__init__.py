"""GeoAICubes package — shared processing core for notebooks, API, and CLI."""

from geoaicubes.io.cube import cube_target, list_cubes, load_cube

__version__ = "0.1.0"
__all__ = ["__version__", "cube_target", "list_cubes", "load_cube"]
