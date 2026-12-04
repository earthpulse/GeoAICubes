<script>
  import { onMount } from 'svelte'
  import L from 'leaflet'
  import { tileUrlForLayer } from './api/client.ts'
  import { extentToLatLngBounds, unionLatLngBounds } from './geo/extent.ts'
  import { ICGC_DEFAULT_BASE_LAYER_LABEL, icgcBasemapLayers } from './geo/icgcBasemap.ts'
  import { CUBE_TILE_PANE, initMapPanes } from './geo/mapPanes.ts'
  import { TILE_PX, cubeTileLayerOptions } from './geo/tileZoom.ts'

  /**
   * @type {{
   *   apiBase: string,
   *   layers: import('./types/inventory.ts').MapLayer[],
   *   selectedStore: import('./types/inventory.ts').ZarrStoreInventory | null,
   *   fitRequest: number,
   *   fitMode: 'selected' | 'visible',
   * }}
   */
  let { apiBase, layers, selectedStore, fitRequest, fitMode } = $props()

  let mapEl = $state(null)
  /** @type {L.Map | null} */
  let map = $state(null)
  /** @type {Map<string, { layer: L.TileLayer, url: string }>} */
  let overlayById = new Map()

  onMount(() => {
    if (!mapEl) {
      return
    }
    map = L.map(mapEl, {
      center: [41.9, 2.4],
      zoom: 8,
      maxZoom: 21,
    })
    initMapPanes(map)
    const baseLayers = icgcBasemapLayers()
    baseLayers[ICGC_DEFAULT_BASE_LAYER_LABEL].addTo(map)
    L.control.layers(baseLayers, undefined, { position: 'bottomleft' }).addTo(map)

    return () => {
      map?.remove()
      map = null
      overlayById.clear()
    }
  })

  $effect(() => {
    if (!map) {
      return
    }
    const visible = layers.filter(
      (l) => l.visible && l.status === 'ok' && l.tileUrlTemplate && l.variable,
    )
    const visibleIds = new Set(visible.map((l) => l.layerId))

    for (const [id, entry] of overlayById.entries()) {
      if (!visibleIds.has(id)) {
        map.removeLayer(entry.layer)
        overlayById.delete(id)
      }
    }

    for (const layer of visible) {
      const url = tileUrlForLayer(apiBase, layer, TILE_PX)
      const existing = overlayById.get(layer.layerId)
      if (existing?.url === url) {
        continue
      }
      const zoomOpts = cubeTileLayerOptions(layer.store)
      // `setUrl` on an unchanged layer swaps the URL and redraws, which keeps the
      // tiles already decoded for the old bands on screen until the new ones arrive
      // instead of blanking the layer. A different tile size or zoom offset cannot be
      // changed in place, so those still rebuild the layer.
      if (existing) {
        const reusable =
          existing.layer.options.tileSize === zoomOpts.tileSize &&
          existing.layer.options.zoomOffset === zoomOpts.zoomOffset
        if (reusable) {
          existing.layer.setUrl(url)
          overlayById.set(layer.layerId, { layer: existing.layer, url })
          continue
        }
        map.removeLayer(existing.layer)
        overlayById.delete(layer.layerId)
      }
      const tileLayer = L.tileLayer(url, {
        pane: CUBE_TILE_PANE,
        opacity: 0.85,
        attribution: 'GeoAICubes API / TiTiler',
        crossOrigin: false,
        maxZoom: zoomOpts.maxZoom,
        maxNativeZoom: zoomOpts.maxNativeZoom,
        bounds: zoomOpts.bounds,
        tileSize: zoomOpts.tileSize,
        zoomOffset: zoomOpts.zoomOffset,
        updateWhenIdle: zoomOpts.updateWhenIdle,
        keepBuffer: zoomOpts.keepBuffer,
        // Tiles are immutable for a given URL, and the API says so with a long
        // max-age plus an ETag. Letting the browser keep them is what makes panning
        // back to a viewport instant - Leaflet does not re-request a tile it still has.
        updateWhenZooming: true,
      })
      /**
       * Surface tile failures. Without this a broken layer is a silent blank
       * rectangle: the map looks empty and nothing reaches the console, which is
       * exactly how a CRS that cannot be reprojected presents itself.
       */
      let reported = 0
      tileLayer.on('tileerror', () => {
        if (reported >= 3) {
          return
        }
        reported += 1
        console.error(
          `[GeoAICubes] tile failed for ${layer.layerId} (${reported}/3 before muting)`,
          url,
        )
      })
      tileLayer.addTo(map)
      overlayById.set(layer.layerId, { layer: tileLayer, url })
    }
  })

  $effect(() => {
    const _ = fitRequest
    if (!map) {
      return
    }
    if (fitMode === 'selected' && selectedStore?.extent) {
      const b = extentToLatLngBounds(selectedStore.extent)
      if (b) {
        map.fitBounds(b, { padding: [24, 24] })
      }
    } else if (fitMode === 'visible') {
      const boundsList = []
      const seen = new Set()
      for (const layer of layers) {
        if (!layer.visible || layer.status !== 'ok') {
          continue
        }
        if (seen.has(layer.storeId)) {
          continue
        }
        seen.add(layer.storeId)
        const ext = layer.store.extent
        if (ext) {
          const b = extentToLatLngBounds(ext)
          if (b) {
            boundsList.push(b)
          }
        }
      }
      const union = unionLatLngBounds(boundsList)
      if (union) {
        map.fitBounds(union, { padding: [24, 24] })
      }
    }
  })

</script>

<div class="map-root" bind:this={mapEl} role="application" aria-label="Leaflet map"></div>

<style>
  .map-root {
    flex: 1;
    width: 100%;
    min-height: 0;
    border-radius: 8px;
    border: 1px solid var(--border);
    overflow: hidden;
    background: var(--map-bg);
    position: relative;
  }

  :global(.leaflet-container) {
    font-family: inherit;
  }
</style>