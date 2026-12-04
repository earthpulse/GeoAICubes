/** Mirrors D2 `ZarrStoreInventory` / list shapes (Step 1 viewer). */

export type StoreStatus = 'ok' | 'error'

export type RenderMode = 'rgb' | 'single' | 'categorical'

export interface InventoryVariable {
  name: string
  dtype: string
  shape: number[]
  logical_mib?: number | null
  encoding_chunks?: Record<string, number>
  nodata?: number | null
  scale_factor?: number | null
  add_offset?: number | null
}

export interface InventoryExtent {
  bbox: [number, number, number, number]
  crs: string
}

export interface InventoryTime {
  dim: string
  values: string[] | null
  start: string | null
  end: string | null
  count: number | null
}

export interface InventoryOnDisk {
  encoded_bytes: number
  encoded_mib: number
  file_count: number
}

export interface InventoryZarrRoot {
  zarr_format?: number | null
  consolidated?: string | null
  root_attrs_keys?: string[]
}

export interface InventoryPerfWindows {
  px_256_side_m: number
  m640_square_px: number
}

export interface InventoryPhysicalArray {
  name: string
  shape?: number[] | null
  dtype?: string | null
  dims?: string[] | null
  chunk_shape?: number[] | null
  shard_inner_chunk_shape?: number[] | null
  num_chunks?: number | null
  fill_value?: number | string | null
  codec_names?: string[]
  compression_detail?: string[]
  logical_bytes_per_inner_chunk?: number | null
}

export interface InventoryProbeTimings {
  first_scalar_read_ms?: number | null
  first_window_read_ms?: number | null
  first_window_logical_bytes?: number | null
}

export interface StorePerformanceProfile {
  on_disk?: InventoryOnDisk | null
  zarr_root?: InventoryZarrRoot | null
  pixel_size_m?: Record<string, number | null>
  perf_windows?: InventoryPerfWindows | null
  primary_variable?: string | null
  physical_arrays?: InventoryPhysicalArray[]
  open_ms?: number | null
  probe?: InventoryProbeTimings | null
}

export interface InventoryLevel {
  name: string
  group: string | null
  resolution: number
  factor: number
}

export interface ExtraDimInfo {
  name: string
  kind: 'nominal' | 'ordinal' | 'datetime'
  labels: string[]
}

export interface RenderDefaults {
  mode: RenderMode
  sel: Record<string, string[]>
  bidx: number[] | null
  rescale: [number, number][]
  colormap_name: string | null
  colormap: Record<number, number[]> | null
}

export interface LegendEntry {
  value: number
  label: string
  color: string
}

export interface RenderCapability {
  modes: RenderMode[]
  variable: string
  extra_dims: ExtraDimInfo[]
  defaults: RenderDefaults
  legend: LegendEntry[]
  primary?: boolean
}

export interface ZarrStoreInventory {
  id: string
  uri: string
  path: string
  status: StoreStatus
  error: string | null
  dims: string[]
  variables: InventoryVariable[]
  crs: string | null
  extent: InventoryExtent | null
  time: InventoryTime | null
  nodata: Record<string, unknown>
  chunks: Record<string, Record<string, number>>
  tile_url_template: Record<string, string>
  render_capabilities: Record<string, RenderCapability>
  levels?: InventoryLevel[]
  performance?: StorePerformanceProfile | null
}

export interface ZarrInventoryList {
  stores: ZarrStoreInventory[]
  count: number
}

export interface LayerRenderState {
  mode: RenderMode
  bandDim: string | null
  bandSelection: string[]
}

/** Derived client model (not in API). */
export interface MapLayer {
  layerId: string
  storeId: string
  variable: string
  tileUrlTemplate: string
  status: StoreStatus
  visible: boolean
  timeIndex: number
  store: ZarrStoreInventory
  renderState: LayerRenderState
  /**
   * When set, this layer renders the change between itself and this target instead
   * of its own imagery. Only ever set on a resolved comparison layer, never on the
   * layer list entries in inventory state.
   */
  changeAgainst?: MapLayer | null
}