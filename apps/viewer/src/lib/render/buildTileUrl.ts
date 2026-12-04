import type {
  LayerRenderState,
  RenderCapability,
  RenderMode,
  ZarrStoreInventory,
} from '../types/inventory.ts'
import { timeDimNameFromCap, timeLabelAtIndex } from './timeSelection.ts'

const BAND_DIMS = new Set(['band', 'bands', 'wavelength'])
const KEEP_PARAMS = new Set(['url', 'variable', 'coord_crs', 'auto_level'])
const S2_RGB_BANDS = ['B04', 'B03', 'B02'] as const
const ORTHO_RGB = ['RED', 'GRN', 'BLU'] as const

export function defaultRgbBandSelection(labels: string[]): string[] {
  const labelSet = new Set(labels)
  const s2 = S2_RGB_BANDS.filter((b) => labelSet.has(b))
  if (s2.length === 3) {
    return [...s2]
  }
  const upper = new Map(labels.map((lab) => [lab.toUpperCase(), lab]))
  const ortho = ORTHO_RGB.map((name) => upper.get(name)).filter(Boolean)
  if (ortho.length === 3) {
    return ortho as string[]
  }
  return labels.slice(0, Math.min(3, labels.length))
}

function rescaleForBandLabels(
  cap: RenderCapability,
  bandDimName: string,
  bandSelection: string[],
  dtype: string,
): [number, number][] {
  const defaultLabels = cap.defaults.sel[bandDimName] ?? []
  const labelToRescale = new Map<string, [number, number]>()
  defaultLabels.forEach((lab, i) => {
    const pair = cap.defaults.rescale[i]
    if (pair) {
      labelToRescale.set(lab, pair)
    }
  })
  const count = Math.min(3, bandSelection.length)
  return Array.from({ length: count }, (_, i) => {
    const lab = bandSelection[i]
    if (lab && labelToRescale.has(lab)) {
      return labelToRescale.get(lab)!
    }
    const fallback = cap.defaults.rescale[i] ?? cap.defaults.rescale[0]
    if (fallback) {
      return fallback
    }
    return defaultRescale(dtype, 1)[0]
  })
}

function parseQuery(template: string): Map<string, string[]> {
  const out = new Map<string, string[]>()
  const qIndex = template.indexOf('?')
  if (qIndex === -1) {
    return out
  }
  const query = template.slice(qIndex + 1)
  for (const part of query.split('&')) {
    if (!part) {
      continue
    }
    const eq = part.indexOf('=')
    if (eq === -1) {
      continue
    }
    const key = decodeURIComponent(part.slice(0, eq))
    const value = decodeURIComponent(part.slice(eq + 1))
    const list = out.get(key) ?? []
    list.push(value)
    out.set(key, list)
  }
  return out
}

function defaultRescale(dtype: string, count: number): [number, number][] {
  const n = dtype.toLowerCase()
  let pair: [number, number]
  if (n === 'uint8' || n === 'int8' || (n.startsWith('uint') && !n.includes('16'))) {
    pair = [0, 255]
  } else if (n.includes('16')) {
    pair = [0, 65535]
  } else {
    pair = [0, 3000]
  }
  return Array.from({ length: count }, () => pair)
}

function bandDimName(cap: RenderCapability): string | null {
  const found = cap.extra_dims.find((d) => BAND_DIMS.has(d.name))
  return found?.name ?? null
}

function appendVisParams(
  pairs: [string, string][],
  cap: RenderCapability,
  state: LayerRenderState,
  timeLabel: string | null,
  variable: string,
  store: ZarrStoreInventory,
) {
  for (const pair of visualizationPairs(cap, state, timeLabel, variable, store)) {
    pairs.push(pair)
  }
}

/**
 * Query pairs that define *what a tile looks like* for one layer view.
 *
 * Split out of {@link appendVisParams} so a change tile can describe both of its
 * sides with the same rule the ordinary layer uses. Two hand-written band/time
 * builders would eventually disagree, and the disagreement would show up as
 * "change" that is really a band-selection artefact.
 */
export function visualizationPairs(
  cap: RenderCapability,
  state: LayerRenderState,
  timeLabel: string | null,
  variable: string,
  store: ZarrStoreInventory,
): [string, string][] {
  const pairs: [string, string][] = []
  const defaults = cap.defaults
  const mode: RenderMode = state.mode
  const sel: Record<string, string[]> = { ...defaults.sel }

  const tDim = timeDimNameFromCap(cap)
  if (timeLabel && tDim) {
    sel[tDim] = [timeLabel]
  }

  const bDim = state.bandDim ?? bandDimName(cap)
  if (bDim && state.bandSelection.length > 0) {
    sel[bDim] =
      mode === 'single' ? [state.bandSelection[0]] : state.bandSelection.slice(0, 3)
  }

  for (const dim of Object.keys(sel)) {
    for (const value of sel[dim]) {
      pairs.push(['sel', `${dim}=${value}`])
    }
  }

  const varRow = store.variables.find((v) => v.name === variable)
  const dtype = varRow?.dtype ?? 'float32'

  if (mode === 'rgb' && bDim) {
    const picks = state.bandSelection.slice(0, 3)
    const count = picks.length || sel[bDim]?.length || 3
    for (let i = 1; i <= count; i += 1) {
      pairs.push(['bidx', String(i)])
    }
    const rescale = rescaleForBandLabels(cap, bDim, picks.length ? picks : sel[bDim] ?? [], dtype)
    for (const [lo, hi] of rescale) {
      pairs.push(['rescale', `${lo},${hi}`])
    }
    return pairs
  }

  if (mode === 'categorical') {
    if (defaults.colormap) {
      pairs.push(['colormap', JSON.stringify(defaults.colormap)])
    } else if (defaults.colormap_name) {
      pairs.push(['colormap_name', defaults.colormap_name])
    } else {
      const [lo, hi] = defaults.rescale[0] ?? [0, 255]
      pairs.push(['rescale', `${lo},${hi}`])
    }
    return pairs
  }

  const [lo, hi] = defaults.rescale[0] ?? [0, 3000]
  pairs.push(['rescale', `${lo},${hi}`])
  return pairs
}

export function initialRenderState(cap: RenderCapability): LayerRenderState {
  const bandDim = cap.extra_dims.find((d) => BAND_DIMS.has(d.name))
  const mode = cap.defaults.mode
  let bandSelection: string[] = []
  if (bandDim) {
    const fromSel = cap.defaults.sel[bandDim.name]
    if (fromSel?.length) {
      bandSelection = mode === 'single' ? [fromSel[0]] : fromSel.slice(0, 3)
    } else if (bandDim.labels.length) {
      bandSelection =
        mode === 'single'
          ? [bandDim.labels[0]]
          : defaultRgbBandSelection(bandDim.labels)
    }
  }
  return {
    mode,
    bandDim: bandDim?.name ?? null,
    bandSelection,
  }
}

export function buildTileUrlFromTemplate(
  template: string,
  cap: RenderCapability | undefined,
  state: LayerRenderState | undefined,
  store: ZarrStoreInventory,
  variable: string,
  timeIndex: number,
  tilesize?: number,
): string {  const withExt = templateExtension(template, cap, state)
  if (!cap || !state) {
    return withExt
  }

  const qIndex = withExt.indexOf('?')
  const path = qIndex === -1 ? withExt : withExt.slice(0, qIndex)
  const parsed = parseQuery(withExt)

  const pairs: [string, string][] = []

  for (const key of KEEP_PARAMS) {
    const values = parsed.get(key)
    if (values) {
      for (const v of values) {
        pairs.push([key, v])
      }
    }
  }

  const timeLabel = timeLabelAtIndex(store, cap, timeIndex)

  appendVisParams(pairs, cap, state, timeLabel, variable, store)

  // 512 px output. The server also uses this to halve its level-selection target, so
  // a 512 px tile at z-1 resolves to the same overview a 256 px tile at z would.
  if (tilesize && tilesize !== 256) {
    pairs.push(['tilesize', String(tilesize)])
  }

  const query = pairs
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join('&')
  return `${path}?${query}`
}

/**
 * Swap the template's image extension for the one matching the render mode.
 *
 * Colormapped class rasters stay PNG: rio-tiler's WebP is lossy by default, so class
 * boundaries would blend into colours that are not on the legend.
 */
export function templateExtension(
  template: string,
  cap: RenderCapability | undefined,
  state: LayerRenderState | undefined,
): string {
  const qIndex = template.indexOf('?')
  const path = qIndex === -1 ? template : template.slice(0, qIndex)
  const query = qIndex === -1 ? '' : template.slice(qIndex)
  const want = state?.mode === 'categorical' ? 'png' : 'webp'
  const swapped = path.replace(/\.(png|webp|jpe?g)$/i, `.${want}`)
  return `${swapped}${query}`
}