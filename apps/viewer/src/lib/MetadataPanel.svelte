<script>
  /** @type {{ store: import('./types/inventory.ts').ZarrStoreInventory | null }} */
  let { store } = $props()

  /** @param {string} name */
  function hasTile(name) {
    if (!store) {
      return false
    }
    return Object.prototype.hasOwnProperty.call(store.tile_url_template, name)
  }

  /** @param {number[] | null | undefined} shape */
  function shapeLabel(shape) {
    if (!shape?.length) {
      return '—'
    }
    return shape.join('×')
  }

  /** @param {Record<string, number> | undefined} chunks */
  function chunksLabel(chunks) {
    if (!chunks || !Object.keys(chunks).length) {
      return '—'
    }
    return Object.entries(chunks)
      .map(([d, n]) => `${d}=${n}`)
      .join(', ')
  }

  /** @param {number | null | undefined} bytes */
  function bytesLabel(bytes) {
    if (bytes == null) {
      return '—'
    }
    if (bytes >= 1_000_000) {
      return `${(bytes / 1_000_000).toFixed(2)} MB`
    }
    return `${bytes} B`
  }
</script>

<div class="profile">
  {#if !store}
    <p class="empty">Select a store from the layer list.</p>
  {:else}
    {#if store.status === 'error' && store.error}
      <div class="alert" role="alert">{store.error}</div>
    {/if}

  {@const perf = store.performance}

    <section class="block">
      <h3 class="subhead">Location</h3>
      <dl class="fields">
        <div class="field">
          <dt>Status</dt>
          <dd>
            <span class="badge" class:error={store.status === 'error'}>{store.status}</span>
          </dd>
        </div>
        <div class="field">
          <dt>Store</dt>
          <dd><code>{store.id}</code></dd>
        </div>
        <div class="field">
          <dt>CRS</dt>
          <dd>
            {#if store.crs}
              {store.crs}
            {:else}
              <span class="warn">Unknown CRS</span>
            {/if}
          </dd>
        </div>
        <div class="field">
          <dt>Extent</dt>
          <dd>
            {#if store.extent}
              <code>[{store.extent.bbox.join(', ')}]</code>
            {:else}
              <span class="warn">Extent missing</span>
            {/if}
          </dd>
        </div>
        {#if perf?.pixel_size_m?.x != null || perf?.pixel_size_m?.y != null}
          <div class="field">
            <dt>Pixel (m)</dt>
            <dd>
              x {perf.pixel_size_m?.x ?? '—'}, y {perf.pixel_size_m?.y ?? '—'}
            </dd>
          </div>
        {/if}
        {#if store.time}
          <div class="field">
            <dt>Time</dt>
            <dd>
              dim <code>{store.time.dim}</code>
              {#if store.time.count != null}
                · {store.time.count} steps
              {/if}
              {#if store.time.start}
                · {store.time.start.slice(0, 10)} → {store.time.end?.slice(0, 10) ?? '…'}
              {/if}
            </dd>
          </div>
        {/if}
      </dl>
    </section>

    {#if perf?.perf_windows}
      <section class="block">
        <h3 class="subhead">Reference windows</h3>
        <dl class="fields">
          <div class="field">
            <dt>256 px</dt>
            <dd>{perf.perf_windows.px_256_side_m.toFixed(1)} m ground</dd>
          </div>
          <div class="field">
            <dt>640 m</dt>
            <dd>≈ {perf.perf_windows.m640_square_px} px</dd>
          </div>
        </dl>
      </section>
    {/if}

    {#if perf?.on_disk || perf?.zarr_root}
      <section class="block">
        <h3 class="subhead">Storage</h3>
        <dl class="fields">
          {#if perf.on_disk}
            <div class="field">
              <dt>On disk</dt>
              <dd>
                {perf.on_disk.encoded_mib} MiB · {perf.on_disk.file_count.toLocaleString()} files
              </dd>
            </div>
          {/if}
          {#if perf.zarr_root}
            <div class="field">
              <dt>Format</dt>
              <dd>
                Zarr v{perf.zarr_root.zarr_format ?? '?'}
                {#if perf.zarr_root.consolidated}
                  · consolidated {perf.zarr_root.consolidated}
                {/if}
              </dd>
            </div>
          {/if}
          {#if perf?.open_ms != null}
            <div class="field">
              <dt>Open</dt>
              <dd>{perf.open_ms} ms</dd>
            </div>
          {/if}
        </dl>
      </section>
    {/if}

    {#if perf?.probe && (perf.probe.first_scalar_read_ms != null || perf.probe.first_window_read_ms != null)}
      <section class="block">
        <h3 class="subhead">Read probes</h3>
        <dl class="fields">
          {#if perf.probe.first_scalar_read_ms != null}
            <div class="field">
              <dt>1 pixel</dt>
              <dd>{perf.probe.first_scalar_read_ms} ms</dd>
            </div>
          {/if}
          {#if perf.probe.first_window_read_ms != null}
            <div class="field">
              <dt>256×256</dt>
              <dd>
                {perf.probe.first_window_read_ms} ms ·
                {bytesLabel(perf.probe.first_window_logical_bytes)} logical
              </dd>
            </div>
          {/if}
        </dl>
      </section>
    {/if}

    {#if store.levels?.length}
      <section class="block">
        <h3 class="subhead">Pyramid levels</h3>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Res (m)</th>
                <th>Factor</th>
              </tr>
            </thead>
            <tbody>
              {#each store.levels as lv (lv.name)}
                <tr>
                  <td>{lv.name}</td>
                  <td>{lv.resolution}</td>
                  <td>{lv.factor}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/if}

    {#if perf?.physical_arrays?.length}
      <section class="block">
        <h3 class="subhead">Physical layout</h3>
        <p class="hint">From <code>zarr.json</code> consolidated metadata (outer chunk + shard).</p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Array</th>
                <th>Chunk</th>
                <th>Shard</th>
                <th>Chunks</th>
                <th>Codecs</th>
              </tr>
            </thead>
            <tbody>
              {#each perf.physical_arrays as row (row.name)}
                <tr>
                  <td>{row.name}</td>
                  <td>{shapeLabel(row.chunk_shape)}</td>
                  <td>{shapeLabel(row.shard_inner_chunk_shape)}</td>
                  <td>{row.num_chunks ?? '—'}</td>
                  <td>{(row.codec_names ?? []).join(', ') || '—'}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/if}

    {#if store.variables.length > 0}
      <section class="block">
        <h3 class="subhead">Data variables</h3>
        {#if perf?.primary_variable}
          <p class="hint">Primary (largest): <code>{perf.primary_variable}</code></p>
        {/if}
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Logical</th>
                <th>Chunks</th>
                <th>Nodata</th>
                <th>Tiles</th>
              </tr>
            </thead>
            <tbody>
              {#each store.variables as v (v.name)}
                <tr>
                  <td>
                    {v.name}
                    <span class="muted">{v.dtype} {shapeLabel(v.shape)}</span>
                  </td>
                  <td>{v.logical_mib != null ? `${v.logical_mib} MiB` : '—'}</td>
                  <td>{chunksLabel(v.encoding_chunks)}</td>
                  <td>{v.nodata ?? store.nodata[v.name] ?? '—'}</td>
                  <td>
                    {#if hasTile(v.name)}
                      ok
                    {:else}
                      <span class="warn">no preview</span>
                    {/if}
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/if}
  {/if}
</div>

<style>
  .empty {
    margin: 0;
    font-size: 0.875rem;
    color: var(--text-muted);
  }

  .alert {
    margin: 0 0 0.75rem;
    padding: 0.5rem 0.65rem;
    font-size: 0.8125rem;
    line-height: 1.4;
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 6px;
    color: var(--error);
  }

  .block {
    margin-top: 0.85rem;
  }

  .block:first-of-type {
    margin-top: 0;
  }

  .fields {
    margin: 0;
    display: grid;
    gap: 0.45rem;
  }

  .field {
    display: grid;
    grid-template-columns: 4.75rem 1fr;
    gap: 0.35rem;
    font-size: 0.8125rem;
  }

  dt {
    margin: 0;
    color: var(--text-muted);
  }

  dd {
    margin: 0;
    word-break: break-word;
  }

  code {
    font-size: 0.75rem;
    font-family: ui-monospace, Consolas, monospace;
    background: var(--bg);
    padding: 0.1rem 0.25rem;
    border-radius: 3px;
  }

  .badge {
    font-size: 0.75rem;
    text-transform: uppercase;
  }

  .badge.error {
    color: var(--error);
  }

  .warn {
    color: #b45309;
    font-size: 0.8125rem;
  }

  .muted {
    display: block;
    color: var(--text-muted);
    font-size: 0.6875rem;
  }

  .subhead {
    margin: 0 0 0.35rem;
    font-size: 0.8125rem;
    font-weight: 600;
  }

  .hint {
    margin: 0 0 0.35rem;
    font-size: 0.6875rem;
    color: var(--text-muted);
    line-height: 1.35;
  }

  .table-wrap {
    overflow-x: auto;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.75rem;
  }

  th,
  td {
    border: 1px solid var(--border);
    padding: 0.25rem 0.35rem;
    text-align: left;
    vertical-align: top;
  }

  th {
    background: var(--bg);
    font-weight: 600;
  }
</style>