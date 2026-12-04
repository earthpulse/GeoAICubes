<script>
  import { onMount, untrack } from 'svelte'
  import L from 'leaflet'
  import { changeTileUrlForLayer, tileUrlForLayer } from './api/client.ts'
  import { extentToLatLngBounds } from './geo/extent.ts'
  import { ICGC_DEFAULT_BASE_LAYER_LABEL, icgcBasemapLayers } from './geo/icgcBasemap.ts'
  import {
    COMPARE_LEFT_PANE,
    COMPARE_RIGHT_PANE,
    CUBE_TILE_PANE,
    initMapPanes,
  } from './geo/mapPanes.ts'
  import { TILE_PX, cubeTileLayerOptions } from './geo/tileZoom.ts'
  import { attachSideBySide } from './geo/sideBySide.ts'

  /**
   * @type {{
   *   apiBase: string,
   *   leftLayer: import('./types/inventory.ts').MapLayer | null,
   *   rightLayer: import('./types/inventory.ts').MapLayer | null,
   *   selectedStore: import('./types/inventory.ts').ZarrStoreInventory | null,
   *   fitRequest: number,
   *   fitMode: 'selected' | 'visible',
   * }}
   */
  let { apiBase, leftLayer, rightLayer, selectedStore, fitRequest, fitMode } = $props()

  let mapEl = $state(null)
  /** @type {L.Map | null} */
  let map = $state(null)
  /** @type {Map<string, { layer: L.TileLayer, url: string, pane: string | undefined }>} */
  let overlayById = new Map()
  /** @type {import('./geo/sideBySide.ts').SideBySideHandle | null} */
  let sideBySideHandle = null

  /** Key so the same layer on both sides does not collide in `overlayById`. */
  function slotKey(layer, pane) {
    return `${pane}|${layer.layerId}`
  }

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

    /** @type {{ layer: import('./types/inventory.ts').MapLayer, pane: string, key: string }[]} */
    const slots = []
    if (leftLayer) {
      slots.push({
        layer: leftLayer,
        pane: rightLayer ? COMPARE_LEFT_PANE : CUBE_TILE_PANE,
        key: slotKey(leftLayer, rightLayer ? COMPARE_LEFT_PANE : CUBE_TILE_PANE),
      })
    }
    if (rightLayer) {
      slots.push({
        layer: rightLayer,
        pane: COMPARE_RIGHT_PANE,
        key: slotKey(rightLayer, COMPARE_RIGHT_PANE),
      })
    }
    // Fold the change target into each key: it changes the tile URL, not the pane, so
    // without it toggling the comparison would look like an unchanged layer.
    for (const slot of slots) {
      const against = slot.layer.changeAgainst ?? null
      if (against) {
        slot.key = `${slot.key}|change:${against.layerId}:${against.timeIndex}`
      }
    }

    const wanted = new Set(slots.map((s) => s.key))
    for (const [key, entry] of overlayById.entries()) {
      if (!wanted.has(key)) {
        map.removeLayer(entry.layer)
        overlayById.delete(key)
      }
    }

    for (const { layer, pane, key } of slots) {
      // A change view is the same Leaflet layer with a different URL: the diff is a
      // server-side product of the two views, so nothing about the map has to change.
      const against = layer.changeAgainst ?? null
      const url = against
        ? changeTileUrlForLayer(apiBase, layer, against, TILE_PX)
        : tileUrlForLayer(apiBase, layer, TILE_PX)
      const existing = overlayById.get(key)
      if (existing?.url === url) {
        continue
      }
      if (existing) {
        map.removeLayer(existing.layer)
        overlayById.delete(key)
      }
      const zoomOpts = cubeTileLayerOptions(layer.store)
      const tileLayer = L.tileLayer(url, {
        pane,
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
      overlayById.set(key, { layer: tileLayer, url, pane })
    }
    const sliding = Boolean(leftLayer && rightLayer)
    let cancelled = false
    const attachCompare = () => {
      if (cancelled) {
        return
      }
      sideBySideHandle?.remove()
      sideBySideHandle = null
      if (!sliding) {
        return
      }
      const leftPane = map.getPane(COMPARE_LEFT_PANE)
      const rightPane = map.getPane(COMPARE_RIGHT_PANE)
      if (leftPane && rightPane) {
        sideBySideHandle = attachSideBySide(map, leftPane, rightPane)
      }
    }
    if (sliding) {
      queueMicrotask(attachCompare)
    } else {
      attachCompare()
    }

    return () => {
      cancelled = true
      sideBySideHandle?.remove()
      sideBySideHandle = null
    }
  })

  // Only re-fit when the user (or initial load) bumps `fitRequest` — not when
  // the selected layer changes.
  $effect(() => {
    const request = fitRequest
    if (!map || request === 0) {
      return
    }
    untrack(() => {
      if (fitMode === 'selected' && selectedStore?.extent) {
        const b = extentToLatLngBounds(selectedStore.extent)
        if (b) {
          map.fitBounds(b, { padding: [24, 24] })
        }
      } else if (fitMode === 'visible') {
        const extent =
          selectedStore?.extent ?? leftLayer?.store.extent ?? rightLayer?.store.extent
        if (extent) {
          const b = extentToLatLngBounds(extent)
          if (b) {
            map.fitBounds(b, { padding: [24, 24] })
          }
        }
      }
    })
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