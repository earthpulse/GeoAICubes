# Explore and compare layers

1. Open [the viewer](http://localhost:5173) after [starting the stack](deployment.md).
   Select the orthophoto and zoom into a recognisable feature. Check that the
   image sharpens as the map switches to finer data.
2. Open **Time** on a multi-date layer. Choose 2024. The control is hidden
   for a single acquisition. In **Visualization** check the RGB channels
   and stretch. For Sentinel-2 use B04, B03, B02 in that order.
3. Enable **Compare**. Focus each side in turn. Put the 2024 orthophoto
   on one side and 2025 on the other. Keep the rendering settings consistent.
4. Switch to land cover. Use the legend for class names. Compare 2023 with
   2024 in **Change detection** by choosing the target and date and switching
   from **Layer** to **Change**. This also works in a single pane.
5. If the [model outputs](ai.md) are present, select the RF and U-Net layers
   for 2025. Compare their boundaries against the orthophoto. Disagreement
   between two models does not establish a real land-cover change.

In the change overlay transparent pixels may be unchanged, excluded background
or outside the common footprint. Check [comparison headers](api.md) before
interpreting an empty overlay. For missing layers check the inventory first.
For a slow first paint verify the selected store has [overviews](optimisation.md).

See [web development](../apps/viewer/README.md) and [manual checks](../tests/e2e/scenarios/ui.md).
