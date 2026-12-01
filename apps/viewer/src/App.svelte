<script>
  import { onMount, tick } from 'svelte'
  import { normalizeApiBase, fetchHealth } from './lib/api/client.ts'
  import { createInventoryState } from './lib/state/inventory.svelte.ts'
  import AccordionSection from './lib/AccordionSection.svelte'
  import LayerList from './lib/LayerList.svelte'
  import MetadataPanel from './lib/MetadataPanel.svelte'
  import TimeStepper from './lib/TimeStepper.svelte'
  import VisualizationPanel from './lib/VisualizationPanel.svelte'
  import MapView from './lib/MapView.svelte'

  const apiBase = normalizeApiBase(import.meta.env.VITE_API_BASE_URL)
  const inv = createInventoryState(apiBase)

  let health = $state(null)
  let healthError = $state(null)
  let healthLoading = $state(true)
  let fitRequest = $state(0)
  let fitMode = $state(/** @type {'selected'} */ ('selected'))
  let didInitialFit = $state(false)
  let timeAccordionOpen = $state(true)
  let vizAccordionOpen = $state(true)
  /** @type {'map' | 'profile'} */
  let mainPane = $state('map')

  const showTimeAccordion = $derived.by(() => {
    const time = inv.selectedStore?.time
    if (!time) {
      return false
    }
    const count = time.count ?? time.values?.length ?? 0
    return count > 1
  })

  const inventoryStatusLabel = $derived.by(() => {
    if (inv.inventoryLoading) {
      return 'Loading inventory…'
    }
    if (inv.inventoryError) {
      return 'Inventory failed'
    }
    const ok = inv.stores.filter((s) => s.status === 'ok').length
    const err = inv.stores.filter((s) => s.status === 'error').length
    return `${inv.stores.length} stores (${ok} ok, ${err} error)`
  })

  onMount(async () => {
    try {
      health = await fetchHealth(apiBase)
    } catch (e) {
      healthError = e instanceof Error ? e.message : String(e)
    } finally {
      healthLoading = false
    }
    await inv.loadInventory()
    await tick()
    if (!didInitialFit && inv.selectedStore?.extent) {
      fitRequest += 1
      didInitialFit = true
    }
  })

  function requestFit(mode) {
    fitMode = mode
    fitRequest += 1
  }

  function selectedTimeIndex() {
    if (!inv.selectedStoreId) {
      return 0
    }
    return inv.timeIndexByStore[inv.selectedStoreId] ?? 0
  }

  function onTimeChange(index) {
    if (!inv.selectedStoreId) {
      return
    }
    inv.setTimeIndex(inv.selectedStoreId, index)
  }

  function showMapPane() {
    mainPane = 'map'
    if (inv.selectedStore?.extent) {
      requestFit('selected')
    }
  }

  function showProfilePane() {
    mainPane = 'profile'
  }
</script>

<div class="shell">
  <header class="header">
    <div class="header-titles">
      <h1>GeoAICubes Viewer</h1>
    </div>
    <div class="header-meta">
      <p class="status-line">
        <span class="pill" class:error={Boolean(healthError)} title={healthError ?? ''}>
          {#if healthLoading}
            Health…
          {:else if healthError}
            API unreachable
          {:else}
            API ok
          {/if}
        </span>
        <span class="pill" class:error={Boolean(inv.inventoryError)}>
          {inventoryStatusLabel}
        </span>
      </p>
    </div>
  </header>

  {#if healthError}
    <!--
      Say *which* URL failed. "API unreachable" alone is ambiguous between a stopped
      container, a port not forwarded to the host, and CORS rejecting the origin.
      Browsers report the last two as the same opaque "Failed to fetch".
    -->
    <div class="banner error" role="alert">
      Cannot reach the API at <code>{apiBase}</code>: {healthError}.
      {#if apiBase.includes('localhost')}
        If the containers are healthy, check that <code>:8000</code> is published to the
        host (<code>docker compose ps</code>) — this request comes from your browser, not
        from inside the Compose network.
      {/if}
    </div>
  {/if}

  {#if inv.inventoryError}
    <div class="banner error" role="alert">
      Inventory request failed: {inv.inventoryError}
    </div>
  {/if}

  <main class="main">
    <aside class="sidebar">
      <LayerList
        layers={inv.mapLayers}
        selectedLayerId={inv.selectedLayerId}
        onSelect={(layerId) => inv.selectLayer(layerId)}
      />
      <div class="sidebar-sections">
        {#if inv.selectedStore && showTimeAccordion}
          <AccordionSection title="Time" bind:open={timeAccordionOpen}>
            <TimeStepper
              store={inv.selectedStore}
              timeIndex={selectedTimeIndex()}
              onChange={onTimeChange}
            />
          </AccordionSection>
        {/if}
        {#if inv.selectedStore}
          <AccordionSection title="Visualization" bind:open={vizAccordionOpen}>
            <VisualizationPanel
              store={inv.selectedStore}
              layers={inv.mapLayers}
              selectedLayerId={inv.selectedLayerId}
              onRenderChange={(layerId, state) => inv.setLayerRenderState(layerId, state)}
            />
          </AccordionSection>
        {/if}
      </div>
    </aside>

    <div class="map-column">
      <div class="map-toolbar" role="tablist" aria-label="Main view">
        <button
          type="button"
          role="tab"
          class:active={mainPane === 'map'}
          aria-selected={mainPane === 'map'}
          onclick={showMapPane}
        >
          Map
        </button>
        <button
          type="button"
          id="store-profile-tab"
          role="tab"
          class:active={mainPane === 'profile'}
          aria-selected={mainPane === 'profile'}
          onclick={showProfilePane}
        >
          Store profile
        </button>
      </div>
      <div class="main-pane">
        <div class="map-slot" class:hidden={mainPane !== 'map'}>
          <MapView
            {apiBase}
            layers={inv.mapLayers}
            selectedStore={inv.selectedStore}
            {fitRequest}
            {fitMode}
          />
        </div>
        <div
          class="profile-pane"
          class:hidden={mainPane !== 'profile'}
          role="tabpanel"
          aria-labelledby="store-profile-tab"
        >
          <MetadataPanel store={inv.selectedStore} />
        </div>
      </div>
    </div>
  </main>
</div>