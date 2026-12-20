# dava_map_tool: PNG + HTML Canvas minimaps

This patch updates the existing `dava_map_tool`; it does not introduce a second map-conversion pipeline.

## Apply to an existing checkout

1. Extract this patch archive.
2. From the project root, run:

   ```bash
   python path/to/apply_patch.py dava_map_tool
   ```

3. The script creates a timestamped backup directory inside `dava_map_tool` before writing any file.
4. Install the project's existing dependencies if needed:

   ```bash
   python -m pip install -r dava_map_tool/requirements.txt
   ```

5. Run the existing conversion command as before:

   ```bash
   python dava_map_tool/run.py "PATH_TO_MAPS_ROOT"
   ```

The generator writes, per mode:

- `<map>_minimap_encounter.png`
- `<map>_minimap_encounter.html`
- `<map>_minimap_supremacy.png`
- `<map>_minimap_supremacy.html`

The legacy `<map>_minimap.png` alias remains an Encounter PNG for scripts that depend on the old filename. SVG generation and the SVG CLI option are removed.

## Capture point recovery

The existing DAVA scene converter already exports named `Control...` nodes, but its point filter did not recognize empty numeric nodes. The new extraction recognizes the complete `1.sc2`, `2.sc2`, `3.sc2` trio and records their world transforms. It accepts a numeric trio only when all three markers are present; incomplete sets produce a warning and are never filled with guessed values. `Control...` markers default to Encounter; numeric trio markers are tagged Supremacy.

For GLB, the coordinate mapping stays unchanged: world map coordinates are `(world_glb_x, -world_glb_z)`, with world height preserved as Z. Node transforms use parent-world multiplication (`parent @ local`).

## Renderer

PNG and HTML share the same world bounds, prepared heightmap raster, obstacle geometry and point records. The obstacle layer and boundary are rasterized once into a shared PNG base; each mode adds only its own markers. HTML embeds only the prepared relief raster as a data URI and renders obstacle polygons and markers in Canvas 2D. The standalone HTML uses no external scripts, fonts, CDN, or network access. It supports cursor-centred zoom, left-button panning, reset, full-screen mode, cursor coordinates and independent layer toggles.

## Performance changes

The GLB parser now stores triangle coordinate arrays and constructs/merges Shapely polygons in vectorized batches (`shapely.polygons` and `shapely.union_all`) rather than creating one Python `Polygon` object per triangle. The GLB is still read/extracted once per map and its geometry/background is reused for both output modes. Stage timings are written to `dimensions.json` and the map report.

## Testing

Run the project's suite from inside `dava_map_tool`:

```bash
python -m unittest discover -s tests -v
```

The added tests cover marker world transforms on a synthetic GLB and the Canvas/PNG renderer. Synthetic tests do not replace a full visual comparison against the real game client. The public repository snapshot used to prepare this patch contained `09_savanna_sv.glb`, `.sc2`, `.scg` and the Blender marker screenshot, but did not contain `09_savanna_sv_full.glb` or a generated `dimensions.json`; a full real-map batch run therefore has to be performed in the local game-data directory.
