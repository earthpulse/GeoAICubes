<script>
  /** @type {{ title: string, open?: boolean, children: import('svelte').Snippet }} */
  let { title, open = $bindable(true), children } = $props()

  const panelId = $derived(`accordion-${title.toLowerCase().replace(/\s+/g, '-')}`)
</script>

<section class="accordion">
  <h2 class="accordion-heading">
    <button
      type="button"
      class="accordion-trigger"
      aria-expanded={open}
      aria-controls={panelId}
      onclick={() => (open = !open)}
    >
      <span>{title}</span>
      <span class="chevron" class:open aria-hidden="true">›</span>
    </button>
  </h2>
  {#if open}
    <div class="accordion-panel" id={panelId}>
      {@render children()}
    </div>
  {/if}
</section>

<style>
  .accordion {
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--bg);
    overflow: hidden;
  }

  .accordion-heading {
    margin: 0;
    font-size: inherit;
    font-weight: inherit;
  }

  .accordion-trigger {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    width: 100%;
    margin: 0;
    padding: 0.5rem 0.65rem;
    border: none;
    background: var(--surface);
    font: inherit;
    font-size: 0.875rem;
    font-weight: 600;
    color: var(--text-h);
    text-align: left;
    cursor: pointer;
  }

  .accordion-trigger:hover {
    background: color-mix(in srgb, var(--surface) 85%, var(--border));
  }

  .chevron {
    display: inline-block;
    font-size: 1.1rem;
    line-height: 1;
    color: var(--text-muted);
    transform: rotate(90deg);
    transition: transform 0.15s ease;
  }

  .chevron.open {
    transform: rotate(-90deg);
  }

  .accordion-panel {
    padding: 0.65rem;
    border-top: 1px solid var(--border);
  }

  .accordion-panel :global(> :first-child) {
    margin-top: 0;
  }

  .accordion-panel :global(> :last-child) {
    margin-bottom: 0;
  }
</style>