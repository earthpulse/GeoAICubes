import type { RenderCapability, ZarrStoreInventory } from '../types/inventory.ts'

function isValidTimeLabel(label: string): boolean {
  const t = label.trim()
  return t.length > 0 && t !== 'NaT'
}

/** Datetime coordinate labels from render capabilities (full axis, not inventory-truncated). */
export function datetimeLabelsFromStore(store: ZarrStoreInventory): string[] | null {
  const values = store.time?.values
  if (values?.length) {
    return values
  }
  for (const cap of Object.values(store.render_capabilities ?? {})) {
    const dim = cap.extra_dims.find((d) => d.kind === 'datetime')
    if (dim?.labels.length) {
      return dim.labels
    }
  }
  return null
}

export function validTimeAxisIndices(store: ZarrStoreInventory): number[] {
  const labels = datetimeLabelsFromStore(store)
  if (!labels) {
    const count = store.time?.count ?? 1
    return count > 1 ? Array.from({ length: count }, (_, i) => i) : [0]
  }
  const indices = labels
    .map((lab, i) => (isValidTimeLabel(lab) ? i : -1))
    .filter((i) => i >= 0)
  return indices.length > 0 ? indices : [0]
}

export function timeDimNameFromCap(cap: RenderCapability): string | null {
  const found = cap.extra_dims.find((d) => d.kind === 'datetime')
  return found?.name ?? null
}

export function timeLabelAtIndex(
  store: ZarrStoreInventory,
  cap: RenderCapability | undefined,
  timeIndex: number,
): string | null {
  const labels = datetimeLabelsFromStore(store)
  if (labels && labels.length > timeIndex) {
    const lab = labels[timeIndex]
    return isValidTimeLabel(lab) ? lab : null
  }
  if (store.time?.start && timeIndex === 0) {
    return store.time.start
  }
  return null
}