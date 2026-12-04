import type L from 'leaflet'

/** Below Leaflet's default `tilePane` (z-index 200). */
export const BASEMAP_PANE = 'geoaicubes-basemap'

/** Above `tilePane` so API raster overlays stay visible when the basemap changes. */
export const CUBE_TILE_PANE = 'geoaicubes-cube-tiles'

export function initMapPanes(map: L.Map): void {
  if (!map.getPane(BASEMAP_PANE)) {
    const pane = map.createPane(BASEMAP_PANE)
    pane.style.zIndex = '199'
  }
  if (!map.getPane(CUBE_TILE_PANE)) {
    const pane = map.createPane(CUBE_TILE_PANE)
    pane.style.zIndex = '210'
  }
}