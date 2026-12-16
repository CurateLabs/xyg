# matplotlib compatibility (`xyg.pyplot`)

```python
import xyg.pyplot as plt   # the one-line change
```

`xyg.pyplot` is a shim over the declarative composition API: every
call translates onto `xyg.chart(...)` and friends, so shim charts get
the same engine — native Rust compute, binary transport, WebGL2 rendering,
screen-bounded cost — with matplotlib's calling conventions.

**The claim, precisely:** every method in the Matplotlib 3.11 `Axes` **Plotting**
section is present on both `xyg.pyplot.Axes` and the stateful `xyg.pyplot`
namespace. The reviewed
[`matplotlib_311_plotting.json`](../../tests/pyplot/matplotlib_311_plotting.json)
snapshot locks that inventory to the pinned upstream documentation, while the executable compatibility
corpus in [`tests/pyplot/corpus/`](../../tests/pyplot/corpus/) covers representative
calls from every family. This is 100% 2-D *chart-method* coverage; it is not a
claim to reproduce Matplotlib's renderer, transforms, or full Artist graph.

The generated [method-by-method compatibility matrix](compat-matrix.md)
is sourced from that snapshot, executable corpus calls, and
[`compatibility.json`](../../tests/pyplot/compatibility.json). CI fails if the
generated matrix is stale, installs the released `matplotlib==3.11.0` wheel,
and asserts every snapshot method exists on its `Axes`. The dev revision
recorded in the snapshot is informational: CI no longer compares the snapshot
against an upstream Matplotlib checkout.

The dual-engine runner executes every corpus case in a fresh process. Its
reference harness only normalizes renderer-specific HTML export and xy's
dependency-free `triangles=` shorthand into Matplotlib's equivalent
`Triangulation` positional form; chart data and plotting options are unchanged.

## Approximation levels

- **Exact geometry:** material data-space geometry and returned numeric values
  are intended to match Matplotlib.
- **Equivalent semantics:** user intent and data results match, using xy-owned
  artists, containers, and renderer behavior.
- **Visual approximation:** the visible chart family is retained, but styling,
  layout, or artist details can differ across renderers.
- **Accepted no-op:** a documented option is validated and retained without a
  visible effect; this is used only when a stable output guarantee is tested.
- **Optional interop:** behavior accepts real Matplotlib objects only when
  Matplotlib is installed; it is tested in the pyplot lane of the pre-push gate.
- **Unsupported:** the shim rejects the call or option with an actionable error
  rather than silently discarding it.

## Supported surface

| matplotlib | notes |
|---|---|
| `plt.plot` / `ax.plot` | format strings (`'r--o'`), multiple series per call, implicit x, `label=`, `lw=`, `ls=`, `alpha=`, marker face/edge styling, directional `^`/`v`/`<`/`>` triangles and distinct `+`/`x` glyphs, `markevery`, and dependency-free affine *data* transforms (`Affine2D + ax.transData`); axes/figure-fraction transforms on data artists, partial fill styles, and cap/join policies fail loudly |
| `scatter(x, y, s=, c=, cmap=, vmin=, vmax=, alpha=, marker=, edgecolors=, plotnonfinite=)` | `s` (pt², area) maps to pixel diameter; numeric 1-D `c` remains a colormap encoding, while `N×3`/`N×4` face and edge colors, alpha arrays, sizes, and linewidth arrays stay in one collection. Explicit alpha replaces intrinsic RGBA alpha, matching Matplotlib; custom norms/marker paths fail loudly |
| `bar`, `barh`, `grouped_bar`, `bar_label` | string categories, stacking bases, per-bar face/edge color-alpha pairs and linewidths, plus iterable/indexable `BarContainer.patches` views whose setters mutate the parent batched trace |
| `hist(bins=, range=, density=, cumulative=, weights=, orientation=, stacked=)` | Returns computed counts/edges; stacked density normalizes the combined weighted area once (including unequal bins and either cumulative direction), matching Matplotlib 3.11; bar, step, and stepfilled families render in both vertical and horizontal orientations; unfilled step outlines connect their top envelope to zero or the previous stack at both endpoints |
| `hist2d`, `hexbin`, `ecdf` | 2D uniform binning uses the native Rust kernel. `hist2d` delegates rendering to the pseudocolor-mesh path for both uniform and non-uniform bins, supports linear and logarithmic normalization, defaults to fully opaque cells, and retains the original count domain for logarithmic mappables. Its view limits are the outer bin edges with no margin, matching Matplotlib's sticky mesh edges. Arbitrary custom normalization and `colorizer` remain unsupported. Hexbin uses Matplotlib's two-offset-grid nearest-center assignment and six-triangle data-space cells, supports `C`, arbitrary scalar reducers, and `mincnt`, and retains only the bounded lattice rather than source points. Browser output retains that lattice compatibility. Native StaticDocument exports keep one literal PolyFill hexagon per cell up to a documented 50,000-cell aggregate ceiling (default-gridsize Matplotlib lattices are 11,558 cells, corpus case 47) and fail closed with `XYG_SCENE_UNSUPPORTED_PUBLIC_LOD` one cell above it; the browser painter's separate 1,024-group budget is unchanged. `tests/pyplot/test_gallery_log_colorbar_blockers.py` pins the original 1,226-cell gallery journey with every cell and the log colorbar retained ([#887](https://github.com/CurateLabs/xyg/issues/887)). `ecdf` carries the ordinary margin on the sample axis and is sticky at 0 and 1 on the cumulative axis |
| `boxplot`, `violinplot`, `bxp`, `violin`, `errorbar` | Boxplots support notches, bootstrap/user confidence intervals, median overrides (drawn median only; notch CIs stay data-derived like Matplotlib), percentile/custom whiskers, cap widths, `sym`, dashed line-component styles, and component colors/widths/alpha. Default boxes are unfilled outlines and return Matplotlib-shaped per-group component handles (two whiskers/caps and one box/median/flier handle per group). `patch_artist=True` emits mutable filled polygon boxes; statistics labels become category tick labels, while scalar or per-box legend labels bind to boxes for patch plots and medians otherwise. Violins use Gaussian KDE for the default Scott bandwidth and explicit Scott/Silverman/scalar/callable bandwidths, return one seam-free mutable body per group, cycle face and line color sequences, preserve color-alpha pairs, and support quantiles and low/high sides. `boxplot` autoscales its value axis over the Tukey whiskers plus, when `showfliers` is on, the flier points. Its default category positions are 1-based and `manage_ticks=True` reserves half a unit around the outer positions, matching Matplotlib |
| `fill_between(x, y1, y2, where=, step=)` / `fill_betweenx` | Masks are split into finite contiguous polygons; step geometry is expanded exactly |
| `stackplot` | All four baselines are computed by the native stacked-bounds kernel |
| `psd`, `csd`, `cohere`, `specgram` | Native real-valued Hann-windowed Welch spectra use Matplotlib 3.11's default `detrend_none` semantics. Callable windows/detrending, independent `pad_to`, explicit sides/frequency scaling, and complex/two-sided inputs remain unsupported and fail loudly instead of silently changing the signal; completing these is tracked acceptance debt for `statistics/psd_demo.py` |
| `imshow` / `pcolormesh` (`cmap=`, `vmin=`/`vmax=`, `origin=`) | `imshow` defaults to `rcParams['image.origin']`; nearest stays cell-exact, while named smoothing modes use dependency-free per-kernel approximations over a bounded 512–1024 px intermediate for both scalar and RGB(A) data. Filter choice and intermediate size do not yet depend on final display resolution, and explicit `interpolation="auto"` remains unsupported. Unsupported stages/transforms fail loudly. Uniform meshes retain the texture fast path; nonuniform and curvilinear grids use native quad-to-triangle expansion. Both hug their outer cell edge with no margin, as Matplotlib's sticky image/mesh edges do |
| `step`, `stairs`, `stem`, `eventplot` | Compact step/stem/segment marks; no Python-side vertex expansion |
| `contour` / `contourf` / `clabel` | Native marching squares over rectilinear grids; warped grids route through native Delaunay/marching-triangle kernels; automatic labels repeat at bounded, separated positions along each level (line knockout for `inline=True` remains a visual approximation) |
| `quiver`, `barbs`, `streamplot` | Quiver supports Matplotlib's width-unit vocabulary independently from length scaling. Barbs use fixed-length staffs and Matplotlib's flag/full/half decomposition, including increments, rounding, empty glyphs, colors, sizes, flipping, and pivots. Streamplot uses a dependency-free adaptive Heun integrator with occupancy-aware seeding; `start_points`, `integration_direction`, `broken_streamlines`, integration step/error scales, array widths/colors, and `num_arrows` are honored |
| `tripcolor`, `triplot`, `tricontour`, `tricontourf` | Explicit topology or native dependency-free Delaunay triangulation; indexed geometry and isolines stay in Rust |
| `pie` / `pie_label` | Native pie/donut tessellation and the Matplotlib 3.11 `PieContainer` (`values`, `fracs`, grouped text labels), including dtype-preserving value formats, radial label rotation/alignment, and common text properties |
| `axhline` / `axvline` / `axhspan` / `axvspan`, `text`, `annotate`, `table` | Fractional span bounds plus data/axes/figure text coordinates are supported. `annotate(arrowprops=)` draws real arrows in every output: offset-point text becomes an engine callout (arrow pinned from label to point across zoom), data-coordinate text an arrow annotation; date-string coordinates convert on datetime axes. Arrowstyles map to head/tail shapes (`->` open V, `-\|>` filled, `\|-\|`/brackets bar caps, `fancy`/`simple`/`wedge` filled tapered shafts sized by the text's mutation scale) and `connectionstyle` arc3/angle3/angle become quadratic curves (corner rounding approximated); `alpha` dims the arrow only. Static export (SVG/PNG/PDF through the Rust Scene) admits exactly `-`, `->`, `<-`, `<->` and `-\|>` (plus the default no-`arrowstyle` arrow); the arrow leaves the label box (start offset + label clearance + shrink in pixels); `shrinkA`/`shrinkB` (points, default 2, finite and non-negative or the call raises) become `gap_start`/`gap_end` through the shim's point scale, with `shrinkA` added beyond the label patch edge and honored exactly (a shrink that consumes the shaft is rejected, never ignored) and its open heads are drawn as strokes, from one Rust implementation (`scene_arrow.rs`, `spec/design/scene-ir.md` *Straight-arrow vocabulary*). `\|-\|`, `<\|-`, `<\|-\|`, bracket styles, unknown names, every comma-suffixed option string (including `head_length`/`head_width`), `fancy`/`simple`/`wedge` and curved `connectionstyle` fail closed with `XYG_SCENE_UNSUPPORTED_ARROW_STYLE`, `XYG_STATIC_UNSUPPORTED_TAPERED_ANNOTATION_ARROW` or `Scene arrow style does not encode [...]` rather than drawing a different arrow (the browser keeps its approximations). `bbox=` becomes label box styles (fill/edge/`pad`) in browser and static exports (static `boxstyle="round*"` corners fail closed with `XYG_STATIC_UNSUPPORTED_ANNOTATION_BOXSTYLE`; the Scene label box is a rectangle); static export carries each annotation's own size, color, weight, style, vertical alignment and box padding (one- or two-value, per label) through the Rust annotation-style projection ([spec/design/static-annotation-style.md](../design/static-annotation-style.md)), so mixed `annotate`/`text`/`bar_label`/`pie_label` styles in one panel no longer fail closed; its `alpha` is the *patch* alpha and dims face and edge together, as Matplotlib's element `opacity` does, and `boxstyle="round"`/`round4` corners are rounded in SVG (`rx`) and native PNG as well as in the browser. An arrow-less `text`/`annotate` label is painted with `rcParams["text.color"]` in all three renderers rather than each renderer's own annotation-label default. Text is unclipped like Matplotlib (`clip_on=False`), and axes-fraction text right of the axes box (x > 1, e.g. seaborn-style row titles) reserves right margin in every exporter. Static export places `axes_fraction`, `xaxis_transform` (x data, y axes fraction) and `yaxis_transform` (x axes fraction, y data) text in Rust (`XYAW` v3, [scene-ir.md](../design/scene-ir.md)), so `ax.text(..., transform=ax.transAxes)`, the mixed-transform `annotate(xycoords="xaxis transform")` forms and every `table()` cell (corpus case 53) render in SVG, PNG, PDF, JPEG and WebP; the data component goes through the Scene's own log/symlog/category scale. `figure_fraction` text fails closed (see the static-export gaps below) `rotation=90/270` renders vertical text in browser, PNG, and SVG with Matplotlib's rotate-then-align box semantics; other angles rotate in browser and SVG output only (native PNG draws them horizontally) |
| `from xyg.pyplot import FacetGrid` (seaborn-shaped) | Row/column small multiples with seaborn's `map` contract (subset → activate panel → call the pyplot function), shared domains, edge-only axis labels, top-row column titles, and `margin_titles=True` rotated row titles. `hue=`/`palette=`, `col_wrap=`, `map_dataframe`, and `add_legend` fail loudly |
| `xlabel` / `ylabel` / `title` / `suptitle` | Suptitles are retained in HTML and multi-panel PNG/SVG. `ylabel` sits clear of the y tick labels in every renderer: the left gutter is reserved from the measured advances of the tick labels and the rotated title rather than from a fixed constant, leaving Matplotlib's `0.4 em` (5.6 px at the 10 pt/100 dpi default) title-to-tick gap — see *Measured left gutter and the rotated y-axis title* in `spec/api/styling.md` for the formula and its two documented asymmetries |
| `legend()` | `loc`, columns, title/font size/colors, frame styling, `borderpad`, `labelspacing`, `borderaxespad`, `fancybox`, `framealpha`, and `shadow` are retained across browser and static output. `loc='best'` scores the measured displayed legend box in Matplotlib location-code order using path vertices/crossings, collection offsets, and bar-rectangle overlaps. It resolves before the wire; pyplot rejects misspelled Matplotlib locations without narrowing core `xyg.legend()`'s independent location vocabulary. Text-box scoring and bounded long-path sampling are documented in `spec/api/styling.md` § Legend placement |
| `grid(True/False)` | toggles the grid via the theme |
| `xlim` / `ylim`, `set_xmargin` / `set_ymargin`, axis scales, `invert_xaxis/yaxis` | linear/log are native; symlog/logit/asinh use dependency-free monotone data transforms with inverse limit/tick semantics. Automatic linear ticks include Matplotlib's 2.5 step and use uniform decimal padding across a tick set; locations refresh as data arrives. `axes.autolimit_mode="round_numbers"` expands automatic linear limits to the first and last AutoLocator ticks after applying the configured margins. Artist `get_data()` reflects the transformed space; logit masks values at/outside (0, 1) |
| `set_major_locator` / `set_major_formatter`, `plt.NullLocator/FixedLocator/MultipleLocator/MaxNLocator/LinearLocator/LogLocator`, `plt.NullFormatter/FixedFormatter/FuncFormatter/FormatStrFormatter/StrMethodFormatter/ScalarFormatter` | xy-owned re-implementations resolved at build time against live data limits (Null/Fixed/Multiple/Linear are position-exact; MaxN/Auto port Matplotlib's `MaxNLocator._raw_ticks` — same step tables, edge extension, and offset handling — with `nbins="auto"` budgeted from the estimated plot rect like `Axis.get_tick_space()`; Log remains approximate). Third-party locator objects work if they implement `tick_values(vmin, vmax)`; minor locators resolve an independent unlabelled tick tier; a labeled minor pair under a blanked major formatter (the centered date-label idiom) is promoted to the labeled tier |
| `plt.dates.MonthLocator/YearLocator/DayLocator/DateFormatter` | xy-owned equivalents of the `matplotlib.dates` classes gallery scripts use; they locate and format in the engine's canonical ms-since-epoch axis unit (not Matplotlib's day floats), and `interval` approximates rrule by epoch-anchored occurrence counting |
| datetime, timedelta, and string coordinates | datetime inputs use the engine's automatic date ticks, timedeltas are bounded to elapsed seconds, and common strings use categorical ticks; the general Matplotlib units registry is intentionally out of scope. datetime artist `get_{x,y}data(orig=False)` returns ms-since-epoch floats, and pandas' period-ordinal tickers (`TimeSeries_Date*`) are accepted as no-ops. pandas 3.1's default `Series.plot` period-ordinal input path is not converted back to epoch timestamps; use explicit timestamp input for browser output. Native static date-axis export still fails closed with `XYG_SCENE_UNSUPPORTED_PUBLIC_AXIS` (the shared static-route gap tracked by #889). The optional pandas probes expose these gaps when pandas is installed; the Matplotlib-only reference lane does not qualify pandas interop |
| `xticks(positions, labels, rotation=)` / `tick_params(labelrotation=)` | Exact positions and strings render in browser, PNG, and SVG |
| `twinx()` | a second right-hand data axis sharing the x axis: the twin's marks bind to the public composition API's `y2` axis (`xyg.y_axis(id="y2", side="right")`), which the Rust Scene/XYST path measures, lays out and draws in static output (SVG, PNG, PDF) as well as the interactive client. The twin's right axis is seeded from the same rc keys as the left y axis: `ytick.major.size/pad/width`, `ytick.color`, `ytick.labelcolor`, `ytick.labelsize`, `ytick.minor.size/width/pad`, `axes.linewidth`, `axes.labelcolor`, `axes.labelsize`, `axes.labelweight`, `grid.*` and `font.size` (`ytick.direction` is not read from rc for either axis), so a title coloured `tab:red` leaves the tick labels at the rc colour. The title reads bottom to top like the left title. **Known gap (static export only):** annotations on the twin's y2 scale (`twin.text`, `twin.annotate`, `twin.axhline`, ...) are not projected onto the secondary scale by the Rust static projection, which refuses them with `XYG_SCENE_UNSUPPORTED_Y2_ANNOTATION` (axes-fraction text on the twin still exports). The interactive client does project them onto the y2 scale: both hosts marshal `y_axis: "y2"` on the live wire (protocol 14) and the client reads it wherever the coordinate space uses the y data scale; a binding with no declared y2 axis fails chart compilation in both hosts. One right-hand `y2` per panel; no y2 grid (Matplotlib default). Rust returns stable reasons for unsupported forms: left-side y2 (`XYG_SCENE_UNSUPPORTED_Y2_SIDE`), `twiny`/x2 (`_X2`), more than one extra axis (`_EXTRA_AXES`), a y2 with no trace (`_Y2_TICK_ONLY`), y2 with polar (`_Y2_POLAR`) or a colorbar (`_Y2_COLORBAR`) |
| `secondary_xaxis()`, `secondary_yaxis()` | linked tick-only secondary axes with callable forward/inverse conversions. Secondary-axis ticks are evenly spaced conversions of the primary domain (not Matplotlib's secondary-unit locators) and currently reach the interactive HTML client only — PNG/SVG export does not draw them yet |
| `fig, ax = plt.subplots()`; `plt.subplots(n, m, figsize=, dpi=, squeeze=, sharex=, sharey=)` | Grid renders as CSS-grid HTML and stitched PNG/SVG; shared axes use common domains and live linked pan/zoom. `Figure.subplots_adjust(left=, right=, top=, bottom=, wspace=, hspace=)` moves the SubplotParams frame: the grid resolves to explicit figure rectangles and every exporter (HTML, PNG, SVG) positions panels at those rectangles |
| `subplot(projection="polar")`; `add_subplot(..., polar=True)`; `axes(projection="polar")`; `subplots(subplot_kw={"projection": "polar"})` | Ordinary `plot`, `scatter`, `fill`, `bar`, heatmap/image, contour, and error-bar calls render through the core polar coordinate system in HTML, PNG, and SVG. The PolarAxes controls `set_theta_zero_location`, `set_theta_direction`, `set_theta_offset`, `set_thetagrids`, `set_thetamin`/`set_thetamax` (degrees), `set_rlim`, `set_rticks`, `set_rorigin`, and their theta/r limit accessors route into the same angular/radial axes. Categorical θ and log/symlog radial scales use that core transform as well. Polar `axhline`/`axvline` and span geometry, LOD, facets/animation, angular navigation/selection, and the stateful `plt.polar`/`plt.thetagrids`/`plt.rgrids` convenience wrappers remain outside this surface and fail or remain absent rather than drawing a Cartesian approximation. **Silently dropped on a polar Axes:** minor ticks and their style (`minorticks_on`, `minor` `tick_params`, `set_minor_locator`), tick-label horizontal alignment (`tick_params(ha=)`), and the tick-label collision strategies — no renderer draws minor rings or spokes, and rim labels have no edge-relative collision pass or anchor (`spec/design/polar-axes.md` §9). They are dropped rather than refused because every Axes carries an rcParam-derived `minor_style`, so refusing would break the projection over a default nobody authored; a hand-authored `xyg.theta_axis`/`xyg.r_axis` refuses them instead. |
| `Axes.get_position(original=False)` and the rendered axes frame | Supported subplot and free-form axes report their live figure rectangle and render on it. `original=True` returns the allocated rectangle before an adjustable-box aspect correction; the default applies the correction and its anchor, matching Matplotlib. Grid cells resolve under the live SubplotParams (`wspace`/`hspace`, width/height ratios), while explicit `add_axes`/`set_position` rectangles take precedence until a later layout adjustment. Titles, top-side x axes (`matshow`), and secondary-y gutters grow the surrounding allocation instead of moving the frame. **Known exception:** an axes carrying a colorbar keeps label-aware margins because xy and Matplotlib currently reserve the colorbar strip through different layout paths |
| `fig.add_subplot(2, 2, 1)` / `add_subplot(221)` | |
| `plt.subplot_mosaic([['A','B'],['C','C']])` / `Figure.subplot_mosaic` | Row sequences (a list of equal-length label strings, or nested label lists) resolve to a uniform grid; each distinct label, in first-appearance order, binds to the next cell, returning `(fig, {label: Axes})` with `figsize=`/`dpi=` sizing the figure. Repeated labels do not span and `'.'` does not blank a cell — the grid keeps one axes per cell — and Matplotlib's single-string forms (`'AB;CC'`, newline-separated blocks) are not parsed into rows |
| `gca` / `gcf` / `sca` / `figure(num)` / `close(...)` | matplotlib's implicit-state semantics |
| `savefig('x.png' / '.svg' / '.html', dpi=)` | Browser-free PNG/SVG supports both single and multi-panel figures; file-like targets require an explicit `format=` and unsupported metadata/layout/export formats fail loudly |
| `plt.show()` | notebooks: inline HTML display; scripts: opens the default browser |
| Artists: `set_data` / `set_ydata` / `set_color` / `set_label` / `set_linewidth` / `remove` | mutating a handle rebuilds the chart on next render. Scatter collections additionally vectorize facecolors, edgecolors, alpha, linewidths, and sizes; `alpha=None` restores intrinsic paint alpha |
| Colors | single letters, `C0`–`C9`, `tab:*`, gray `'0.5'`, RGB(A) tuples, `(color, alpha)` pairs, per-item RGB(A) arrays, and any CSS color |
| `plt.cm.*` / `plt.colormaps[...]` / `cmap=` names | viridis, plasma, inferno, magma, cividis, gray, bone, autumn, winter, turbo, coolwarm, Blues, Purples, Reds, PuBu, BuPu, RdBu, RdYlGn, RdGy, PiYG, PRGn, jet, rainbow, Spectral, binary, aliases, and true `*_r` reversal resolved generically for every listed name, including `plt.cm.<name>_r` attribute access (RdGy/jet/Reds/bone/autumn/winter/BuPu render from 11-stop anchor tables sampled from Matplotlib 3.11, linearly interpolated) |
| `LinearSegmentedColormap.from_list` / `ListedColormap` | Python-side callables (`cmap(np.arange(cmap.N))` → RGBA) for scripts that colormap values themselves; they cannot be passed as `cmap=` to plotting calls (no engine table), which fails loudly |
| `plt.colorbar()` / `fig.colorbar()` / `plt.clim()` / `plt.gci()` | Returns a live handle (`set_label`, `set_ticks`); with no mappable it uses the current image the way pyplot does. `ticks=`/`extend=` render in PNG and SVG; `BoundaryNorm` and banded-contour colorbars export as solid Rust-drawn bands with matplotlib's `spacing="uniform"` (default) or `"proportional"` layout and `format=` tick labels (at most 15 bands; [discrete bands](../design/static-colorbar-style.md#discrete-bands)), while `format=` on a continuous ramp fails closed with `XYG_STATIC_UNSUPPORTED_PANEL_COLORBAR_TICK_LABELS` (the HTML colorbar stays a minimal gradient without tick text); `clim` retargets the mappable's color window and any colorbar derived from it. Named continuous colorbars keep the full palette on extreme finite domains; a domain with fewer representable values than palette stops (for example `[1, nextafter(1)]`) fails closed with `XYG_SCENE_UNSUPPORTED_COLORBAR` ([#888](https://github.com/CurateLabs/xyg/issues/888)). The [pinned Matplotlib 3.11.0 comparison](../benchmarks/named-colorbar-888/README.md) records that Matplotlib expands adjacent/reversed colorbar domains and fails on the tested wide finite bars; XYG keeps its exact-domain admission policy |
| `Colorbar.set_label(...)` / `colorbar(label=...)` | Matplotlib's default label geometry in all three renderers: beside a vertical bar rotated 90° counter-clockwise and centered on it, or upright and centered below a horizontal bar. The vertical label is a quarter turn, which the native PNG rasterizer renders exactly (only arbitrary text angles fall back to upright glyphs there), and the reserved right-margin room contains its cross-axis glyph extent. `set_label` ignores Matplotlib's customization kwargs (`loc=`, `labelpad=`, `rotation=`, font properties) rather than failing — the default orientation is derived from the bar |
| `rcParams` | Figure size/DPI, line width/marker size, image cmap/origin, axes color cycle, and all four `axes.spines.*` switches affect every exporter. Pyplot axes default to Matplotlib's four-sided box and each spine can be hidden independently. The chrome keys (axes face/edge/label/title styles, font family/size, tick colors/sizes, legend defaults, figure facecolor) reach the HTML renderer and multi-panel PNG stitching; single-chart PNG and SVG export currently render their own fixed chrome and ignore most of them. `axes.titleweight` and `axes.labelweight` are supported and verified to reach all three renderers (browser, single-chart SVG, single-chart native PNG); both default to `normal`, matching Matplotlib. Unknown keys warn once |
| Text weight | Title, axis-label, tick-label, legend, legend-title, colorbar-title, and annotation text all default to normal (400) weight in every renderer, matching Matplotlib's `axes.titleweight`/`axes.labelweight`/`font.weight` defaults. Heavier text needs an explicit `fontweight=`, `label_font_weight`, `styles[slot]`, or rcParam. Native PNG approximates: the bounded font atlas holds one regular and one bold face, so weights `>= 600` render bold and everything lighter renders regular — intermediate weights are not distinguishable in native PNG, while browser and SVG output pass the requested weight through verbatim. See [styling § Chrome text weight](../api/styling.md#chrome-text-weight) |
| `plt.style.use(...)` / `plt.style.context(...)` | `"default"`, `"xy"`, bounded rcParam dictionaries, ordered lists, and the stock sheets fivethirtyeight, ggplot, bmh, dark_background, grayscale, seaborn-v0_8-white(grid), seaborn-v0_8-darkgrid, and seaborn-v0_8-deep — reduced to the supported rcParams subset (colors, grid, cycle, line width, font size; per-sheet keys outside that subset are not carried). The darkgrid sheet mirrors seaborn's `axes_style` (including `patch.edgecolor: white` + `patch.force_edgecolor`, which give hist/bar patches their white separators); `-deep` installs seaborn's classic color cycle. `context()` snapshots and restores. Unknown sheet names fail precisely |
| `plt.GridSpec(r, c, wspace=, hspace=, width_ratios=)` + slice specs | Spans (`grid[0, 1:]`, `grid[:-1, 0]`) and custom spacing resolve to explicit figure rectangles using Matplotlib's SubplotParams frame; default-geometry single cells keep the uniform grid. Spanning layouts position exactly in HTML, PNG, and SVG: free-form panels (including `add_axes` rects and insets) render absolutely at their figure rectangles in every exporter, with later axes stacked above earlier ones |
| `add_subplot(spec, sharex=, sharey=, xticklabels=[], ...)` | per-axes sharing aliases the axis-property store (static domains, as `twiny` does), not Matplotlib's live Grouper; `get_shared_x_axes()` reflects it |

## Outside 2-D chart-method compatibility

Three-dimensional, ternary, geographic, and custom projections,
`FuncAnimation`, arbitrary third-party Artist graphs, non-affine transform
graphs, and blitting are not part of this 2-D chart-method target. Polar is the
supported non-Cartesian projection with the boundary above. Bounded shim-owned
`Axes` Artist views, children, containers, removal, affine data transforms,
coordinate spaces, and linked secondary axes are supported.

Unknown keyword arguments on supported calls raise `TypeError` naming the
offending keyword. Known material options that the native marks cannot honor
raise `NotImplementedError`, with these documented exceptions that are accepted
as visual approximations rather than rejected: imshow smoothing collapse above,
`annotate(arrowprops=...)` connection curves and
fancy/wedge outlines drawn as quadratic-curve tapered fills rather than
Matplotlib's exact patch paths, `bbox=` boxes sized from an estimated text
width with a fixed corner radius per box style (5 px for `round`, 8 px for
`round4`) rather than Matplotlib's `pad × fontsize` box path — measured
against Matplotlib 3.11.1 at 10 pt, `round` is 4.17 px there against 5 px
here — errorbar limit flags rendered as one-sided bars without
Matplotlib's caret arrows, and `add_patch` geometry flattened through
`Path.to_polygons`, which resolves a curved patch into straight segments
rather than an exact analytic curve. Matplotlib's renderers flatten in display
space at draw time; xy builds patch geometry when the patch is added, before
the view is known, so it flattens as though the patch filled the figure — the
finest resolution the patch could need, which holds the error near 1e-4 of the
patch's own size whatever units it is drawn in. That resolution is fixed at
the figure size in effect when the patch is added: enlarging the figure or
its DPI afterwards, or zooming deep into a curve, reuses the tessellation
rather than re-flattening. Rings of one compound path that overlap without
nesting fill ring-by-ring — their union, where Matplotlib's even-odd rule
leaves the intersection unpainted. Two cases `add_patch` declines
rather than approximates: a patch whose path has nested rings draws its
outlines and skips the fill, since hole support is not implemented and filling
every ring would paint the hole solid; and a ring that is self-intersecting or
past the triangulator's 10,000-vertex cap draws its outline and warns.

## Static-export gaps on the Matplotlib 3.11 reference lane

The dual-engine corpus (`tests/pyplot/test_reference_corpus.py`) is the gate for
the pinned released `matplotlib==3.11.0`. Programs the canonical Rust Scene/XYST
route does not yet express fail closed with a stable diagnostic rather than
falling back to a second renderer. Currently open (tracked under #1006; the
secondary y axis, case `26_twinx_dual_axis`, is closed):

| Corpus case | Gap | Diagnostic |
|---|---|---|
| Not in the corpus | `text(..., transform=fig.transFigure)` / `fig.text`, i.e. `figure_fraction` text: a panel Scene does not own the figure rectangle (pyplot compiles panels separately), so static export names the gap instead of guessing a panel-relative position | `XYG_SCENE_UNSUPPORTED_ANNOTATION_COORDINATE_SPACE` |

Legend placement relative to the axes is reproduced in static output (#1026):
`loc` resolves against the panel's plot box. For `upper left`, `upper right`,
`lower left`, `lower right`, `center` and `best`, the legend box in axes-fraction
coordinates matches Matplotlib 3.11's `Legend.get_window_extent` within **0.01
axes fraction per edge** (measured spread below 0.005, from differing font
metrics); `tests/pyplot/test_legend_reference_1026.py` runs in the Matplotlib
3.11 lane, which runs the whole `tests/pyplot` suite against the released
`matplotlib==3.11.0` wheel (#1035), so every matplotlib-dependent pyplot test gates merges.

## Sharp edges

- Per-item scatter size (`s=array`, public `size=array`) is carried by the Rust
  scatter paint plane. Hosts marshal the raw continuous size channel (values,
  domain, `range_px`); Rust maps `lo + (hi - lo) * t` per point and interns the
  diameter onto each Scene scatter record. Pyplot pins `size_range` to the
  min/max pixel diameter, so the normalization is the identity; a uniform array
  pins the degenerate `(v, v)` range instead of falling to the 2 px default.
  A non-finite size value, a malformed range, or a length mismatch still fails
  closed with the stable `hidden or per-item styled marks` diagnostic
  (corpus case 12; `tests/test_scatter_size_plane.py`). ABI 386 appends the
  size channel to `xyg_scene_xyta_trace_observations_materialize`.
- Static export (`savefig` PNG/SVG/PDF) draws a line with `marker=` in the
  legend as Matplotlib does: the line handle with the marker overlaid, from the
  same built-in symbol set as Scene scatter. Each axes' legend is anchored to
  its own panel's plot box, so multi-panel figures keep one legend per axes
  (corpus 41 and the legend half of 55). Custom marker paths/glyphs in a
  legend handle, and a second legend inside one axes, still fail closed with
  `XYG_STATIC_UNSUPPORTED_FIGURE_LEGEND_STYLE` /
  `XYG_STATIC_UNSUPPORTED_MULTIPLE_PANEL_LEGENDS`. Polar panels anchor the
  legend to the visible disc or sector bounds. Rust enforces that every legend
  box lies inside the document canvas: a legend that cannot be laid out or would
  leave the canvas rejects the document with
  `XYG_STATIC_UNSUPPORTED_FIGURE_LEGEND_BOUNDS` instead of being clipped or
  dropped.
- Custom Matplotlib marker paths, arbitrary clipping graphs, and unsupported
  collection gradients are rejected rather than silently approximated.
- The shim's figure/axes bookkeeping adds ~50µs of fixed per-figure cost over
  the declarative API (measured 2026-07-14, M-series: +60% at 10k points, +26%
  at 100k — fixed cost over an ~85µs baseline, not O(n) work).
  CodSpeed's paired raw/pyplot arms track that relationship at 10k, 100k, and
  1M points. Blocking pytest tests enforce the underlying cache and
  no-materialization invariants without relying on sub-millisecond wall-clock
  comparisons on shared CI runners.

## Boundaries (enforced by `tests/pyplot/test_boundaries.py`)

The shim lives entirely in `python/xyg/pyplot/`; no engine module
imports it, importing `xy` never loads it, and importing the shim
never loads the widget stack or real matplotlib.

## Maintenance

The upstream revision and method inventory are updated together. When moving
the pin, check out the proposed Matplotlib revision and run:

```console
python scripts/sync_matplotlib_compat.py --upstream path/to/matplotlib --update-snapshot
python scripts/sync_matplotlib_compat.py
```

Review the snapshot and generated matrix diff as an API change. Release-level
changes are recorded in [the compatibility changelog](compat-changelog.md).

### Issue 889 audit and raw-error repairs

The current family-by-family qualification and remaining work are recorded in
[the #889 acceptance audit](issue-889-evidence.md). This audit does not close the
remaining static compatibility gaps.

`NullFormatter` hides labels using the shared axis `tick_label_strategy="off"`
while retaining locator positions and tick marks. An already hidden axis keeps
`"none"`, which also suppresses decorations. `NullLocator` suppresses automatic
major ticks/grid lines through zero tick length/grid width and labels off;
empty major arrays retain the direct composition API's automatic-tick contract.
Separately authored minor positions and style use the existing major slot with
labels off when no majors exist, preventing coincident automatic majors from
suppressing them. Hidden-axis `"none"` still takes precedence. Their combination
exports through Rust Scene/XYST without empty strings in the tick-label table. Native annotation
ingress in Python and Node requires finite numeric coordinates: unresolved categorical text
coordinates fail closed with `XYG_SCENE_UNSUPPORTED_ANNOTATION_COORDINATE`
(and the offending coordinate name), rather than a raw float-conversion error.
Browser annotation conversion retains its existing category support.

### Qualified deferred native journeys (#889)

The native route remains Scene → Rust XYST → SVG/PNG/PDF/JPEG/WebP. The following
are **scenario-specific existing rejections**, not declarations that the entire
chart family is unsupported. The exact original pyplot programs and complete
messages are pinned by
[`issue_889_rejections.json`](../../tests/pyplot/issue_889_rejections.json),
executed without xfail by `test_issue_889_rejections.py`. The corresponding
future-rendering tests retain their #889 xfails. An unexpected successful export
also fails the active rejection test and requires updating this contract.

| Deferred native authoring shape | Stable reason |
|---|---|
| Direct contour level paints, per-face bar/mesh paints, and corner-mask contourf triangles whose unresolved color channel is still classified as a Scene gradient | `XYG_SCENE_UNSUPPORTED_GRADIENT` |
| Direct line-contour colorbar, contour `add_lines` overlays, and the listed contour-band/extension program in the rejection fixture | `XYG_SCENE_UNSUPPORTED_PUBLIC_COLORBAR` |
| Second automatic colorbar's additional axes style in the fixture | `XYG_STATIC_UNSUPPORTED_PANEL_COLORBAR_STYLE` |
| Direct composed figures with domain-shaping axis options and no authored domains: rotated labels, errorbar containers, collections, labeled minor/date tickers, and text annotations in the fixture | `XYG_SCENE_UNSUPPORTED_PUBLIC_AXIS` |
| Callout `gap_start`, `gap_end`, `head_size`, `head_style`, `label_clear`, `label_color`, `start_offset`; arrow `head_size`; rule `span_start`/`span_end` | `XYG_SCENE_UNSUPPORTED_ANNOTATION_STYLE` plus kind and exact sorted keys |
| An arrow `head_style` outside the admitted `none`/`triangle`/`v` vocabulary | `XYG_SCENE_UNSUPPORTED_ARROW_STYLE` |
| Direct composed figure carrying pyplot rc chrome font-weight overrides | `XYG_SCENE_UNSUPPORTED_PUBLIC_TEXT` |
| Quoted custom font-family program in the fixture | `XYG_STATIC_UNSUPPORTED_CUSTOM_FONT` |
| Non-circle scatter glyph in an explicitly requested native legend | `XYG_STATIC_UNSUPPORTED_FIGURE_LEGEND_STYLE` |
| Unresolved categorical string annotation coordinate in native annotation ingress | `XYG_SCENE_UNSUPPORTED_ANNOTATION_COORDINATE` |

Axes-fraction text is admitted by the shared XYAW coordinate-space path and is
qualified by `tests/test_static_annotation_space_cross_host.py`; figure-fraction
text still rejects with `XYG_SCENE_UNSUPPORTED_ANNOTATION_COORDINATE_SPACE`.
Literal pyplot frames, public `savefig` tick padding, relabelled/frameless
legends, and colormapped scatter face/edge alpha are admitted; their active tests
inspect actual geometry, content, and paint rather than old SVG spellings.

Rich polar native exports have an equivalent exact-program rejection inventory
in [`issue_889_polar_rejections.json`](../../tests/fixtures/issue_889_polar_rejections.json),
executed by `tests/test_issue_889_polar_rejections.py`. The listed advanced
axis/domain/style combinations (authored tick strategies/angles, radial clipping,
full-turn and variable-width wedges, point annotations, rounded/gradient wedges,
reversed radial axes, zero-slice pie, and radial-label collision configurations)
remain `XYG_SCENE_UNSUPPORTED_PUBLIC_AXIS`. The all-NaN radar-area program is
`XYG_SCENE_UNSUPPORTED_NONFINITE_COORDINATES`. These diagnostics identify the
actual first rejection; they do not claim that every polar combination has the
same support status. Ordinary categorical radar labels, ordinary authored theta
ticks, polar line/scatter/bar geometry, hole/sector PDF clips, and styled polar
chrome retain active rendering coverage in `tests/test_polar_charts.py`.
Secondary angular/radial axes already rejected at polar validation now name
`XYG_POLAR_UNSUPPORTED_SECONDARY_AXIS`, including the exact offending axis ID.

No new feature rejection, renderer fallback, or lower visual threshold was added
by this qualification. The remaining xfailed rendering goals are future
capability work; their exact fail-closed behavior is active #889 acceptance proof.
