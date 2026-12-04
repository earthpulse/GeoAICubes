import type { ZarrInventoryList, MapLayer, ZarrStoreInventory } from '../types/inventory.ts'
import {
  buildTileUrlFromTemplate,
  templateExtension,
  visualizationPairs,
} from '../render/buildTileUrl.ts'
import { timeDimNameFromCap, timeLabelAtIndex } from '../render/timeSelection.ts'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status?: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export function normalizeApiBase(raw: string | undefined): string {
  return (raw || 'http://localhost:8000').replace(/\/$/, '')
}

/**
 * Fetch with a timeout, so a black-holed API fails visibly instead of hanging.
 *
 * Without this the viewer's startup awaits `fetch` forever when the host forwards the
 * port but nothing answers (or the API is still creating the stack), and the UI shows
 * a permanent "Health…" badge with no error - which is indistinguishable from a slow
 * inventory scan. 15 s is well above a cold `/health` (~1.5 s including app creation)
 * and well below a user's patience.
 */
const DEFAULT_TIMEOUT_MS = 15_000

export async function fetchJson<T>(
  url: string,
  timeoutMs: number = DEFAULT_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const res = await fetch(url, { signal: controller.signal })
    if (!res.ok) {
      throw new ApiError(`${res.status} ${res.statusText}`, res.status)
    }
    return (await res.json()) as T
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') {
      throw new ApiError(`timed out after ${timeoutMs} ms`, 0)
    }
    throw e
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchHealth(apiBase: string): Promise<unknown> {
  return fetchJson<unknown>(`${apiBase}/health`)
}

export async function fetchInventory(apiBase: string): Promise<ZarrInventoryList> {
  // Longer than /health: this opens every Zarr store to read its metadata.
  return fetchJson<ZarrInventoryList>(`${apiBase}/api/v1/inventory/zarr`, 120_000)
}

export async function fetchStore(
  apiBase: string,
  storeId: string,
): Promise<ZarrStoreInventory> {
  // Detail includes read probes when called with probe_reads, so allow longer.
  return fetchJson<ZarrStoreInventory>(
    `${apiBase}/api/v1/inventory/zarr/${encodeURIComponent(storeId)}`,
    60_000,
  )
}

/** Resolve inventory tile path template against API origin (no double slashes). */
export function resolveTileTemplate(apiBase: string, template: string): string {
  if (/^https?:\/\//i.test(template)) {
    return template
  }
  const path = template.startsWith('/') ? template : `/${template}`
  return `${apiBase}${path}`
}

/**
 * Apply optional time selection via `sel=time=` (TiTiler contract).
 * Replaces an existing `sel=time=…` in the query when present.
 */
export function withTimeSelection(
  resolvedUrl: string,
  timeLabel: string | null,
  timeDim: string = 'time',
): string {
  if (!timeLabel) {
    return resolvedUrl
  }
  const prefix = `sel=${timeDim}=`
  const qIndex = resolvedUrl.indexOf('?')
  if (qIndex === -1) {
    return `${resolvedUrl}?${prefix}${encodeURIComponent(timeLabel)}`
  }
  const base = resolvedUrl.slice(0, qIndex)
  const query = resolvedUrl.slice(qIndex + 1)
  const parts = query.split('&').filter((p) => p && !p.startsWith(prefix) && !p.startsWith('sel=time='))
  parts.push(`${prefix}${encodeURIComponent(timeLabel)}`)
  return `${base}?${parts.join('&')}`
}

export function tileUrlForLayer(
  apiBase: string,
  layer: MapLayer,
  tilesize?: number,
): string {
  const cap = layer.store.render_capabilities?.[layer.variable]
  if (!cap) {
    // No capability means the template's own query is the contract; still honour the
    // output format so a categorical layer stays lossless PNG.
    let url = resolveTileTemplate(
      apiBase,
      templateExtension(layer.tileUrlTemplate, cap, layer.renderState),
    )
    const lab = timeLabelAtIndex(layer.store, cap, layer.timeIndex)
    const tDim = cap ? timeDimNameFromCap(cap) : 'time'
    if (lab) {
      url = withTimeSelection(url, lab, tDim ?? 'time')
    }
    return url
  }
  return resolveTileTemplate(
    apiBase,
    buildTileUrlFromTemplate(
      layer.tileUrlTemplate,
      cap,
      layer.renderState,
      layer.store,
      layer.variable,
      layer.timeIndex,
      tilesize,
    ),
  )
}

/**
 * Tile URL that shows *change* instead of imagery for one layer view.
 *
 * The layer's own view stays the "before" side and `against` is the "after" side, so
 * toggling change never reinterprets what the pane already shows - it swaps that
 * pane's pixels for a diff against something else. Both sides go through
 * {@link visualizationPairs}, so their band and time selectors are built by the rule
 * the ordinary tile uses.
 *
 * Two deliberate choices:
 *  - **PNG, no exception.** The API rejects `webp` here: it is lossy at q75 and would
 *    blend the 0/1 boundary into colours that are not on the legend.
 *  - **The store id goes in the URL, not the resolved path.** `a_url`/`b_url` are
 *    passed to the API which resolves them, so a URL captured on localhost stays valid
 *    wherever the catalog is served from - the same reason inventory templates use
 *    store ids.
 */
export function changeTileUrlForLayer(
  apiBase: string,
  layer: MapLayer,
  against: MapLayer,
  tilesize?: number,
): string {
  const pairs: [string, string][] = [
    ...sidePairs('a', layer),
    ...sidePairs('b', against),
  ]
  if (tilesize && tilesize !== 256) {
    pairs.push(['tilesize', String(tilesize)])
  }
  const query = pairs
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join('&')
  return `${apiBase}/tiles/change/WebMercatorQuad/{z}/{x}/{y}.png?${query}`
}

/** `a_url` / `a_variable` / `a_sel` … for one side of a change comparison. */
function sidePairs(prefix: 'a' | 'b', layer: MapLayer): [string, string][] {
  const pairs: [string, string][] = [
    [`${prefix}_url`, layer.storeId],
    [`${prefix}_variable`, layer.variable],
  ]
  const cap = layer.store.render_capabilities?.[layer.variable]
  if (!cap) {
    const lab = timeLabelAtIndex(layer.store, cap, layer.timeIndex)
    const tDim = timeDimNameFromCap(cap) ?? 'time'
    if (lab) {
      pairs.push([`${prefix}_sel`, `${tDim}=${lab}`])
    }
    return pairs
  }
  const timeLabel = timeLabelAtIndex(layer.store, cap, layer.timeIndex)
  for (const [key, value] of visualizationPairs(
    cap,
    layer.renderState ?? { mode: cap.defaults.mode, bandDim: null, bandSelection: [] },
    timeLabel,
    layer.variable,
    layer.store,
  )) {
    if (key === 'sel') {
      pairs.push([`${prefix}_sel`, value])
    }
  }
  return pairs
}