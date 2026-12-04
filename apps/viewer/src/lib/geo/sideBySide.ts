import L from 'leaflet'

export type SideBySideHandle = {
  remove: () => void
}

/**
 * Swipe divider between two compare panes.
 *
 * Both panes are clipped with the legacy `clip: rect(...)` property, not
 * `clip-path`. Leaflet panes are positioned containers with no intrinsic size, so
 * `clip-path: inset()` resolves against a 0x0 reference box and hides every tile in
 * the pane - the map renders blank. `rect()` is expressed in *layer* coordinates
 * (relative to the pane's origin, which is layer point 0,0), so it clips correctly
 * and keeps following pans and zooms.
 */
export function attachSideBySide(
  map: L.Map,
  leftPane: HTMLElement,
  rightPane: HTMLElement,
): SideBySideHandle {
  const wrapper = L.DomUtil.create('div', 'leaflet-sbs') as HTMLDivElement
  const divider = L.DomUtil.create('div', 'leaflet-sbs-divider') as HTMLDivElement
  divider.setAttribute('role', 'slider')
  divider.setAttribute('aria-label', 'Compare layer split position')
  divider.setAttribute('aria-valuemin', '0')
  divider.setAttribute('aria-valuemax', '100')
  divider.setAttribute('tabindex', '0')
  wrapper.appendChild(divider)
  map.getContainer().appendChild(wrapper)

  let pct = 50
  /** @type {number | null} */
  let dragPointerId = null
  /** @type {number | null} */
  let dragStartX = null
  /** @type {number | null} */
  let dragStartPct = null

  function applyClip() {
    const size = map.getSize()
    if (size.x <= 0 || size.y <= 0) {
      return
    }
    const nw = map.containerPointToLayerPoint([0, 0])
    const se = map.containerPointToLayerPoint([size.x, size.y])
    const clipX = nw.x + (pct / 100) * (se.x - nw.x)

    leftPane.style.clip = `rect(${nw.y}px, ${clipX}px, ${se.y}px, ${nw.x}px)`
    rightPane.style.clip = `rect(${nw.y}px, ${se.x}px, ${se.y}px, ${clipX}px)`

    divider.style.left = `${pct}%`
    divider.setAttribute('aria-valuenow', String(Math.round(pct)))
  }

  function setPct(next: number) {
    pct = Math.max(0, Math.min(100, next))
    applyClip()
  }

  function pctFromClientX(clientX: number) {
    const rect = map.getContainer().getBoundingClientRect()
    return ((clientX - rect.left) / rect.width) * 100
  }

  function onDividerPointerDown(e: PointerEvent) {
    if (e.button !== 0) {
      return
    }
    dragPointerId = e.pointerId
    dragStartX = e.clientX
    dragStartPct = pct
    divider.setPointerCapture(e.pointerId)
    e.preventDefault()
    e.stopPropagation()
  }

  function onDividerPointerMove(e: PointerEvent) {
    if (dragPointerId !== e.pointerId || dragStartX == null || dragStartPct == null) {
      return
    }
    const rect = map.getContainer().getBoundingClientRect()
    setPct(dragStartPct + ((e.clientX - dragStartX) / rect.width) * 100)
    e.preventDefault()
  }

  function onDividerPointerUp(e: PointerEvent) {
    if (dragPointerId !== e.pointerId) {
      return
    }
    if (divider.hasPointerCapture(e.pointerId)) {
      divider.releasePointerCapture(e.pointerId)
    }
    dragPointerId = null
    dragStartX = null
    dragStartPct = null
  }

  function onDividerKeyDown(e: KeyboardEvent) {
    const step = e.shiftKey ? 5 : 1
    if (e.key === 'ArrowLeft') {
      setPct(pct - step)
      e.preventDefault()
    } else if (e.key === 'ArrowRight') {
      setPct(pct + step)
      e.preventDefault()
    }
  }

  function onDividerDblClick(e: MouseEvent) {
    setPct(pctFromClientX(e.clientX))
    e.stopPropagation()
  }

  divider.addEventListener('pointerdown', onDividerPointerDown)
  divider.addEventListener('pointermove', onDividerPointerMove)
  divider.addEventListener('pointerup', onDividerPointerUp)
  divider.addEventListener('pointercancel', onDividerPointerUp)
  divider.addEventListener('keydown', onDividerKeyDown)
  divider.addEventListener('dblclick', onDividerDblClick)

  // Pan and zoom change layer coordinates, so the rect is recomputed on every move.
  const onMapChange = () => applyClip()
  map.on('move', onMapChange)
  map.on('zoom', onMapChange)
  map.on('viewreset', onMapChange)
  map.on('resize', onMapChange)

  applyClip()
  queueMicrotask(applyClip)

  return {
    remove() {
      divider.removeEventListener('pointerdown', onDividerPointerDown)
      divider.removeEventListener('pointermove', onDividerPointerMove)
      divider.removeEventListener('pointerup', onDividerPointerUp)
      divider.removeEventListener('pointercancel', onDividerPointerUp)
      divider.removeEventListener('keydown', onDividerKeyDown)
      divider.removeEventListener('dblclick', onDividerDblClick)
      map.off('move', onMapChange)
      map.off('zoom', onMapChange)
      map.off('viewreset', onMapChange)
      map.off('resize', onMapChange)
      leftPane.style.clip = ''
      rightPane.style.clip = ''
      wrapper.remove()
    },
  }
}