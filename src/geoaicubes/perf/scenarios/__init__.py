"""Scenario registry and store profiles (scenario ids follow the D1.3 review)."""

from __future__ import annotations

from dataclasses import dataclass

from geoaicubes.perf.manifest import S2_RED, Window


@dataclass(frozen=True)
class StoreProfile:
    """How one demo store is addressed.

    Dims differ per store and are not uniform:
        orto      (time, bands, y, x)
        s2        (time, bands, y, x)
        ndsm      (time, y, x)      -> no band dimension
        cobertes  (y, x)            -> no time or band dimension

    ``single`` reads (I1) must pin every non-spatial dimension, otherwise a
    "single window" silently returns all dates or all bands and the measured
    bytes are meaningless.
    """

    name: str
    store_key: str
    grid: str
    band_dim: str | None
    time_dim: str | None = "time"
    single_band: int = 0
    rgb_bands: tuple[int, ...] = (0, 1, 2)

    @property
    def has_rgb(self) -> bool:
        return self.band_dim is not None

    @property
    def has_time(self) -> bool:
        return self.time_dim is not None


PROFILES: dict[str, StoreProfile] = {
    "orto": StoreProfile("orto", "orto", "orto", "bands"),
    "s2": StoreProfile("s2", "sentinel", "s2", "bands", single_band=S2_RED),
    "ndsm": StoreProfile("ndsm", "ndsm", "grid1m", None),
    "cobertes": StoreProfile("cobertes", "cobertes", "grid1m", None, time_dim=None),
}


def i1_indexers(
    profile: StoreProfile,
    window: Window,
    mode: str,
    *,
    time_index: int = 0,
) -> dict[str, object]:
    """Indexers for one I1 window in *mode* (``single`` or ``rgb``).

    Every non-spatial dimension is pinned: one date, and either one band
    (``single``) or the RGB group. Stores without a band dimension ignore the
    mode; callers must not present their single-band raster as RGB.
    """
    indexers: dict[str, object] = dict(window.indexers)
    if profile.has_time and profile.time_dim is not None:
        indexers[profile.time_dim] = time_index
    if profile.band_dim is None:
        return indexers
    if mode == "single":
        indexers[profile.band_dim] = profile.single_band
    elif mode == "rgb":
        indexers[profile.band_dim] = slice(0, len(profile.rgb_bands))
    else:
        raise ValueError(f"Unknown I1 mode: {mode!r}")
    return indexers


def i1_modes(profile: StoreProfile) -> tuple[str, ...]:
    return ("single", "rgb") if profile.has_rgb else ("single",)
