# GeoAICubes performance review and benchmark plan

**Decision for the project.** Keep the supplied Zarr as the reference for scientific values and standard Xarray access. Test whether a different layout earns its place for a particular operation. The three most informative comparisons are a field NDVI series across dates, a map viewport over the orthophoto or a classified layer, and a training epoch reading the same labelled samples from cloud storage. Each rewards a different pattern of reads.

This is a study design for D1.3 (access and processing), D2.2 (offline AI), and D2.1/D2.3 (viewer and API). All dimensions, repetitions and worker counts below are proposed starting settings. The performance results and service limits are to be measured on the agreed demo subset and deployment hardware.

## 1. Data to test

| ICGC input | Representative question | What to freeze before timing |
|---|---|---|
| Sentinel-2 cube for 2024–2025, published at 10 m and 1.19 GB | How quickly can a user move between dates, request RGB, or obtain a field's NDVI history? | Actual timestamps and band names, scale/offset, mask and valid counts, chunk layout, dtype and grid |
| 2024 orthophoto cube, published at 25 cm and 32.9 GB | What happens when a user zooms from a landscape to individual parcels? | Native bands and resolution, an interior crop and a boundary crop, available pyramid levels and output tile grid |
| 2023 land-cover reference, derived RF and neural predictions, and 2024–2025 change | Can the viewer draw a small changed area without losing it or altering its class? Can training retrieve matching labels efficiently? | Source or model version, class codes and palette, nodata, label date, grid alignment, spatial split and change references |
| Two crop-field ROIs and the published extent geometry | Can another team repeat the same field query? | Geometry IDs and hashes, CRS, rasterisation rule, pixel windows and valid dates. Intersect each ROI with actual array bounds. |

ICGC provides an access notebook, two field geometries and an extent GeoJSON. Start with these and the D1.1 inventory. Derive bounds from the coordinates, transform and extent geometry. The product page's printed southern northing is inconsistent with its northern northing. Check whether the delivery is directly chunk-addressable or packaged for bulk download. Time bulk acquisition separately if unpacking or staging is necessary. [ICGC product, files and notebook][1]

Use two types of spatial comparison. A 256 × 256 window exercises the same number of pixels at both resolutions, but covers 2.56 km per side in Sentinel-2 and only 64 m in the ortho. A 640 m square covers 64 × 64 and 2,560 × 2,560 pixels, respectively. Use the first to compare storage access and the second to estimate the cost of a user's map selection. Compare formats only within the same source and grid.

## 2. What the formats buy us

| Representation | Strength | Cost or limitation | Fair baseline for this project |
|---|---|---|---|
| Conventional GeoTIFF (.tif) | Georeferenced single-file delivery, familiar GIS tools, straightforward full-scene reads and exports | Strips can force a small window to decode whole scanline groups. TIFF may also be tiled and may have overviews. The filename reveals neither property. | Create a lossless striped file per date. Add a tiled GeoTIFF with matching block size if attributing a gain specifically to COG layout. |
| Cloud Optimized GeoTIFF (COG, also .tif) | A GeoTIFF layout designed for selective HTTP byte-range access. Internal tiles serve spatial windows and reduced-resolution overviews serve zoomed-out maps. | Small reads still touch entire compressed blocks. Temporal queries across one file per date incur multiple opens. Overviews add build time and bytes. Updating one region can require rebuilding the affected asset. | One lossless multiband COG per date on the same grid, initially 512 × 512 blocks. Record interleave and overview pyramid. For labels and predictions, use a class-preserving pyramid. |
| Native ICGC Zarr | Named variables and dimensions through Xarray. Spatial, band and date selections can address chunks independently. This is the project's access baseline. | Many small chunks or metadata objects can make remote latency dominate. Large chunks over-read small selections. Performance depends on the reader, the storage backend and physical layout. | Inspect format version, dimension order, chunks per variable, codecs, fill values, metadata organisation and available scales. First time the dataset exactly as supplied. |
| Rechunked Zarr | A temporal chunk can amortise field-series reads. Spatial chunks can serve chips. Separate band arrays let a reader fetch only the variables it uses. | Conversion, duplicated storage, ingest/update and extra clients to validate. A long time chunk can be expensive when users scrub one date at a time. A pyramid requires explicitly generated levels and a compatible reader. | Test one spatial and one time-oriented layout on the demo AOI only. If using Zarr v3 sharding, record both inner read chunk and outer shard shapes and verify range reads on the chosen backend. |

A storage block, a Dask task, a training chip and a map tile are four different units. For example, one aligned 256 × 256 single-band chip inside one 512 × 512 compressed block requires decoding four times its useful pixels. If it crosses both block boundaries, four blocks can raise that to sixteen times. Compression, interleave, cache reuse and HTTP read-ahead then determine the bytes sent over the wire. A single-band request inside a pixel-interleaved multiband block may decode other bands too. This is why both pixels decoded and bytes transferred belong in the report. [OGC COG standard][2] · [GDAL COG driver][3] · [Rasterio windowed I/O][4] · [Zarr performance guide][5]

**Control the comparison in two passes.** For attribution, match dtype, lossless codec family and level where supported, blocks, bands, resolution and overview levels. Record predictor, shuffle and any unavoidable differences. For deployment, let each candidate use its best supported configuration and report the build cost. Comparing a pyramided COG with a single-resolution Zarr answers whether the proposed *serving stacks* differ. Add equivalent Zarr levels or disable COG overviews in a diagnostic run to separate the pyramid effect. [OGC evaluation and methodology][6]

**First layouts to try.** For separate band variables with dimensions (time, y, x), try (1, 256, 256) and (min(8, available dates), 256, 256). Keeping the spatial shape fixed isolates time depth. For a spatial sensitivity run use (1, 512, 512). If bands share an array, add the band dimension explicitly and compare one band per chunk with the band group used by the model. For the ortho use its actual dimensions. Group Dask tasks over aligned multiples of physical chunks for larger reductions. Capture both layouts. Adjusting Dask's in-memory chunking alone leaves the stored data unchanged. [Xarray open options][7] · [Dask array best practices][8]

## 3. Controlled I/O and processing experiments

Use a fixed manifest of windows, dates, bands and expected outputs. Run a copy with identical bytes on local SSD and on a named HTTP range or S3-compatible endpoint, ideally with compute in the same region. Separately time the native ICGC access path for the end-user experience. Capture network location, RTT and effective transfer rate. A local object-store emulator can test client behaviour, but its results describe that deployment only. For a remote COG, issue a small range GET and verify HTTP 206, Content-Range and body length. Header advertising alone is insufficient. [GDAL network filesystems][9]

| ID | Operation and fixed selection | Comparisons | Primary measures |
|---|---|---|---|
| I0 | Discover/open a known asset, then force the first valid pixel read | Known href vs catalogue discovery, native Zarr metadata as supplied vs consolidated where supported, COG per-date open. Time discovery, open and first data separately. | ms to open and first value, metadata requests and bytes |
| I1 | One date, 256² and 1024² windows. Replay interior aligned, deliberately boundary-crossing and edge windows for one band and for RGB. | Native/rechunked Zarr, striped TIFF and COG. Same reader settings within each stack. | ms/window, useful MiB/s, wire bytes, blocks/chunks touched, peak memory |
| I2 | Scan the same demo area in block order and seeded random order. Run each order with 1 and 4 workers. | Local vs remote at each setting. Keep the request list fixed. Add 2 and 8 workers only to locate the saturation point. | Total wall time, windows/s, speedup, CPU, peak memory, retries |
| I3 | Point series and a field polygon across 1, 4 and all valid dates. Read red and NIR, mask nodata and zero denominators, compute per-pixel NDVI and then per-date field mean and valid count. | Same field on native Zarr, time-oriented Zarr and per-date COGs. Run the second ICGC field as a held-out query. | ms/series, bytes and requests/date, valid counts and maximum absolute NDVI difference |
| I4 | Build each representation from the same local source. Then write a new date or replace a corrected date on a private demo copy. | Local and cloud destinations, serial vs 4 workers. Use disjoint files for COG, disjoint chunks or whole shards for Zarr. Compare serial streaming with independent parallel writes. | Time to completed reopenable output, useful MiB/s, PUTs, stored bytes incl. indexes/overviews, object count, temporary disk and peak RAM |
| I5 | Export a native-resolution AOI/date to GeoTIFF and the I3 series to CSV via the shared processing library. Repeat through the API. | Small, medium and near-limit selection. Separate compute, encode, upload/download and reopen. | End-to-end seconds, output bytes, peak RAM, valid pixels/rows, consistency across clients |

For cloud writes, measure local encode time plus staging/upload/finalisation, and report the total even when the driver requires a temporary file. For updates, assign each parallel writer exclusive ownership of its compressed write units. A coordinator creates metadata, validates the completed version and exposes it after all workers finish. Test reopening after a failed write and one retry on the demo copy. Check unchanged dates and the corrected date against the reference. This matters for sharded Zarr, where concurrent writers can otherwise change the same shard. [Xarray write semantics and region safety][10] · [Zarr chunks and shards][11]

Force lazy arrays with a completed read or compute inside the timed boundary. Include masks and coordinate decoding consistently. Report sequential access **order** independently of worker **concurrency**. Cap nested GDAL, Dask, codec and numerical-library threads to a declared CPU budget. A four-process test that silently starts extra thread pools cannot isolate the effect of four readers.

## 4. AI training from cloud rasters

There are two different jobs here. The Random Forest consumes rows of features. The neural network consumes batches of spatial chips with matching labels. Run the same IDs, split, dates, preprocessing and valid-sample rules across competing storage layouts within each job. Use spatially separated train/validation blocks. Keep overlapping chips and repeated dates of the same location on one side of the split. Audit stable/changed areas before treating 2023 labels as truth for 2024–2025 imagery.

| ID | What to run | What the result tells us |
|---|---|---|
| A1 · Random Forest | Freeze a stratified manifest of labelled pixels and dates with feature definitions. Compare remote point-by-point extraction, the identical rows grouped by spatial block/date, and a local feature table built once (e.g. Parquet). Restore the same row order before fitting the fixed RF. Measure extraction, table build/read, fit and total separately. | Valid rows/s, requests and wire bytes per 1,000 rows, matrix and peak process-tree RAM, total time for first fit and repeated fits. Check feature-row hashes or tolerances, labels, class counts and held-out macro-F1. |
| A2 · Neural loader | Replay a fixed chip list (start at 256², fixed bands/time depth and batch size). Compare direct reads from COG and Zarr with identical seeded order, then coalesce reads within each batch and restore sample order. Include staged local chips or a local cube as a repeat-epoch control. Time both the first and later epochs. | First-batch latency, steady chips/s, p95 batch wait, requests/chip, bytes/chip and host RAM. The materialised control estimates how much epoch time is recoverable by improving the remote path. |
| A3 · End-to-end training | Run the same lightweight network for a fixed number of optimiser steps. Compare remote, staged local and an in-memory batch replay of the same shapes as a compute ceiling. Start with 0 and 4 loader workers, then vary prefetch depth if the accelerator waits. Record cache build and transfer. | Steps/s, seconds/epoch, fraction of step time blocked waiting for the next batch, GPU utilisation and peak VRAM if available, total training cost. Validate sample coverage and held-out per-class F1/macro-F1 for actual training runs. |

**How to interpret the AI results.** If block grouping cuts RF extraction time but RF fitting dominates total time, report the gain to feature preparation and the smaller gain to the complete job. The standard scikit-learn RandomForestClassifier fits a training matrix. Budget memory for the matrix, model and workers. For neural training, a larger loader-only gain is meaningful only to the extent that it shortens training or lowers cost. Pin the model, device, batch size, augmentations, seeds, optimiser and number of samples. Synchronise device timing at measurement boundaries. If locality is tested by *changing* the training order, treat it as a separate strategy and recheck class balance by batch and held-out quality. The deployable viewer serves precomputed predictions on CPU. [Scikit-learn Random Forest][12] · [PyTorch DataLoader][13] · [TorchGeo sampling strategies][14]

## 5. Visualisation and tiles

Use the actual viewer path. Time source lookup/read → overview selection and reprojection → styling → image encoding → response → painted viewport. Test a 256 px XYZ tile, then a 512 px response covering the same geographic footprint at twice the output resolution. Also replay an identical viewport at the same device pixel ratio for a fair UX comparison. A browser tile, the COG block, and the Zarr chunk can all have different sizes. [TiTiler tile request parameters][15]

| ID | Viewer scenario | Variants and correctness checks |
|---|---|---|
| V1 · Single band and RGB | Pan the ortho, scrub a Sentinel-2 date, switch between one band, RGB and on-demand red/NIR NDVI. Replay the same tile coordinates at overview, intermediate and near-native zoom. | Compare native Zarr, a matched Zarr pyramid if available, and COG overviews. Use the same renderer, output codec and quality for the source comparison. Then compare PNG with a lossy imagery encoding for RGB only. Verify band order, nodata transparency and agreement with reference pixels. |
| V2 · Stretch | Render the same adjacent tiles with a fixed physical range, stored layer-wide 2nd–98th percentile limits, and per-request percentiles. Save masks and the sample used to estimate limits. | Measure statistics lookup/computation separately. Compare clipping fraction, colour assigned to a fixed reference value, tile seams and temporal flicker. A consistent stretch across dates makes a visual change interpretable. Record whether statistics were built offline and their build cost. |
| V3 · Stride and zoom | Compare every kth source pixel (k = 2, 4) with a resampled read or prebuilt overview of the same extent, same output grid and size. Include a high-frequency patch such as a road or field boundary. | Time I/O and decoding as well as rendering. Striding after a full read may save no network traffic. Compare continuous output with an area-averaged reference using MAE, and inspect aliasing. If “stride” means chip step, separately test 256 px chips at steps 256 and 128, and report overlap and unique pixels/s. |
| V4 · Categorical maps | Render reference land cover, both predictions and change via a fixed code-to-colour mapping. Compare nearest and mode overviews on a parcel boundary and a thin or rare changed feature. | Nearest preserves sampled codes. Mode shows the majority and can hide small classes. Use lossless palette or RGBA PNG, a documented tie/nodata rule, and no continuous stretch. Verify the allowed codes, transparency and legend, then measure per-class area share vs native coverage and rare-feature retention at each zoom. Pixel inspection returns the native value. |
| V5 · User experience | Replay one fixed browser viewport, a one-tile pan, zoom and date switch. Compare first visit, warm source cache, and rendered-tile cache hit. Repeat at 1 and 8 simultaneous users on the CPU deployment. | Record server p50/p95 ms/tile, tiles/s, transferred response bytes, errors, cache hits, first painted data tile and time until all visible data tiles settle. Keep viewport, tile list, device, network and zoom constant. Include data version, date, bands, style/stretch, tile grid and resampling in cache keys. |

For coarse NDVI displays, specify the scientific reference. Averaging native NDVI and computing NDVI after averaging red and NIR generally produce different values. Pick one meaning for the layer and use it in all implementations. Retain native-resolution values for analysis and export. A categorical overview can contain only valid classes and still hide every narrow changed parcel, so test both code validity and feature retention. [TiTiler rendering][16] · [GDAL overview resampling][17]

## 6. Measurement and reporting rules

| Metric | Calculation or collection |
|---|---|
| User latency and variability | Monotonic wall clock. Record one row per operation. Pilot with 5 independent repeats and report median, range and individual times. For tile/patch tails, collect at least 100 timed requests per condition across multiple sessions and show sample count and p95, with uncertainty across sessions. Report cold and warm separately. |
| Useful throughput | Requested native cells × bands × dates × bytes/value before compression, divided by elapsed time, in MiB/s. For reductions count selected inputs and state the AOI/mask policy. Also give user units (series/s, chips/s, rows/s, tiles/s). |
| Read amplification | Decoded uncompressed bytes ÷ logical bytes requested, including surplus bands and dates. Also report actual network response-body bytes ÷ logical bytes. The wire ratio can fall below one with compression. If decoded bytes are estimated from block intersections, label them as estimates. Report absolute wire bytes for single-value queries. |
| Requests and cache | Count GET/range GET, HEAD, LIST and write operations, retries, statuses and response-body bytes via server/proxy logs or instrumented clients. Distinguish metadata, payload and rendered response. On local storage count logical block reads or disk bytes separately. Never infer HTTP requests from chunk count. |
| Resource use and scaling | Peak memory of the job including children (e.g. cgroup peak), CPU time, temporary disk, GPU memory when applicable. For fixed work report speedup = serial wall time ÷ parallel wall time, plus error and retry rates at each concurrency. |
| Storage and cost | Record logical, encoded and total stored bytes, object count and pyramid/cache overhead. For a stated provider/region and date, price requests, egress, storage over the retention period and compute. Report cost per 1,000 queries or epoch. Use measured counts even when prices or egress charges are zero or unknown. |
| Output validity | Exact equality for lossless integer rasters, IDs, masks, dates and class codes. For floats, record maximum absolute difference and compare with a declared tolerance in product units, e.g. 1e-5 for same-grid float32 NDVI pending source verification. Check CRS, transform, extent, sample counts and nodata after reopening. |

**Cache protocol.** A client-cold run starts a new process with empty application, GDAL/fsspec and rendered-tile caches. Record what is known about OS, CDN and server caches. To measure local disk-cold performance use an isolated host with a controlled page cache or an appropriate working set, otherwise label OS cache state unknown. For warm runs repeat the identical trace in the same process. For pan/navigation use a separate adjacent-window trace. Randomise candidate order within each run block and use paired comparisons on the same requests. Count timeouts and failures alongside latency.

**Run record.** Store the commit, input version/hash, worker/host and software versions, storage location, network path, array shape, codec, blocks/chunks/shards, overview methods, endpoint and cache configuration once per run. Per operation save scenario ID, exact window/geometry and CRS, bands/dates, seed or request-list hash, parallelism, cache state, elapsed time, useful/wire/output bytes, request counts, peak memory, status and result hash or reference difference. Keep the raw rows with the aggregated results. For two stacks using different clients, identify the tested pair explicitly (e.g. Rasterio/GDAL + COG vs Xarray/Zarr). Repeat a suspect query at the lower reader level to locate client overhead.

## 7. Execution order and decision rules

1. **Freeze inputs and references.** Use D1.1 to select the demo AOI, dates, fields and class samples. Run the supplied notebook. Save a local reference for RGB, field NDVI/valid counts, labels and both exports. Inventory actual physical storage before choosing conversion settings.
2. **Produce the first D1.3 evidence.** On the local host and one remote endpoint, run I0, I1, I3 and I5 for native Zarr and a per-date COG. Include striped TIFF in I1/I2 as a baseline. Run I2 serial/parallel and I4 for the candidate builds. Use only the demo AOI for derived copies. Inspect counts and bytes before expanding the matrix.
3. **Test one consumer of each kind.** Run A1 with one fixed pixel list, A2/A3 with one fixed chip manifest and lightweight model, and V1–V5 with a saved viewport trace. First compare the simplest viable paths. Sweep chunk depth, interleave, sharding, worker count or pyramid strategy only when a measured bottleneck motivates that test.
4. **Set limits on the target host.** Sweep AOI pixels, bands, dates, concurrent requests and export size upward while keeping data semantics fixed. Record the largest measured combination meeting the agreed latency, process-memory and error budgets at expected concurrency. Test one case at the boundary and one just above it through the API. Reuse the chosen limits in the library, API and viewer. Label provisional values until tested on the ICGC host.
5. **Decide when a derivative pays off.** For comparable outputs, break-even uses = build cost ÷ (cost per baseline use − cost per derivative use), when the denominator is positive. Add incremental storage and refresh cost for the chosen retention period to the numerator. Use seconds throughout for a time break-even, or currency throughout for a financial one. For example, a hypothetical 12-minute local staging job saving 90 seconds/epoch breaks even at 8 epochs and saves net time from epoch 9. Apply the same reasoning to COG pyramids per tile or feature tables per RF fit.

| Decision to deliver | Evidence that justifies it |
|---|---|
| Keep native Zarr or add an analysis layout | Held-out field and AOI queries return equivalent values. The measured temporal gain pays for conversion, storage and refresh at projected use. |
| Serve tiles directly or publish COG/pyramid derivatives | Cold and warm viewport targets at deployment concurrency, valid masks and class semantics, acceptable small-feature visibility, and affordable rebuilds. A faster single hot tile alone is insufficient. |
| Stream training or stage a local copy/table | Measured end-to-end time or cost over the planned epochs/refits, including preparation. Same samples, features and spatial validation split. |
| Set query, export and worker limits | Measured latency, peak RAM, output size and failure rates on the target CPU host. Document the limiting dimension and any deployment differences. |

Use one recommendation row per workload in the handover: baseline, chosen layout and reader, measured improvement and variability, build/update cost, correctness result, and the condition under which the recommendation should be revisited.

## References and reading order

Start with the ICGC notebook for the data semantics, the OGC evaluation for the experimental approach, and the Rasterio and Zarr guides for the two storage layouts. Use the remaining references when implementing their corresponding tests.

1. [ICGC GeoAI-Cubes product, input assets, notebook and class legend][1]
2. [OGC Cloud Optimized GeoTIFF Standard][2]
3. [GDAL COG driver · block size, compression, interleave and overviews][3]
4. [Rasterio · windowed reads, writes and block boundaries][4]
5. [Zarr-Python · chunk shape, sharding and performance][5]
6. [OGC Testbed 17 · COG/Zarr Evaluation Engineering Report, especially §8][6]
7. [Xarray · opening a Zarr store, chunking and consolidated metadata][7]
8. [Dask Array · aligning computational and storage chunks][8]
9. [GDAL · network filesystems, range access, caching and object stores][9]
10. [Xarray · writing Zarr, appends, regions and safe chunks][10]
11. [Zarr-Python · sharded arrays and the unit of writing][11]
12. [Scikit-learn · RandomForestClassifier input, fitting and parallelism][12]
13. [PyTorch · DataLoader workers, batching and prefetch][13]
14. [TorchGeo · spatial and temporal samplers][14]
15. [TiTiler · tile parameters, band selection, expressions and resampling][15]
16. [TiTiler · stretches, rescaling and colour maps][16]
17. [GDAL · overview resampling and nodata handling][17]

[1]: https://www.icgc.cat/en/Geoinformation-and-Maps/Maps/GeoAI-Cubes-training-Artificial-Intelligence-Earth-Observation
[2]: https://docs.ogc.org/is/21-026/21-026.html
[3]: https://gdal.org/en/stable/drivers/raster/cog.html
[4]: https://rasterio.readthedocs.io/en/stable/topics/windowed-rw.html
[5]: https://zarr.readthedocs.io/en/v3.2.1/user-guide/performance/
[6]: https://docs.ogc.org/per/21-032.html
[7]: https://docs.xarray.dev/en/stable/generated/xarray.open_zarr.html
[8]: https://docs.dask.org/en/stable/array-best-practices.html
[9]: https://gdal.org/en/stable/user/virtual_file_systems.html
[10]: https://docs.xarray.dev/en/stable/generated/xarray.Dataset.to_zarr.html
[11]: https://zarr.readthedocs.io/en/stable/user-guide/arrays/
[12]: https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.RandomForestClassifier.html
[13]: https://docs.pytorch.org/docs/stable/data.html
[14]: https://docs.torchgeo.org/en/stable/api/samplers.html
[15]: https://developmentseed.org/titiler/endpoints/cog/
[16]: https://developmentseed.org/titiler/user_guide/rendering/
[17]: https://gdal.org/en/stable/programs/gdaladdo.html
