<script>
  /**
   * One layer picker. In compare mode two of these exist side by side, so each side
   * picks its own layer independently.
   *
   * @type {{
   *   title: string,
   *   layers: import('./types/inventory.ts').MapLayer[],
   *   selectedLayerId: string | null,
   *   otherSelectedLayerId?: string | null,
   *   onSelect: (layerId: string) => void,
   *   onFocus?: () => void,
   * }}
   */
  let {
    title,
    layers,
    selectedLayerId,
    otherSelectedLayerId = null,
    onSelect,
    onFocus,
  } = $props()

  /** @param {import('./types/inventory.ts').MapLayer} layer */
  function rowLabel(layer) {
    if (!layer.variable) {
      return layer.storeId
    }
    const sameStore = layers.filter(
      (l) => l.storeId === layer.storeId && l.variable,
    )
    if (sameStore.length > 1) {
      return `${layer.storeId} · ${layer.variable}`
    }
    return layer.storeId
  }

  /** @param {string | null | undefined} err */
  function truncateError(err) {
    if (!err) {
      return ''
    }
    return err.length > 80 ? `${err.slice(0, 77)}…` : err
  }
</script>

<section class="layer-list" aria-labelledby={`layer-list-${title}`}>
  <h2 id={`layer-list-${title}`}>{title}</h2>
  {#if layers.length === 0}
    <p class="empty">No stores in inventory.</p>
  {:else}
    <ul class="rows">
      {#each layers as layer (layer.layerId)}
        <li
          class:selected={layer.layerId === selectedLayerId}
          class:on-other-side={layer.layerId === otherSelectedLayerId}
          class:placeholder={!layer.variable}
        >
          <button
            type="button"
            class="row-main"
            aria-pressed={layer.layerId === selectedLayerId}
            onclick={() => {
              onFocus?.()
              onSelect(layer.layerId)
            }}
          >
            <span class="row-label">{rowLabel(layer)}</span>
            <span class="badge" class:error={layer.status === 'error'}>
              {layer.status}
            </span>
          </button>
          {#if layer.status === 'error' && layer.store.error}
            <p class="row-error" title={layer.store.error}>
              {truncateError(layer.store.error)}
            </p>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</section>

<style>
  .layer-list h2 {
    margin: 0 0 0.5rem;
    font-size: 0.9375rem;
    font-weight: 600;
    color: var(--text-h);
  }

  .empty {
    margin: 0;
    font-size: 0.875rem;
    color: var(--text-muted);
  }

  .rows {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    max-height: 220px;
    overflow-y: auto;
  }

  li {
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 0.35rem 0.5rem;
    background: var(--bg);
  }

  li.selected {
    border-color: var(--accent);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 35%, transparent);
  }

  /* Also chosen on the opposite side: still selectable, just marked. */
  li.on-other-side .row-label::after {
    content: ' ·';
    color: var(--text-muted);
  }

  li.placeholder {
    opacity: 0.95;
  }

  .row-main {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    width: 100%;
    padding: 0;
    border: none;
    background: none;
    font: inherit;
    text-align: left;
    cursor: pointer;
    color: var(--text);
  }

  .row-label {
    font-size: 0.8125rem;
    word-break: break-all;
    flex: 1;
  }

  .badge {
    font-size: 0.6875rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 0.1rem 0.35rem;
    border-radius: 4px;
    background: #e2e8f0;
    color: #334155;
    flex-shrink: 0;
  }

  .badge.error {
    background: #fee2e2;
    color: var(--error);
  }

  .row-error {
    margin: 0.25rem 0 0;
    font-size: 0.75rem;
    color: var(--error);
    line-height: 1.3;
  }
</style>