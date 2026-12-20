"""Shared PNG + offline HTML Canvas minimap renderer for dava_map_tool.

The PNG and HTML are built from the same world-space bounds, obstacle polygons,
point records and one prepared heightmap background. HTML draws the relief as a
local embedded raster layer and the map geometry/markers as Canvas primitives.
No network requests or external JavaScript libraries are used.
"""
from __future__ import annotations

import base64
import html
import io
import json
import math
import os
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import Polygon, MultiPolygon

DEFAULT_FILL = "#8d7864"
DEFAULT_OUTLINE = "#352d27"
SPAWN_FILL = (174, 180, 185)
SPAWN_STROKE = (36, 40, 44)
CONTROL_FILL = (48, 54, 59)
CONTROL_STROKE = (242, 238, 229)
BOUNDARY_COLOR = (235, 230, 218)


def _rgb(value: str) -> tuple[int, int, int]:
    value = str(value).strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        raise ValueError("Цвет должен быть в формате #RRGGBB")
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError as exc:
        raise ValueError("Некорректный цвет: %s" % value) from exc


def _geometry_polygons(geom) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        result: list[Polygon] = []
        for part in geom.geoms:
            result.extend(_geometry_polygons(part))
        return result
    return []


def _world_to_pixel(x: float, y: float, bounds: tuple[float, float, float, float],
                    width: int, height: int) -> tuple[float, float]:
    x0, y0, x1, y1 = bounds
    return ((x - x0) * width / (x1 - x0), (y1 - y) * height / (y1 - y0))


def _poly_rings(poly: Polygon) -> list[list[list[float]]]:
    rings = [poly.exterior, *poly.interiors]
    return [[[round(float(x), 3), round(float(y), 3)] for x, y in ring.coords]
            for ring in rings]


def _obstacle_payload(obstacles: Iterable[Any], min_area: float) -> list[dict[str, Any]]:
    payload = []
    for item in obstacles:
        geom = getattr(item, "geometry", item)
        name = str(getattr(item, "name", ""))
        kind = str(getattr(item, "kind", "object"))
        for poly in _geometry_polygons(geom):
            if poly.area < min_area:
                continue
            payload.append({"name": name, "kind": kind, "rings": _poly_rings(poly)})
    return payload


def _points_payload(points: Iterable[dict[str, Any]], bounds) -> list[dict[str, Any]]:
    x0, y0, x1, y1 = bounds
    result = []
    for point in points:
        pos = point.get("position") or point.get("pos")
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            continue
        x, y = float(pos[0]), float(pos[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        kind = str(point.get("kind", ""))
        if kind not in ("spawn", "control"):
            continue
        name = str(point.get("name", ""))
        label = str(point.get("label") or "")
        if kind == "control" and not label:
            stem = name[:-4] if name.lower().endswith(".sc2") else name
            if stem in ("1", "2", "3"):
                label = stem
            else:
                label = "".join(ch for ch in name if ch.isdigit())[:2] or name[:2] or "?"
        result.append({
            "kind": kind,
            "name": name,
            "label": label,
            "mode": str(point.get("mode") or ""),
            "team": int(point["team"]) if point.get("team") is not None else None,
            "slot": int(point["slot"]) if point.get("slot") is not None else None,
            "position": [round(x, 3), round(y, 3)],
            # This value is only used when source metadata explicitly supplies it.
            "radius": float(point["radius"]) if point.get("radius") is not None else None,
        })
    return result


def _draw_obstacles(image: Image.Image, obstacles: list[dict[str, Any]], bounds,
                    width: int, height: int, fill: tuple[int, int, int],
                    outline: tuple[int, int, int], opacity: float,
                    outline_width: float) -> None:
    alpha = min(1.0, max(0.0, float(opacity)))
    stroke = max(0, int(round(outline_width)))
    for item in obstacles:
        rings = item["rings"]
        if not rings or len(rings[0]) < 4:
            continue
        px_rings = [[_world_to_pixel(x, y, bounds, width, height) for x, y in ring]
                    for ring in rings]
        outer = [(int(round(x)), int(round(y))) for x, y in px_rings[0]]
        if len(outer) < 3:
            continue
        # Per-object transparency is composed only within its clipped rectangle.
        all_x = [p[0] for ring in px_rings for p in ring]
        all_y = [p[1] for ring in px_rings for p in ring]
        left, right = max(0, int(math.floor(min(all_x)))), min(width, int(math.ceil(max(all_x))) + 1)
        top, bottom = max(0, int(math.floor(min(all_y)))), min(height, int(math.ceil(max(all_y))) + 1)
        if right <= left or bottom <= top:
            continue
        mask = Image.new("L", (right - left, bottom - top), 0)
        md = ImageDraw.Draw(mask)
        md.polygon([(x-left, y-top) for x, y in outer], fill=255)
        for ring in px_rings[1:]:
            hole = [(int(round(x-left)), int(round(y-top))) for x, y in ring]
            if len(hole) >= 3:
                md.polygon(hole, fill=0)
        overlay = Image.new("RGBA", mask.size, (*fill, int(round(255 * alpha))))
        transparent = Image.new("RGBA", mask.size, (0, 0, 0, 0))
        layer = Image.composite(overlay, transparent, mask)
        # Drawing into the image through a local alpha composite keeps memory bounded.
        region = image.crop((left, top, right, bottom)).convert("RGBA")
        region.alpha_composite(layer)
        image.paste(region.convert("RGB"), (left, top))
        if stroke:
            line_draw = ImageDraw.Draw(image)
            line_draw.line(outer, fill=outline, width=stroke, joint="curve")
            for ring in px_rings[1:]:
                coords = [(int(round(x)), int(round(y))) for x, y in ring]
                if len(coords) >= 2:
                    line_draw.line(coords, fill=outline, width=stroke, joint="curve")


def _draw_markers(draw: ImageDraw.ImageDraw, points: list[dict[str, Any]], bounds,
                  width: int, height: int) -> None:
    min_dim = min(width, height)
    spawn_r = max(3, min(11, int(round(min_dim * 0.006))))
    control_r = max(6, min(18, int(round(min_dim * 0.011))))
    for point in points:
        x, y = point["position"]
        cx, cy = _world_to_pixel(x, y, bounds, width, height)
        cx, cy = int(round(cx)), int(round(cy))
        if point["kind"] == "spawn":
            r = spawn_r
            team = point.get("team")
            if team == 2:
                vertices = [(cx, cy-r), (cx+r, cy+int(r*.7)), (cx-r, cy+int(r*.7))]
                fill = (145, 153, 160)
            else:
                vertices = [(cx, cy-r), (cx+r, cy), (cx, cy+r), (cx-r, cy)]
                fill = (185, 192, 197) if team == 1 else SPAWN_FILL
            draw.polygon(vertices, fill=fill, outline=SPAWN_STROKE)
            draw.line(vertices + [vertices[0]], fill=SPAWN_STROKE, width=max(1, r // 4))
        else:
            r = control_r
            area_r = max(r + 2, int(round(float(point["radius"]) * width / (bounds[2] - bounds[0]))) if point.get("radius") else int(round(r * 1.7)))
            draw.ellipse((cx-area_r, cy-area_r, cx+area_r, cy+area_r),
                         outline=(214, 208, 192), width=max(1, r // 7))
            draw.ellipse((cx-r, cy-r, cx+r, cy+r), fill=CONTROL_FILL,
                         outline=CONTROL_STROKE, width=max(1, r // 5))
            label = point["label"][:2]
            box = draw.textbbox((0, 0), label)
            tw, th = box[2] - box[0], box[3] - box[1]
            draw.text((cx - tw / 2, cy - th / 2 - 1), label, fill=(255, 255, 255))


def _draw_boundary(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    if width > 1 and height > 1:
        draw.rectangle((0, 0, width - 1, height - 1), outline=BOUNDARY_COLOR, width=max(1, min(3, round(min(width, height) / 700))))


_HTML_TEMPLATE = r'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>World of Tanks Blitz — {title}</title>
<style>
:root{{color-scheme:dark;font-family:Inter,Segoe UI,Arial,sans-serif;background:#101316;color:#e5e7e9}}
*{{box-sizing:border-box}}
html,body{{margin:0;width:100%;height:100%;overflow:hidden;background:#101316}}
#viewport{{position:fixed;inset:0;background:#101316;overflow:hidden;cursor:grab;touch-action:none}}
#viewport.dragging{{cursor:grabbing}}
canvas{{display:block;width:100%;height:100%;outline:none}}
#toolbar{{position:fixed;z-index:5;top:14px;left:14px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;max-width:calc(100vw - 28px);padding:9px 11px;background:rgba(22,26,30,.92);border:1px solid #343b41;border-radius:8px;box-shadow:0 6px 24px #0006;backdrop-filter:blur(8px)}}
#toolbar strong{{font-size:13px;font-weight:650;letter-spacing:.03em;margin:0 9px 0 2px}}
button{{font:inherit;color:#e5e7e9;background:#282e33;border:1px solid #485159;border-radius:5px;padding:6px 9px;cursor:pointer;font-size:12px}}
button:hover{{background:#343c43}}
.layers{{display:flex;gap:10px;align-items:center;padding:0 4px;color:#c4cbd0;font-size:12px}}
.layers label{{display:inline-flex;gap:5px;align-items:center;white-space:nowrap;cursor:pointer}}
input[type=checkbox]{{accent-color:#b9c3ca;margin:0}}
#status{{position:fixed;z-index:4;right:14px;bottom:14px;max-width:calc(100vw - 28px);padding:7px 10px;background:rgba(22,26,30,.9);border:1px solid #343b41;border-radius:6px;color:#cbd1d5;font:12px ui-monospace,SFMono-Regular,Consolas,monospace;pointer-events:none}}
#hint{{position:fixed;left:14px;bottom:14px;color:#8f999f;font-size:11px;text-shadow:0 1px 3px #000;pointer-events:none}}
@media(max-width:760px){{#toolbar{{gap:6px}}#toolbar strong{{width:100%}}.layers{{flex-wrap:wrap}}#hint{{display:none}}}}
</style>
</head>
<body>
<div id="viewport"><canvas id="map" aria-label="Интерактивная миникарта"></canvas></div>
<div id="toolbar">
<strong>{title}</strong>
<button id="reset" type="button">Сброс вида</button>
<button id="fullscreen" type="button">Во весь экран</button>
<div class="layers">
<label><input type="checkbox" data-layer="geometry" checked> Геометрия</label>
<label><input type="checkbox" data-layer="relief" checked> Рельеф</label>
<label><input type="checkbox" data-layer="spawn" checked> Респауны</label>
<label><input type="checkbox" data-layer="capture" checked> Захват</label>
<label><input type="checkbox" data-layer="bounds" checked> Границы</label>
</div>
</div>
<div id="hint">Колесо мыши — масштаб · левая кнопка — перемещение · наведение — координаты</div>
<div id="status">Масштаб: 100% · Координаты: —</div>
<script>
'use strict';
const DATA = {payload};
const canvas = document.getElementById('map');
const viewport = document.getElementById('viewport');
const ctx = canvas.getContext('2d', {{alpha:false}});
const statusNode = document.getElementById('status');
const layerState = {{geometry:true,relief:true,spawn:true,capture:true,bounds:true}};
const relief = new Image();
relief.src = DATA.background;
let viewWidth=0, viewHeight=0, dpr=1, fitScale=1, scale=1, panX=0, panY=0;
let dragging=false, dragX=0, dragY=0, startPanX=0, startPanY=0, lastPointer=null;
const mapWidth=DATA.width, mapHeight=DATA.height;
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
function fitView() {{
  fitScale=Math.min(viewWidth/mapWidth,viewHeight/mapHeight)*0.96;
  scale=fitScale; panX=(viewWidth-mapWidth*scale)/2; panY=(viewHeight-mapHeight*scale)/2;
}}
function resize() {{
  const hadView=viewWidth>0&&viewHeight>0&&scale>0;
  const centerMapX=hadView?(viewWidth/2-panX)/scale:mapWidth/2;
  const centerMapY=hadView?(viewHeight/2-panY)/scale:mapHeight/2;
  const relativeZoom=hadView&&fitScale>0?scale/fitScale:1;
  const rect=viewport.getBoundingClientRect();
  viewWidth=rect.width; viewHeight=rect.height; dpr=Math.max(1,Math.min(3,window.devicePixelRatio||1));
  canvas.width=Math.round(viewWidth*dpr); canvas.height=Math.round(viewHeight*dpr);
  canvas.style.width=viewWidth+'px'; canvas.style.height=viewHeight+'px';
  fitScale=Math.min(viewWidth/mapWidth,viewHeight/mapHeight)*0.96;
  if(hadView){{scale=fitScale*relativeZoom;panX=viewWidth/2-centerMapX*scale;panY=viewHeight/2-centerMapY*scale;}}
  else fitView();
  draw();
}}
function worldToMap(x,y) {{
  const b=DATA.bounds;
  return [(x-b[0])*mapWidth/(b[2]-b[0]),(b[3]-y)*mapHeight/(b[3]-b[1])];
}}
function drawGeometry() {{
  ctx.fillStyle=DATA.obstacleFill; ctx.strokeStyle=DATA.obstacleOutline;
  ctx.lineWidth=Math.max(.65,DATA.outlineWidth); ctx.globalAlpha=DATA.obstacleOpacity;
  for(const item of DATA.obstacles) {{
    const path=new Path2D();
    for(const ring of item.rings) {{
      if(!ring.length) continue;
      const p=worldToMap(ring[0][0],ring[0][1]); path.moveTo(p[0],p[1]);
      for(let i=1;i<ring.length;i++) {{ const q=worldToMap(ring[i][0],ring[i][1]); path.lineTo(q[0],q[1]); }}
      path.closePath();
    }}
    ctx.globalAlpha=DATA.obstacleOpacity; ctx.fill(path,'evenodd');
    ctx.globalAlpha=1; ctx.stroke(path);
  }}
  ctx.globalAlpha=1;
}}
function drawPoints(kind) {{
  const r=kind==='spawn'?Math.max(3,Math.min(11,Math.min(mapWidth,mapHeight)*.006)):Math.max(6,Math.min(18,Math.min(mapWidth,mapHeight)*.011));
  for(const p of DATA.points) {{ if(p.kind!==kind) continue;
    const [x,y]=worldToMap(p.position[0],p.position[1]);
    if(kind==='spawn') {{
      ctx.beginPath();
      if(Number(p.team)===2) {{ctx.moveTo(x,y-r);ctx.lineTo(x+r,y+r*.7);ctx.lineTo(x-r,y+r*.7);}}
      else {{ctx.moveTo(x,y-r);ctx.lineTo(x+r,y);ctx.lineTo(x,y+r);ctx.lineTo(x-r,y);}}
      ctx.closePath();ctx.fillStyle=Number(p.team)===1?'#b9c0c5':(Number(p.team)===2?'#91999f':'#aeb4b9');
      ctx.strokeStyle='#24282c';ctx.lineWidth=Math.max(1,r/4);ctx.fill();ctx.stroke();
    }} else {{
      const areaRadius=p.radius ? p.radius*mapWidth/(DATA.bounds[2]-DATA.bounds[0]) : r*1.7;
      ctx.beginPath();ctx.arc(x,y,Math.max(r+2,areaRadius),0,Math.PI*2);ctx.strokeStyle='#d6d0c0';ctx.globalAlpha=.72;ctx.lineWidth=Math.max(1,r/7);ctx.stroke();ctx.globalAlpha=1;
      ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle='#30363b';ctx.strokeStyle='#f2eee5';ctx.lineWidth=Math.max(1,r/5);ctx.fill();ctx.stroke();
      ctx.fillStyle='#fff';ctx.font=`600 ${{Math.max(9,r*1.05)}}px Segoe UI,Arial`;ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(p.label,x,y+.5);
    }}
  }}
}}
function renderMap() {{
  ctx.setTransform(1,0,0,1,0,0);ctx.fillStyle='#101316';ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.setTransform(dpr*scale,0,0,dpr*scale,dpr*panX,dpr*panY);
  if(layerState.relief && relief.complete && relief.naturalWidth) ctx.drawImage(relief,0,0,mapWidth,mapHeight);
  if(layerState.geometry) drawGeometry();
  if(layerState.spawn) drawPoints('spawn');
  if(layerState.capture) drawPoints('control');
  if(layerState.bounds) {{ctx.strokeStyle='#ebe6da';ctx.lineWidth=Math.max(.8,1.3/scale);ctx.strokeRect(.5,.5,mapWidth-1,mapHeight-1);}}
  updateStatus();
}}
function draw() {{ renderMap(); }}
function updateStatus() {{
  const percent=fitScale?Math.round(scale/fitScale*100):100;
  let coord='—';
  if(lastPointer) {{
    const px=(lastPointer.x-panX)/scale,py=(lastPointer.y-panY)/scale;
    if(px>=0&&py>=0&&px<=mapWidth&&py<=mapHeight) {{
      const b=DATA.bounds,x=b[0]+px/mapWidth*(b[2]-b[0]),y=b[3]-py/mapHeight*(b[3]-b[1]);
      coord=`${{x.toFixed(1)}}, ${{y.toFixed(1)}}`;
    }}
  }}
  statusNode.textContent=`Масштаб: ${{percent}}% · Координаты X,Y: ${{coord}}`;
}}
function pointerPosition(event) {{const r=canvas.getBoundingClientRect();return {{x:event.clientX-r.left,y:event.clientY-r.top}};}}
canvas.addEventListener('pointerdown',event=>{{
  if(event.button!==0) return;dragging=true;dragX=event.clientX;dragY=event.clientY;startPanX=panX;startPanY=panY;
  viewport.classList.add('dragging');canvas.setPointerCapture(event.pointerId);
}});
canvas.addEventListener('pointermove',event=>{{
  const p=pointerPosition(event);lastPointer=p;
  if(dragging) {{panX=startPanX+(event.clientX-dragX);panY=startPanY+(event.clientY-dragY);}}
  draw();
}});
function stopDrag() {{dragging=false;viewport.classList.remove('dragging');}}
canvas.addEventListener('pointerup',stopDrag);canvas.addEventListener('pointercancel',stopDrag);canvas.addEventListener('pointerleave',()=>{{if(!dragging){{lastPointer=null;draw();}}}});
canvas.addEventListener('wheel',event=>{{
  event.preventDefault();const p=pointerPosition(event);const old=scale;
  const factor=Math.exp(-event.deltaY*.0015);const next=clamp(old*factor,fitScale*.25,fitScale*16);
  const mapX=(p.x-panX)/old,mapY=(p.y-panY)/old;scale=next;panX=p.x-mapX*next;panY=p.y-mapY*next;lastPointer=p;draw();
}},{{passive:false}});
document.getElementById('reset').addEventListener('click',()=>{{fitView();lastPointer=null;draw();}});
document.getElementById('fullscreen').addEventListener('click',async()=>{{
  try {{if(!document.fullscreenElement) await document.documentElement.requestFullscreen();else await document.exitFullscreen();}}
  catch(error) {{statusNode.textContent='Полноэкранный режим недоступен в этом браузере';}}
}});
document.querySelectorAll('input[data-layer]').forEach(input=>input.addEventListener('change',()=>{{layerState[input.dataset.layer]=input.checked;draw();}}));
relief.onload=draw;window.addEventListener('resize',resize);document.addEventListener('fullscreenchange',resize);
resize();
</script>
</body></html>'''


def prepare_minimap_scene(background_rgb: np.ndarray,
                          bounds: tuple[float, float, float, float],
                          obstacles: Iterable[Any],
                          pixels_per_meter: float = 1.0,
                          obstacle_fill: str = DEFAULT_FILL,
                          obstacle_outline: str = DEFAULT_OUTLINE,
                          obstacle_opacity: float = 0.78,
                          obstacle_outline_width: float = 1.0,
                          min_obstacle_area: float = 0.5,
                          max_side: int = 8192) -> dict[str, Any]:
    """Prepare the heightmap and map geometry once for both game modes."""
    x0, y0, x1, y1 = map(float, bounds)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        raise ValueError("Некорректные границы миникарты")
    ppm = float(pixels_per_meter)
    if not math.isfinite(ppm) or ppm <= 0:
        raise ValueError("pixels_per_meter должен быть положительным числом")
    width = max(1, int(round((x1 - x0) * ppm)))
    height = max(1, int(round((y1 - y0) * ppm)))
    factor = min(1.0, max_side / float(max(width, height)))
    if width * height > 48_000_000:
        factor = min(factor, math.sqrt(48_000_000 / float(width * height)))
    if factor < 1:
        ppm *= factor
        width = max(1, int(round((x1 - x0) * ppm)))
        height = max(1, int(round((y1 - y0) * ppm)))

    source = Image.fromarray(np.asarray(background_rgb, dtype=np.uint8), "RGB")
    if source.size != (width, height):
        source = source.resize((width, height), Image.Resampling.BILINEAR)
    buffer = io.BytesIO()
    source.save(buffer, format="PNG", optimize=True)
    background_uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    obstacles_data = _obstacle_payload(obstacles, float(min_obstacle_area))
    fill, outline = _rgb(obstacle_fill), _rgb(obstacle_outline)
    base_image = source.copy()
    _draw_obstacles(base_image, obstacles_data, (x0, y0, x1, y1), width, height,
                    fill, outline, obstacle_opacity, obstacle_outline_width)
    _draw_boundary(ImageDraw.Draw(base_image), width, height)
    return {
        "bounds": (x0, y0, x1, y1), "width": width, "height": height,
        "pixels_per_meter": round(ppm, 6), "base_image": base_image,
        "background_uri": background_uri,
        "obstacles": obstacles_data,
        "obstacle_fill": str(obstacle_fill), "obstacle_outline": str(obstacle_outline),
        "obstacle_opacity": float(obstacle_opacity),
        "obstacle_outline_width": float(obstacle_outline_width),
    }


def render_mode_minimap(output_base: str, background_rgb: np.ndarray,
                        bounds: tuple[float, float, float, float],
                        obstacles: Iterable[Any], points: Iterable[dict[str, Any]],
                        pixels_per_meter: float = 1.0,
                        obstacle_fill: str = DEFAULT_FILL,
                        obstacle_outline: str = DEFAULT_OUTLINE,
                        obstacle_opacity: float = 0.78,
                        obstacle_outline_width: float = 1.0,
                        min_obstacle_area: float = 0.5,
                        max_side: int = 8192,
                        _prepared: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render a mode from one shared prepared map scene.

    ``_prepared`` is generated once by :func:`prepare_minimap_scene` and reused
    for Encounter and Supremacy. The same geometry payload and relief pixels
    feed both the PNG and the standalone HTML Canvas output.
    """
    if _prepared is None:
        _prepared = prepare_minimap_scene(
            background_rgb, bounds, obstacles, pixels_per_meter,
            obstacle_fill, obstacle_outline, obstacle_opacity,
            obstacle_outline_width, min_obstacle_area, max_side)
    expected_bounds = tuple(map(float, bounds))
    if expected_bounds != tuple(_prepared["bounds"]):
        raise ValueError("Prepared minimap bounds do not match render bounds")

    x0, y0, x1, y1 = _prepared["bounds"]
    width, height = int(_prepared["width"]), int(_prepared["height"])
    ppm = float(_prepared["pixels_per_meter"])
    obstacles_data = _prepared["obstacles"]
    points_data = _points_payload(points, (x0, y0, x1, y1))

    # Geometry and boundary are rasterized once in prepare_minimap_scene and
    # shared by the two modes; only mode-specific markers are added here.
    png = _prepared["base_image"].copy()
    _draw_markers(ImageDraw.Draw(png), points_data, (x0, y0, x1, y1), width, height)

    os.makedirs(os.path.dirname(os.path.abspath(output_base)), exist_ok=True)
    png_path = output_base + ".png"
    html_path = output_base + ".html"
    png.save(png_path, format="PNG", optimize=True)

    payload = {
        "bounds": [x0, y0, x1, y1], "width": width, "height": height,
        "background": _prepared["background_uri"], "obstacles": obstacles_data, "points": points_data,
        "obstacleFill": _prepared["obstacle_fill"], "obstacleOutline": _prepared["obstacle_outline"],
        "obstacleOpacity": obstacle_opacity,
        "outlineWidth": obstacle_outline_width,
    }
    title = html.escape(Path(output_base).name.replace("_minimap_", " — "))
    document = _HTML_TEMPLATE.format(title=title, payload=json.dumps(payload, ensure_ascii=False,
                                 separators=(",", ":")).replace("</", "<\\/"))
    Path(html_path).write_text(document, encoding="utf-8")

    return {
        "png": png_path, "html": html_path, "width_px": width, "height_px": height,
        "pixels_per_meter": round(ppm, 6), "world_bounds": [x0, y0, x1, y1],
        "obstacle_count": len(obstacles_data),
        "spawn_points": sum(p["kind"] == "spawn" for p in points_data),
        "capture_points": sum(p["kind"] == "control" for p in points_data),
    }
