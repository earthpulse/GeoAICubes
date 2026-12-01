import type { ZarrInventoryList, MapLayer, ZarrStoreInventory } from '../types/inventory.ts'
import { buildTileUrlFromTemplate, templateExtension } from '../render/buildTileUrl.ts'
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