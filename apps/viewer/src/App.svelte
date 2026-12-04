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
  import ComparePanel from './lib/ComparePanel.svelte'
  import ChangePanel from './lib/ChangePanel.svelte'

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
    if (!didInitialFit && inv.leftLayer?.store.extent) {
      fitRequest += 1
      didInitialFit = true
    }
  })

  function requestFit(mode) {
    fitMode = mode
    fitRequest += 1
  }

  /** @param {number} index */
  function onTimeChange(index) {
    inv.setTimeIndex('left', index)
  }

  function showMapPane() {
    mainPane = 'map'
    if (inv.focusedStore?.extent) {
      requestFit('selected')
    }
  }

  function showProfilePane() {
    mainPane = 'profile'
  }

  function toggleCompare() {
    const next = !inv.compareActive
    inv.setCompareActive(next)
    if (next) {
      mainPane = 'map'
    }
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
      {#if inv.compareActive}
        <!--
          One column, two independent sides. The switcher below picks which side the
          list, time stepper and visualization panel act on, so the same Zarr can be
          compared against itself at another time or with other bands.
        -->
        <div class="side-switch" role="tablist" aria-label="Compare side">
          <button
            type="button"
            role="tab"
            class:active={inv.focusedSide === 'left'}
            aria-selected={inv.focusedSide === 'left'}
            onclick={() => inv.setFocusedSide('left')}
          >
            Left
          </button>
          <button
            type="button"
            role="tab"
            class:active={inv.focusedSide === 'right'}
            aria-selected={inv.focusedSide === 'right'}
            onclick={() => inv.setFocusedSide('right')}
          >
            Right
          </button>
        </div>
        <ComparePanel
          title={inv.focusedSide === 'left' ? 'Left' : 'Right'}
          layers={inv.mapLayers}
          selectedLayerId={inv[inv.focusedSide].layerId}
          otherSelectedLayerId={inv[inv.focusedSide === 'left' ? 'right' : 'left'].layerId}
          activeLayer={inv.focusedLayer}
          store={inv.focusedLayer?.store ?? null}
          timeIndex={inv[inv.focusedSide].timeIndex}
          change={inv[inv.focusedSide].change}
          onChangeTarget={(layerId) => inv.setChangeTarget(inv.focusedSide, layerId)}
          onChangeTime={(index) => inv.setChangeTimeIndex(inv.focusedSide, index)}
          onToggleChange={() => inv.toggleChange(inv.focusedSide)}
          onSelect={(layerId) => inv.selectLayer(inv.focusedSide, layerId)}
          onTimeChange={(index) => inv.setTimeIndex(inv.focusedSide, index)}
          onRenderChange={(state) => inv.setLayerRenderState(inv.focusedSide, state)}
        />
      {:else}
        <LayerList
          title="Layers"
          layers={inv.mapLayers}
          selectedLayerId={inv.left.layerId}
          onSelect={(layerId) => inv.selectLayer('left', layerId)}
        />
        <div class="sidebar-sections">
          {#if inv.leftLayer?.store.time && (inv.leftLayer.store.time.count ?? 0) > 1}
            <AccordionSection title="Time" bind:open={timeAccordionOpen}>
              <TimeStepper
                store={inv.leftLayer.store}
                timeIndex={inv.left.timeIndex}
                onChange={(index) => inv.setTimeIndex('left', index)}
              />
            </AccordionSection>
          {/if}
          {#if inv.leftLayer}
            <AccordionSection title="Visualization" bind:open={vizAccordionOpen}>
              <VisualizationPanel
                layer={inv.leftLayer}
                onRenderChange={(state) => inv.setLayerRenderState('left', state)}
              />
            </AccordionSection>
            <!--
              Also offered outside Compare mode: a single pane showing "2023 vs 2024
              change" is the common reading of a change map, and it needs no second
              side to be useful.
            -->
            <AccordionSection title="Change detection">
              <ChangePanel
                layers={inv.mapLayers}
                layer={inv.leftLayer}
                change={inv.left.change}
                onChangeTarget={(layerId) => inv.setChangeTarget('left', layerId)}
                onChangeTime={(index) => inv.setChangeTimeIndex('left', index)}
                onToggle={() => inv.toggleChange('left')}
              />
            </AccordionSection>
          {/if}
        </div>
      {/if}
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
          class:active={inv.compareActive}
          aria-pressed={inv.compareActive}
          onclick={toggleCompare}
        >
          Compare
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
            leftLayer={inv.leftLayer}
            rightLayer={inv.rightLayer}
            selectedStore={inv.focusedStore}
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
          <MetadataPanel store={inv.focusedStore} />
        </div>
      </div>
    </div>
  </main>
</div>