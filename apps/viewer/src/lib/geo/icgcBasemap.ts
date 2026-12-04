import L from 'leaflet'
import { BASEMAP_PANE } from './mapPanes.ts'

/** ICGC Base Map WMTS (EPSG:3857 RESTful tiles). */
const WMTS_TEMPLATE =
  'https://geoserveis.icgc.cat/servei/catalunya/mapa-base/wmts/{style}/MON3857NW/{z}/{x}/{y}.png'

const ICGC_BASE_MAX_ZOOM = 20

const ICGC_ATTRIBUTION =
  'Catalunya © <a href="https://www.icgc.cat/" rel="noopener noreferrer">ICGC</a>'

function icgcOrthoLayer(style: 'orto' | 'orto-gris' | 'orto-hibrida'): L.TileLayer {
  return L.tileLayer(WMTS_TEMPLATE.replace('{style}', style), {
    pane: BASEMAP_PANE,
    maxZoom: ICGC_BASE_MAX_ZOOM,
    attribution: ICGC_ATTRIBUTION,
  })
}

/** Keys are labels shown in Leaflet's base-layer control. */
export function icgcBasemapLayers(): Record<string, L.TileLayer> {
  return {
    'Orthophoto (RGB)': icgcOrthoLayer('orto'),
    'Orthophoto (grayscale)': icgcOrthoLayer('orto-gris'),
    'Orthophoto (hybrid)': icgcOrthoLayer('orto-hibrida'),
  }
}

export const ICGC_DEFAULT_BASE_LAYER_LABEL = 'Orthophoto (RGB)'