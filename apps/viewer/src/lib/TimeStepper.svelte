<script>
  import {
    datetimeLabelsFromStore,
    timeLabelAtIndex,
    validTimeAxisIndices,
  } from './render/timeSelection.ts'

  /** @type {{ store: import('./types/inventory.ts').ZarrStoreInventory, timeIndex: number, onChange: (index: number) => void }} */
  let { store, timeIndex, onChange } = $props()

  const time = $derived(store.time)
  const axisIndices = $derived(validTimeAxisIndices(store))
  const show = $derived(
    time != null &&
      (time.count ?? 0) > 1 &&
      ((time.values?.length ?? 0) > 1 || (time.count ?? 0) > 1 || axisIndices.length > 1),
  )

  const stepPos = $derived.by(() => {
    const pos = axisIndices.indexOf(timeIndex)
    if (pos >= 0) {
      return pos
    }
    return 0
  })

  const maxStepPos = $derived(Math.max(0, axisIndices.length - 1))

  const label = $derived.by(() => {
    const cap = Object.values(store.render_capabilities ?? {})[0]
    const fromAxis = timeLabelAtIndex(store, cap, timeIndex)
    if (fromAxis) {
      return fromAxis
    }
    const labels = datetimeLabelsFromStore(store)
    if (labels && labels[timeIndex]) {
      return labels[timeIndex]
    }
    return `Step ${stepPos + 1} / ${axisIndices.length}`
  })

  function setStepPos(pos) {
    const idx = axisIndices[Math.min(maxStepPos, Math.max(0, pos))]
    if (idx !== undefined) {
      onChange(idx)
    }
  }
</script>

{#if show && time}
  <div class="time-stepper">
    <p class="time-label">{label}</p>
    <div class="controls">
      <button
        type="button"
        disabled={stepPos <= 0}
        onclick={() => setStepPos(stepPos - 1)}
        aria-label="Previous time step"
      >
        ‹
      </button>
      <input
        type="range"
        min="0"
        max={maxStepPos}
        value={stepPos}
        oninput={(e) => setStepPos(Number(e.currentTarget.value))}
      />
      <button
        type="button"
        disabled={stepPos >= maxStepPos}
        onclick={() => setStepPos(stepPos + 1)}
        aria-label="Next time step"
      >
        ›
      </button>
    </div>
  </div>
{/if}

<style>
  .time-label {
    margin: 0 0 0.35rem;
    font-size: 0.75rem;
    color: var(--text-muted);
    word-break: break-all;
  }

  .controls {
    display: flex;
    align-items: center;
    gap: 0.35rem;
  }

  .controls button {
    width: 1.75rem;
    height: 1.75rem;
    border: 1px solid var(--border);
    border-radius: 4px;
    background: var(--surface);
    cursor: pointer;
    font-size: 1.1rem;
    line-height: 1;
  }

  .controls button:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .controls input[type='range'] {
    flex: 1;
  }
</style>