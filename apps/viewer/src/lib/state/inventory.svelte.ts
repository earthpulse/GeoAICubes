import { fetchInventory, fetchStore } from '../api/client.ts'
import { initialRenderState } from '../render/buildTileUrl.ts'
import { validTimeAxisIndices } from '../render/timeSelection.ts'
import type { LayerRenderState, MapLayer, ZarrStoreInventory } from '../types/inventory.ts'

export function buildMapLayers(stores: ZarrStoreInventory[]): MapLayer[] {
  const layers: MapLayer[] = []
  for (const store of stores) {
    const templates = store.tile_url_template ?? {}
    for (const [variable, tileUrlTemplate] of Object.entries(templates)) {
      const cap = store.render_capabilities?.[variable]
      layers.push({
        layerId: `${store.id}::${variable}`,
        storeId: store.id,
        variable,
        tileUrlTemplate,
        status: store.status,
        visible: false,
        timeIndex: 0,
        store,
        renderState: cap
          ? initialRenderState(cap)
          : {
              mode: 'single',
              bandDim: null,
              bandSelection: [],
            },
      })
    }
    if (store.status === 'error' || Object.keys(templates).length === 0) {
      layers.push({
        layerId: `${store.id}::__store__`,
        storeId: store.id,
        variable: '',
        tileUrlTemplate: '',
        status: store.status,
        visible: false,
        timeIndex: 0,
        store,
        renderState: { mode: 'single', bandDim: null, bandSelection: [] },
      })
    }
  }
  return layers
}

export function defaultSelectedStoreId(stores: ZarrStoreInventory[]): string | null {
  if (stores.length === 0) {
    return null
  }
  const ok = stores.find((s) => s.status === 'ok')
  return (ok ?? stores[0]).id
}

export type CompareSide = 'left' | 'right'

/**
 * What this side's pane should diff against, when change detection is on.
 *
 * Deliberately a *separate* view rather than a fifth field on `MapLayer`: the same
 * Zarr can be on both sides at different times, so the comparison target needs its own
 * time and band selection exactly like `LayerView` does.
 */
export interface ChangeTarget {
  layerId: string
  timeIndex: number
  renderState: LayerRenderState | null
  /**
   * Whether the diff is currently painted. Kept alongside the target (rather than
   * dropping the target on toggle-off) so flipping back to "change" restores the same
   * comparison instead of asking the user to pick the date again.
   */
  enabled: boolean
}

/**
 * One independent view of a layer: which layer, which time step, which bands.
 *
 * Two of these exist (left and right) so the same Zarr can be compared against
 * itself at different times or with different band selections. Holding the time and
 * render state *here*, rather than on `MapLayer`, is what makes that possible - a
 * single layer object cannot be at two time steps at once.
 */
export interface LayerView {
  layerId: string | null
  timeIndex: number
  renderState: LayerRenderState | null
  /** When set, this pane renders the diff against this target instead of imagery. */
  change: ChangeTarget | null
}

export interface InventoryState {
  stores: ZarrStoreInventory[]
  mapLayers: MapLayer[]
  /** Store shown in the metadata panel when the left view has no layer. */
  fallbackStoreId: string | null
  inventoryError: string | null
  inventoryLoading: boolean
  compareActive: boolean
  left: LayerView
  right: LayerView
  /** Side whose panel the user touched last; drives the store-profile tab. */
  focusedSide: CompareSide
}

function emptyView(): LayerView {
  return { layerId: null, timeIndex: 0, renderState: null, change: null }
}

export function createInventoryState(apiBase: string): InventoryState {
  let stores = $state<ZarrStoreInventory[]>([])
  let mapLayers = $state<MapLayer[]>([])
  let fallbackStoreId = $state<string | null>(null)
  let inventoryError = $state<string | null>(null)
  let inventoryLoading = $state(true)

  let compareActive = $state(false)
  let left = $state<LayerView>(emptyView())
  let right = $state<LayerView>(emptyView())
  let focusedSide = $state<CompareSide>('left')

  function layerById(layerId: string | null): MapLayer | null {
    if (!layerId) {
      return null
    }
    return mapLayers.find((l) => l.layerId === layerId) ?? null
  }

  function layerIsRenderable(layer: MapLayer): boolean {
    return layer.status === 'ok' && Boolean(layer.tileUrlTemplate && layer.variable)
  }

  function firstTimeIndex(store: ZarrStoreInventory | undefined): number {
    if (!store) {
      return 0
    }
    return validTimeAxisIndices(store)[0] ?? 0
  }

  function viewFor(layer: MapLayer): LayerView {
    const cap = layer.store.render_capabilities?.[layer.variable]
    return {
      layerId: layer.layerId,
      timeIndex: firstTimeIndex(layer.store),
      renderState: cap ? initialRenderState(cap) : layer.renderState,
      change: null,
    }
  }

  /**
   * Resolve a side's view into a renderable layer carrying that side's time/bands.
   *
   * When the view has a change target, the returned layer also carries
   * `changeAgainst`: a fully resolved layer for the other side of the diff. Keeping
   * the resolution here (rather than in the map component) is what lets the same
   * layer appear at two different times in one comparison.
   */
  function resolveView(view: LayerView): MapLayer | null {
    const base = layerById(view.layerId)
    if (!base) {
      return null
    }
    const layer: MapLayer = {
      ...base,
      visible: true,
      timeIndex: view.timeIndex,
      renderState: view.renderState ?? base.renderState,
    }
    if (!view.change) {
      return layer
    }
    const targetBase = layerById(view.change.layerId)
    if (!targetBase) {
      return layer
    }
    if (!view.change.enabled) {
      // Toggled off: the target is remembered for the next toggle, but the pane shows
      // this side's own imagery.
      return layer
    }
    return {
      ...layer,
      changeAgainst: {
        ...targetBase,
        visible: true,
        timeIndex: view.change.timeIndex,
        renderState: view.change.renderState ?? targetBase.renderState,
      },
    }
  }

  function setSide(side: CompareSide, view: LayerView) {
    if (side === 'left') {
      left = view
    } else {
      right = view
    }
  }

  function getSide(side: CompareSide): LayerView {
    return side === 'left' ? left : right
  }

  const leftLayer = $derived(resolveView(left))
  const rightLayer = $derived(compareActive ? resolveView(right) : null)
  const sliding = $derived(Boolean(compareActive && leftLayer && rightLayer))

  const focusedLayer = $derived(
    focusedSide === 'right' && compareActive ? rightLayer : leftLayer,
  )

  const focusedStore = $derived.by(() => {
    if (focusedLayer) {
      return focusedLayer.store
    }
    if (focusedSide === 'right' && compareActive) {
      const other = layerById(right.layerId)
      if (other) {
        return other.store
      }
    }
    return stores.find((s) => s.id === fallbackStoreId) ?? null
  })

  async function loadInventory() {
    inventoryLoading = true
    inventoryError = null
    try {
      const list = await fetchInventory(apiBase)
      stores = list.stores
      mapLayers = buildMapLayers(stores).map((layer) => {
        const valid = validTimeAxisIndices(layer.store)
        const idx = valid[0] ?? 0
        return { ...layer, timeIndex: idx }
      })
      const firstRenderable = mapLayers.find(layerIsRenderable)
      if (firstRenderable) {
        left = viewFor(firstRenderable)
        fallbackStoreId = firstRenderable.storeId
        focusedSide = 'left'
        void enrichStoreProfile(firstRenderable.storeId)
      } else {
        fallbackStoreId = defaultSelectedStoreId(stores)
        left = emptyView()
        right = emptyView()
      }
      await enrichTimeValuesWhereNeeded()
      if (focusedStore) {
        void enrichStoreProfile(focusedStore.id)
      }
    } catch (e) {
      inventoryError = e instanceof Error ? e.message : String(e)
      stores = []
      mapLayers = []
      fallbackStoreId = null
      left = emptyView()
      right = emptyView()
      compareActive = false
    } finally {
      inventoryLoading = false
    }
  }

  async function enrichStoreProfile(storeId: string) {
    const current = stores.find((s) => s.id === storeId)
    if (!current || current.status !== 'ok') {
      return
    }
    if (current.performance?.probe != null) {
      return
    }
    try {
      const detail = await fetchStore(apiBase, storeId)
      stores = stores.map((row) => (row.id === storeId ? detail : row))
      mapLayers = mapLayers.map((layer) =>
        layer.storeId === storeId ? { ...layer, store: detail } : layer,
      )
    } catch {
      /* list payload is enough for map */
    }
  }

  async function enrichTimeValuesWhereNeeded() {
    const tasks = stores
      .filter(
        (s) =>
          s.status === 'ok' &&
          s.time &&
          (s.time.count ?? 0) > 1 &&
          (!s.time.values || s.time.values.length === 0),
      )
      .map(async (s) => {
        try {
          const detail = await fetchStore(apiBase, s.id)
          if (detail.time?.values?.length) {
            stores = stores.map((row) => (row.id === s.id ? detail : row))
            mapLayers = mapLayers.map((layer) =>
              layer.storeId === s.id ? { ...layer, store: detail } : layer,
            )
          }
        } catch {
          /* keep index-only stepper */
        }
      })
    await Promise.all(tasks)
  }

  /**
   * Select a layer for one side. Selecting the layer already on that side clears the
   * side instead, so a click toggles - but only within its own side, which is what
   * lets the same Zarr sit on both sides.
   */
  function selectLayer(side: CompareSide, layerId: string) {
    focusedSide = side
    const target = layerById(layerId)
    if (!target) {
      return
    }
    const current = getSide(side)
    if (current.layerId === layerId) {
      setSide(side, emptyView())
      return
    }
    setSide(side, viewFor(target))
    void enrichStoreProfile(target.storeId)
  }

  function clearSide(side: CompareSide) {
    setSide(side, emptyView())
  }

  function setTimeIndex(side: CompareSide, index: number) {
    const view = getSide(side)
    const store = layerById(view.layerId)?.store
    const valid = store ? validTimeAxisIndices(store) : [index]
    const axisIndex = valid.includes(index) ? index : (valid[0] ?? index)
    setSide(side, { ...view, timeIndex: axisIndex })
  }

  function setLayerRenderState(side: CompareSide, renderState: LayerRenderState) {
    setSide(side, { ...getSide(side), renderState })
  }

  /**
   * Turn change detection on for one side against `layerId`/`timeIndex`, or off with
   * `null`.
   *
   * The requesting side keeps its own view untouched: it is still the "before" image
   * for its time and bands, and only the *other* side of the diff is new. That is what
   * makes "this pane shows change, that pane shows the raw image" work without the
   * other side needing any state of its own.
   */
  function setChangeTarget(
    side: CompareSide,
    layerId: string | null,
    timeIndex?: number,
  ) {
    const view = getSide(side)
    if (!layerId) {
      setSide(side, { ...view, change: null })
      return
    }
    const target = layerById(layerId)
    if (!target || !layerIsRenderable(target)) {
      return
    }
    const cap = target.store.render_capabilities?.[target.variable]
    const index = timeIndex ?? firstTimeIndex(target.store)
    // Picking a target is an explicit request to see it, so this enables the diff
    // rather than leaving the user to find the toggle as well.
    setSide(side, {
      ...view,
      change: {
        layerId,
        timeIndex: index,
        renderState: cap ? initialRenderState(cap) : target.renderState,
        enabled: true,
      },
    })
  }

  /**
   * Flip one side between its own imagery and the change diff.
   *
   * A no-op when no target has been chosen: the toggle in the UI is disabled in that
   * case, and inventing a target here would silently compare a layer against itself.
   */
  function toggleChange(side: CompareSide) {
    const view = getSide(side)
    if (!view.change) {
      return
    }
    setSide(side, {
      ...view,
      change: { ...view.change, enabled: !view.change.enabled },
    })
  }

  function setChangeTimeIndex(side: CompareSide, index: number) {
    const view = getSide(side)
    if (!view.change) {
      return
    }
    const store = layerById(view.change.layerId)?.store
    const valid = store ? validTimeAxisIndices(store) : [index]
    const axisIndex = valid.includes(index) ? index : (valid[0] ?? index)
    setSide(side, { ...view, change: { ...view.change, timeIndex: axisIndex } })
  }

  /** Band/mode selection for the *target* side of a change comparison. */
  function setChangeRenderState(side: CompareSide, renderState: LayerRenderState) {
    const view = getSide(side)
    if (!view.change) {
      return
    }
    setSide(side, { ...view, change: { ...view.change, renderState } })
  }

  function setCompareActive(active: boolean) {
    compareActive = active
    if (!active) {
      right = emptyView()
      return
    }
    // Seed the left side only when it is empty; the right side is always an explicit
    // choice so nothing appears that the user did not pick.
    if (!left.layerId) {
      const seed = mapLayers.find(layerIsRenderable)
      if (seed) {
        left = viewFor(seed)
        void enrichStoreProfile(seed.storeId)
      }
    }
  }

  function setFocusedSide(side: CompareSide) {
    focusedSide = side
  }

  return {
    get stores() {
      return stores
    },
    get mapLayers() {
      return mapLayers
    },
    get fallbackStoreId() {
      return fallbackStoreId
    },
    get inventoryError() {
      return inventoryError
    },
    get inventoryLoading() {
      return inventoryLoading
    },
    get compareActive() {
      return compareActive
    },
    get left() {
      return left
    },
    get right() {
      return right
    },
    get focusedSide() {
      return focusedSide
    },
    get leftLayer() {
      return leftLayer
    },
    get rightLayer() {
      return rightLayer
    },
    get sliding() {
      return sliding
    },
    get focusedLayer() {
      return focusedLayer
    },
    get focusedStore() {
      return focusedStore
    },
    loadInventory,
    selectLayer,
    clearSide,
    setTimeIndex,
    setLayerRenderState,
    setChangeTarget,
    toggleChange,
    setChangeTimeIndex,
    setChangeRenderState,
    setCompareActive,
    setFocusedSide,
  }
}
