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
        renderState: cap ? initialRenderState(cap) : {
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

export interface InventoryState {
  stores: ZarrStoreInventory[]
  mapLayers: MapLayer[]
  selectedStoreId: string | null
  selectedLayerId: string | null
  inventoryError: string | null
  inventoryLoading: boolean
  timeIndexByStore: Record<string, number>
}

export function createInventoryState(apiBase: string): InventoryState {
  let stores = $state<ZarrStoreInventory[]>([])
  let mapLayers = $state<MapLayer[]>([])
  let selectedStoreId = $state<string | null>(null)
  let selectedLayerId = $state<string | null>(null)
  let inventoryError = $state<string | null>(null)
  let inventoryLoading = $state(true)
  let timeIndexByStore = $state<Record<string, number>>({})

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
      const nextTime: Record<string, number> = { ...timeIndexByStore }
      for (const s of stores) {
        if (nextTime[s.id] === undefined) {
          const valid = validTimeAxisIndices(s)
          nextTime[s.id] = valid[0] ?? 0
        }
      }
      timeIndexByStore = nextTime
      const firstRenderable = mapLayers.find(
        (l) => l.status === 'ok' && l.variable && l.tileUrlTemplate,
      )
      if (firstRenderable) {
        applyLayerSelection(firstRenderable.layerId)
      } else {
        selectedStoreId = defaultSelectedStoreId(stores)
        selectedLayerId =
          mapLayers.find((l) => l.storeId === selectedStoreId)?.layerId ?? null
        mapLayers = mapLayers.map((layer) => ({ ...layer, visible: false }))
      }
      await enrichTimeValuesWhereNeeded()
      if (selectedStoreId) {
        void enrichStoreProfile(selectedStoreId)
      }
    } catch (e) {
      inventoryError = e instanceof Error ? e.message : String(e)
      stores = []
      mapLayers = []
      selectedStoreId = null
      selectedLayerId = null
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

  function layerIsRenderable(layer: MapLayer): boolean {
    return layer.status === 'ok' && Boolean(layer.tileUrlTemplate && layer.variable)
  }

  function applyLayerSelection(layerId: string) {
    const target = mapLayers.find((l) => l.layerId === layerId)
    if (!target) {
      return
    }
    selectedStoreId = target.storeId
    selectedLayerId = layerId
    const showOnMap = layerIsRenderable(target)
    mapLayers = mapLayers.map((layer) => ({
      ...layer,
      visible: showOnMap && layer.layerId === layerId,
    }))
    void enrichStoreProfile(target.storeId)
  }

  function clearLayerSelection() {
    selectedLayerId = null
    mapLayers = mapLayers.map((layer) => ({ ...layer, visible: false }))
  }

  function selectLayer(layerId: string) {
    if (selectedLayerId === layerId) {
      clearLayerSelection()
      return
    }
    applyLayerSelection(layerId)
  }

  function setTimeIndex(storeId: string, index: number) {
    const store = stores.find((s) => s.id === storeId)
    const valid = store ? validTimeAxisIndices(store) : [index]
    const axisIndex = valid.includes(index) ? index : (valid[0] ?? index)
    timeIndexByStore = { ...timeIndexByStore, [storeId]: axisIndex }
    mapLayers = mapLayers.map((layer) =>
      layer.storeId === storeId ? { ...layer, timeIndex: axisIndex } : layer,
    )
  }

  function setLayerRenderState(layerId: string, renderState: LayerRenderState) {
    mapLayers = mapLayers.map((layer) =>
      layer.layerId === layerId ? { ...layer, renderState } : layer,
    )
  }

  const selected = $derived(stores.find((s) => s.id === selectedStoreId) ?? null)

  const visibleLayers = $derived(
    mapLayers.filter(
      (l) =>
        l.visible &&
        l.status === 'ok' &&
        l.tileUrlTemplate &&
        l.variable &&
        l.layerId.endsWith(`::${l.variable}`),
    ),
  )

  return {
    get stores() {
      return stores
    },
    get mapLayers() {
      return mapLayers
    },
    get selectedStoreId() {
      return selectedStoreId
    },
    get selectedLayerId() {
      return selectedLayerId
    },
    get selectedStore() {
      return selected
    },
    get inventoryError() {
      return inventoryError
    },
    get inventoryLoading() {
      return inventoryLoading
    },
    get timeIndexByStore() {
      return timeIndexByStore
    },
    get visibleRenderableLayers() {
      return visibleLayers
    },
    loadInventory,
    selectLayer,
    setTimeIndex,
    setLayerRenderState,
  }
}