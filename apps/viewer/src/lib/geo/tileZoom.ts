import L from 'leaflet'
import type { InventoryExtent, ZarrStoreInventory } from '../types/inventory.ts'
import { extentToLatLngBounds } from './extent.ts'

/**
 * Output tile edge in pixels. Leaflet's default is 256; a 512 px tile covers the same
 * ground, so a 1920x1080 viewport needs ~10 requests instead of ~40.
 *
 * Measured on `orto` at z13 (identical bytes read either way, because the overview level
 * is chosen by ground resolution rather than by tile size):
 *   serial viewport, 40 x 256 px tiles ~2269 ms
 *   serial viewport, 10 x 512 px tiles  ~677 ms
 *
 * `zoomOffset: -1` keeps the *visible* zoom unchanged: Leaflet asks the API for tile
 * `z-1` at twice the pixels, which is the same ground footprint. The API halves its
 * level-selection target to match (`tile_group_for(..., tile_size=...)`), so the
 * overview served is the level the 256 px configuration would have picked.
 *
 * The functions below stay 256-based on purpose: they describe Leaflet's *map pixel*
 * space, which is fixed at `256 * 2^z` pixels regardless of tile size. Only the
 * transport (`TILE_PX` + `zoomOffset`) changes.
 */
export const TILE_PX = 512

/** Pixels per tile in the map's own coordinate space. */
const MAP_TILE_PX = 256

/**
 * Whether the requested output format is one this store renders acceptably.
 *
 * `webp` is ~5x smaller than PNG (36 KiB vs 184 KiB for a 512 px `orto` tile) but
 * rio-tiler encodes it lossy at quality 75 by default. That is fine for continuous data
 * and wrong for a class raster: adjacent classes blend into colours that are not on the
 * legend. Categorical layers therefore stay PNG, which is lossless and cheap on flat
 * imagery anyway.
 */
export function tileFormatForMode(mode: string): 'webp' | 'png' {
  return mode === 'categorical' ? 'png' : 'webp'
}

/** Ground resolution in m/px for one map pixel at *zoom* (Web Mercator). */
export function groundResolutionM(zoom: number, latitudeDeg: number): number {
  const scale = Math.cos((latitudeDeg * Math.PI) / 180)
  return (40075016.68557849 / (MAP_TILE_PX * 2 ** zoom)) * scale
}

/** Map zoom at which one map pixel is about as sharp as *pixelSizeM* (Web Mercator). */
export function zoomForPixelSizeM(pixelSizeM: number, latitudeDeg: number): number {
  const atZ0 = (40075016.68557849 / MAP_TILE_PX) * Math.cos((latitudeDeg * Math.PI) / 180)
  return Math.log2(atZ0 / pixelSizeM)
}

function finestPixelSizeM(store: ZarrStoreInventory): number | null {
  const fromPerf = store.performance?.pixel_size_m
  const px = fromPerf?.x ?? fromPerf?.y
  if (px != null && px > 0) {
    return px
  }
  const levels = store.levels ?? []
  if (!levels.length) {
    return null
  }
  const finest = Math.min(...levels.map((lv) => lv.resolution).filter((r) => r > 0))
  return Number.isFinite(finest) ? finest : null
}

function centerLat(extent: InventoryExtent | null | undefined): number {
  if (!extent) {
    return 41.75
  }
  const bb = extentToLatLngBounds(extent)
  if (!bb) {
    return 41.75
  }
  return (bb[0][0] + bb[1][0]) / 2
}

export interface CubeTileLayerOptions {
  maxNativeZoom?: number
  maxZoom: number
  bounds?: L.LatLngBounds
  tileSize: number
  /** -1 with `tileSize: TILE_PX`, so the URL zoom is one level below the map zoom. */
  zoomOffset: number
  updateWhenIdle: boolean
  keepBuffer: number
}

/**
 * Leaflet tile options so high zoom upscales native tiles instead of 404s past
 * coverage, and so a slow pan does not queue work that is thrown away.
 *
 * `updateWhenIdle: true` is the pan-throttling lever. By default Leaflet re-requests
 * tiles *during* the drag, so a 2-second pan enqueues several viewports of tiles, most of
 * which land after the user has moved on. Waiting for `moveend` issues one request set
 * for where they actually stopped. Zooming still fires immediately
 * (`updateWhenZooming` stays at its default), which is what makes a zoom feel responsive
 * - and Leaflet aborts the superseded tiles when it does.
 */
export function cubeTileLayerOptions(store: ZarrStoreInventory): CubeTileLayerOptions {
  const base = {
    maxZoom: 21,
    tileSize: TILE_PX,
    zoomOffset: -1,
    updateWhenIdle: true,
    keepBuffer: 2,
  }
  const lat = centerLat(store.extent)
  const px = finestPixelSizeM(store)
  if (px == null) {
    return base
  }
  // Map zoom at which native resolution is reached. Leaflet clamps the *tile* zoom to
  // this and then applies zoomOffset, so the URL zoom stops one below it - which is
  // exactly native resolution for a 512 px tile. No upsampling, no 404s.
  const native = Math.round(zoomForPixelSizeM(px, lat))
  const maxNativeZoom = Math.max(10, Math.min(native, 20))
  const bounds =
    store.extent != null ? latLngBoundsFromExtent(store.extent) ?? undefined : undefined
  return { ...base, maxNativeZoom, bounds }
}

function latLngBoundsFromExtent(extent: InventoryExtent): L.LatLngBounds | null {
  const ll = extentToLatLngBounds(extent)
  if (!ll) {
    return null
  }
  return L.latLngBounds(ll[0], ll[1])
}
