<script>
  import AccordionSection from './AccordionSection.svelte'
  import ChangePanel from './ChangePanel.svelte'
  import LayerList from './LayerList.svelte'
  import TimeStepper from './TimeStepper.svelte'
  import VisualizationPanel from './VisualizationPanel.svelte'

  /**
   * One column of layer controls. In Compare mode the caller swaps which side's view
   * is passed in, so a left/right selector above this component reuses the same UI
   * instead of duplicating it.
   *
   * @type {{
   *   title: string,
   *   layers: import('./types/inventory.ts').MapLayer[],
   *   selectedLayerId: string | null,
   *   otherSelectedLayerId?: string | null,
   *   activeLayer: import('./types/inventory.ts').MapLayer | null,
   *   store: import('./types/inventory.ts').ZarrStoreInventory | null,
   *   timeIndex: number,
   *   change?: import('./state/inventory.svelte.ts').ChangeTarget | null,
   *   onChangeTarget?: (layerId: string | null) => void,
   *   onChangeTime?: (index: number) => void,
   *   onToggleChange?: () => void,
   *   onSelect: (layerId: string) => void,
   *   onTimeChange: (index: number) => void,
   *   onRenderChange: (state: import('./types/inventory.ts').LayerRenderState) => void,
   * }}
   */
  let {
    title,
    layers,
    selectedLayerId,
    otherSelectedLayerId = null,
    activeLayer,
    store,
    timeIndex,
    change = null,
    onChangeTarget = () => {},
    onChangeTime = () => {},
    onToggleChange = () => {},
    onSelect,
    onTimeChange,
    onRenderChange,
  } = $props()

  const showTime = $derived.by(() => {
    const time = store?.time
    if (!time) {
      return false
    }
    const count = time.count ?? time.values?.length ?? 0
    return count > 1
  })
</script>

<div class="side-panel" role="group" aria-label={title}>
  <LayerList
    {title}
    {layers}
    {selectedLayerId}
    {otherSelectedLayerId}
    {onSelect}
  />

  {#if activeLayer}
    <div class="side-body">
      {#if showTime && store}
        <AccordionSection title="Time">
          <TimeStepper {store} {timeIndex} onChange={onTimeChange} />
        </AccordionSection>
      {/if}
      <AccordionSection title="Visualization">
        <VisualizationPanel layer={activeLayer} {onRenderChange} />
      </AccordionSection>
      <AccordionSection title="Change detection">
        <ChangePanel
          {layers}
          layer={activeLayer}
          {change}
          {onChangeTarget}
          onChangeTime={onChangeTime}
          onToggle={onToggleChange}
        />
      </AccordionSection>
    </div>
  {:else}
    <p class="empty-hint">Select a layer above to show it on the {title.toLowerCase()} side.</p>
  {/if}
</div>

<style>
  .side-panel {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    min-width: 0;
  }

  .side-body {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .empty-hint {
    margin: 0;
    font-size: 0.75rem;
    color: var(--text-muted);
    line-height: 1.35;
  }
</style>