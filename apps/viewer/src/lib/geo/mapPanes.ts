import type L from 'leaflet'

/** Below Leaflet's default `tilePane` (z-index 200). */
export const BASEMAP_PANE = 'geoaicubes-basemap'

/** Above `tilePane` so API raster overlays stay visible when the basemap changes. */
export const CUBE_TILE_PANE = 'geoaicubes-cube-tiles'

/** Swipe compare: left layer (full). Clip is applied on {@link COMPARE_RIGHT_PANE}, not the tile layer. */
export const COMPARE_LEFT_PANE = 'geoaicubes-compare-left'

/** Swipe compare: right layer, clipped to the east of the divider. */
export const COMPARE_RIGHT_PANE = 'geoaicubes-compare-right'

export function initMapPanes(map: L.Map): void {
  if (!map.getPane(BASEMAP_PANE)) {
    const pane = map.createPane(BASEMAP_PANE)
    pane.style.zIndex = '199'
  }
  if (!map.getPane(CUBE_TILE_PANE)) {
    const pane = map.createPane(CUBE_TILE_PANE)
    pane.style.zIndex = '210'
  }
  if (!map.getPane(COMPARE_LEFT_PANE)) {
    const pane = map.createPane(COMPARE_LEFT_PANE)
    pane.style.zIndex = '211'
  }
  if (!map.getPane(COMPARE_RIGHT_PANE)) {
    const pane = map.createPane(COMPARE_RIGHT_PANE)
    pane.style.zIndex = '212'
  }
}