<script>
  import { timeLabelAtIndex } from './render/timeSelection.ts'

  /**
   * Per-side change detection controls.
   *
   * One side keeps showing its own imagery; selecting a target here swaps *this*
   * side's tiles for a 0/1 diff against that target. The other side of the compare
   * view is never touched, which is what makes "change on the left, raw image on the
   * right" the natural way to read it.
   *
   * The target's time and bands are editable because the most useful comparison is
   * the same store against itself at two dates, and that needs two time selectors.
   *
   * @type {{
   *   layers: import('./types/inventory.ts').MapLayer[],
   *   layer: import('./types/inventory.ts').MapLayer | null,
   *   change: import('./state/inventory.svelte.ts').ChangeTarget | null,
   *   onChangeTarget: (layerId: string | null) => void,
   *   onChangeTime: (index: number) => void,
   *   onToggle: () => void,
   * }}
   */
  let {
    layers,
    layer,
    change,
    onChangeTarget,
    onChangeTime,
    onToggle,
  } = $props()

  const renderable = $derived(
    layers.filter((l) => l.status === 'ok' && l.variable && l.tileUrlTemplate),
  )

  const target = $derived.by(() => {
    if (!change) {
      return null
    }
    return layers.find((l) => l.layerId === change.layerId) ?? null
  })

  const targetTime = $derived.by(() => {
    if (!target || !change) {
      return []
    }
    const values = target.store.time?.values ?? []
    const count = target.store.time?.count ?? 0
    if (count <= 1 && values.length <= 1) {
      return []
    }
    const cap = target.store.render_capabilities?.[target.variable]
    return Array.from({ length: Math.max(count, values.length) }, (_, i) => ({
      index: i,
      label: timeLabelAtIndex(target.store, cap, i) ?? `Step ${i + 1}`,
    }))
  })

  const sameStore = $derived(Boolean(target && layer && target.storeId === layer.storeId))

  const showChange = $derived(Boolean(change?.enabled))
</script>

<section class="change-panel" aria-labelledby="change-heading">
  <h2 id="change-heading">Change detection</h2>

  <label class="field">
    <span class="field-label">Highlight change against</span>
    <select
      value={change?.layerId ?? ''}
      onchange={(e) => onChangeTarget(e.currentTarget.value || null)}
    >
      <option value="">Off — show imagery</option>
      {#each renderable as candidate (candidate.layerId)}
        <option value={candidate.layerId}>
          {candidate.storeId}
          {#if candidate.variable}· {candidate.variable}{/if}
        </option>
      {/each}
    </select>
  </label>

  <!--
    The toggle sits under the picker and is disabled until a target exists: with no
    target there is nothing to show, and enabling it would mean diffing a layer
    against itself. `role="switch"` rather than a pair of buttons so the two states
    read as one control rather than two choices.
  -->
  <div class="switch-row">
    <button
      type="button"
      class="switch"
      class:on={showChange}
      role="switch"
      aria-checked={showChange}
      aria-controls="change-summary"
      disabled={!target}
      onclick={onToggle}
    >
      <span class="track" aria-hidden="true"><span class="knob"></span></span>
      <span class="switch-label">{showChange ? 'Change' : 'Layer'}</span>
    </button>
    <span class="switch-hint" id="change-summary">
      {#if !target}
        Pick a target first
      {:else if showChange}
        Showing change
      {:else}
        Showing layer
      {/if}
    </span>
  </div>

  {#if target && change}
    {#if targetTime.length > 1}
      <label class="field">
        <span class="field-label">Target date</span>
        <select
          value={String(change.timeIndex)}
          onchange={(e) => onChangeTime(Number(e.currentTarget.value))}
        >
          {#each targetTime as step (step.index)}
            <option value={String(step.index)}>{step.label}</option>
          {/each}
        </select>
      </label>
    {/if}

    <p class="hint">
      Red marks pixels where the two differ. Transparent means unchanged, out of
      coverage, or a background class on either side — those are not reclassifications.
    </p>

    {#if !sameStore}
      <!--
        Different stores may sit on different native grids, so the same polygon edge
        lands a pixel apart and reads as change. The API picks the closest shared
        resolution, but it cannot make two grids identical.
      -->
      <p class="hint warn">
        Different stores: expect faint outlines along class boundaries, which are
        resampling artefacts rather than real change.
      </p>
    {/if}
  {/if}
</section>

<style>
  .change-panel {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .change-panel h2 {
    margin: 0;
    font-size: 0.8125rem;
    font-weight: 600;
    color: var(--text-h);
  }

  .field {
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
  }

  .field-label {
    font-size: 0.7rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .field select {
    font-size: 0.8rem;
    padding: 0.3rem 0.35rem;
    border-radius: 4px;
    border: 1px solid var(--border);
    background: var(--bg, #fff);
    color: var(--text);
  }

  .hint {
    margin: 0;
    font-size: 0.72rem;
    color: var(--text-muted);
    line-height: 1.35;
  }

  .hint.warn {
    color: var(--warn, #b45309);
  }

  .switch-row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .switch {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0;
    border: none;
    background: none;
    cursor: pointer;
    font-size: 0.78rem;
    color: var(--text);
  }

  .switch:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }

  /* The track carries the state colour; the knob only slides, so the "off" look is a
     neutral border rather than a second palette. */
  .track {
    position: relative;
    width: 28px;
    height: 16px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--chip-bg, #f4f4f5);
    transition: background 120ms ease, border-color 120ms ease;
    flex-shrink: 0;
  }

  .knob {
    position: absolute;
    top: 1px;
    left: 1px;
    width: 12px;
    height: 12px;
    border-radius: 50%;
    background: #fff;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
    transition: transform 120ms ease;
  }

  .switch.on .track {
    border-color: var(--accent, #2563eb);
    background: var(--accent, #2563eb);
  }

  .switch.on .knob {
    transform: translateX(12px);
  }

  .switch-label {
    font-weight: 600;
  }

  .switch-hint {
    font-size: 0.7rem;
    color: var(--text-muted);
  }

  /* Keep the control keyboard-visible without a visible ring on mouse clicks. */
  .switch:focus-visible {
    outline: 2px solid var(--accent, #2563eb);
    outline-offset: 2px;
    border-radius: 4px;
  }
</style>
