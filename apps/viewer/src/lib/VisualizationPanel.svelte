<script lang="ts">
  import { defaultRgbBandSelection } from './render/buildTileUrl.ts'
  import type {
    LayerRenderState,
    MapLayer,
    RenderCapability,
    RenderMode,
    ZarrStoreInventory,
  } from './types/inventory.ts'

  /**
   * @type {{
   *   store: ZarrStoreInventory | null,
   *   layers: MapLayer[],
   *   selectedLayerId: string | null,
   *   onRenderChange: (layerId: string, state: LayerRenderState) => void,
   * }}
   */
  let { store, layers, selectedLayerId, onRenderChange } = $props()

  const activeLayer = $derived.by(() => {
    if (!store) {
      return null
    }
    const picked = selectedLayerId
      ? layers.find(
          (l) =>
            l.layerId === selectedLayerId &&
            l.storeId === store.id &&
            l.variable &&
            l.status === 'ok',
        )
      : null
    if (picked) {
      return picked
    }
    const renderable = layers.filter(
      (l) => l.storeId === store.id && l.variable && l.status === 'ok',
    )
    const primaryVar = Object.entries(store.render_capabilities ?? {}).find(
      ([, c]) => c.primary,
    )?.[0]
    return (
      renderable.find((l) => l.variable === primaryVar) ?? renderable[0] ?? null
    )
  })

  const capability = $derived.by((): RenderCapability | null => {
    if (!activeLayer) {
      return null
    }
    return store?.render_capabilities?.[activeLayer.variable] ?? null
  })

  const bandDim = $derived(
    capability?.extra_dims.find((d) => ['band', 'bands', 'wavelength'].includes(d.name)),
  )

  const rgbChannels = $derived({
    r: activeLayer?.renderState.bandSelection[0] ?? '',
    g: activeLayer?.renderState.bandSelection[1] ?? '',
    b: activeLayer?.renderState.bandSelection[2] ?? '',
  })

  function rgbDefaults(): string[] {
    const labels = bandDim?.labels ?? []
    const fromCap =
      bandDim && capability ? (capability.defaults.sel[bandDim.name] ?? []) : []
    if (fromCap.length >= 3) {
      return fromCap.slice(0, 3)
    }
    return defaultRgbBandSelection(labels)
  }

  function setMode(mode) {
    if (!activeLayer || !capability) {
      return
    }
    const labels = bandDim?.labels ?? []
    let bandSelection = [...activeLayer.renderState.bandSelection]
    if (mode === 'rgb' && bandDim) {
      const defaults = rgbDefaults()
      while (defaults.length < 3 && labels.length > defaults.length) {
        defaults.push(labels[defaults.length])
      }
      bandSelection = defaults.slice(0, 3)
    } else if (mode === 'single' && bandDim) {
      bandSelection = [bandSelection[0] ?? labels[0]].filter(Boolean)
    }
    onRenderChange(activeLayer.layerId, {
      ...activeLayer.renderState,
      mode,
      bandSelection,
    })
  }

  function setSingleBand(label) {
    if (!activeLayer || !capability || !bandDim) {
      return
    }
    onRenderChange(activeLayer.layerId, {
      ...activeLayer.renderState,
      bandSelection: [label],
    })
  }

  function setRgbChannel(channel, label) {
    if (!activeLayer || !capability || !bandDim || !label) {
      return
    }
    const idx = channel === 'r' ? 0 : channel === 'g' ? 1 : 2
    const defaults = rgbDefaults()
    const next = [
      activeLayer.renderState.bandSelection[0] ?? defaults[0] ?? '',
      activeLayer.renderState.bandSelection[1] ?? defaults[1] ?? '',
      activeLayer.renderState.bandSelection[2] ?? defaults[2] ?? '',
    ]
    next[idx] = label
    onRenderChange(activeLayer.layerId, {
      ...activeLayer.renderState,
      bandSelection: next,
    })
  }
</script>

{#if store && capability && activeLayer}
  <div class="viz-panel">
    <p class="hint">
      {activeLayer.variable}
      {#if bandDim}
        · {bandDim.name} ({bandDim.labels.length} values)
      {/if}
    </p>

    <fieldset class="modes">
      <legend>Mode</legend>
      {#each capability.modes as mode (mode)}
        <label class="radio">
          <input
            type="radio"
            name="render-mode"
            value={mode}
            checked={activeLayer.renderState.mode === mode}
            onchange={() => setMode(/** @type {RenderMode} */ (mode))}
          />
          {mode}
        </label>
      {/each}
    </fieldset>

    {#if bandDim && activeLayer.renderState.mode === 'rgb'}
      <div class="bands">
        <p class="subhead">RGB channels</p>
        <div class="rgb-rows">
          {#each [
            { id: 'r', label: 'Red', value: rgbChannels.r },
            { id: 'g', label: 'Green', value: rgbChannels.g },
            { id: 'b', label: 'Blue', value: rgbChannels.b },
          ] as row (row.id)}
            <label class="rgb-row">
              <span class="rgb-tag">{row.label}</span>
              <select
                value={row.value}
                onchange={(e) =>
                  setRgbChannel(/** @type {'r'|'g'|'b'} */ (row.id), e.currentTarget.value)}
              >
                {#each bandDim.labels as label (label)}
                  <option value={label}>{label}</option>
                {/each}
              </select>
            </label>
          {/each}
        </div>
      </div>
    {:else if bandDim && activeLayer.renderState.mode === 'single'}
      <div class="bands">
        <p class="subhead">Band (one)</p>
        <div class="band-grid">
          {#each bandDim.labels as label (label)}
            <button
              type="button"
              class="band-chip"
              class:selected={activeLayer.renderState.bandSelection[0] === label}
              onclick={() => setSingleBand(label)}
            >
              {label}
            </button>
          {/each}
        </div>
      </div>
    {/if}

    {#if capability.legend.length > 0 && activeLayer.renderState.mode === 'categorical'}
      <div class="legend">
        <p class="subhead">Legend (class values)</p>
        <ul>
          {#each capability.legend as entry (entry.value)}
            <li>
              <span class="swatch" style="background: {entry.color}"></span>
              <span class="lbl">{entry.label}</span>
            </li>
          {/each}
        </ul>
      </div>
    {/if}
  </div>
{/if}

<style>
  .viz-panel {
    margin: 0;
    padding: 0;
  }

  .hint,
  .note {
    margin: 0 0 0.5rem;
    font-size: 0.8rem;
    color: var(--muted, #666);
  }

  .modes {
    border: none;
    padding: 0;
    margin: 0 0 0.75rem;
  }

  .modes legend {
    font-size: 0.8rem;
    font-weight: 600;
    margin-bottom: 0.35rem;
  }

  .radio {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    margin-right: 0.75rem;
    font-size: 0.85rem;
  }

  .subhead {
    margin: 0 0 0.35rem;
    font-size: 0.8rem;
    font-weight: 600;
  }

  .rgb-rows {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
    margin-bottom: 0.75rem;
  }

  .rgb-row {
    display: grid;
    grid-template-columns: 3.25rem 1fr;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.8rem;
  }

  .rgb-tag {
    font-weight: 600;
    color: var(--muted, #555);
  }

  .rgb-row select {
    font-size: 0.8rem;
    padding: 0.25rem 0.35rem;
    border-radius: 4px;
    border: 1px solid var(--border);
    background: var(--bg, #fff);
  }

  .band-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
    margin-bottom: 0.75rem;
  }

  .band-chip {
    font-size: 0.75rem;
    padding: 0.2rem 0.45rem;
    border-radius: 4px;
    border: 1px solid var(--border);
    background: var(--chip-bg, #f4f4f5);
    cursor: pointer;
  }

  .band-chip.selected {
    border-color: var(--accent, #2563eb);
    background: color-mix(in srgb, var(--accent, #2563eb) 12%, white);
  }

  .legend ul {
    list-style: none;
    padding: 0;
    margin: 0;
    max-height: 160px;
    overflow: auto;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.25rem 0.5rem;
  }

  .legend li {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    font-size: 0.75rem;
  }

  .swatch {
    width: 12px;
    height: 12px;
    border-radius: 2px;
    border: 1px solid #ccc;
    flex-shrink: 0;
  }
</style>