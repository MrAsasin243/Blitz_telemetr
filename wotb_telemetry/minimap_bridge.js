/* Dashboard bridge for the self-contained WoT Blitz minimap.
 * Loaded only when a stored map HTML is served from the dashboard.
 * The standalone HTML remains independent of this file.
 */
(() => {
  "use strict";

  if (window.__wotbDashboardBridgeInstalled) return;
  window.__wotbDashboardBridgeInstalled = true;

  let telemetry = null;
  let lastHoverKey = "";
  let lastSelectedKey = "";

  const colorFor = (relation) => ({
    self: "#4cc9f0",
    ally: "#35d07f",
    enemy: "#ff5d73",
    roster_unknown: "#aeb7c2",
    unknown: "#aeb7c2"
  }[relation] || "#aeb7c2");

  function mapPoint(x, z) {
    if (!Number.isFinite(x) || !Number.isFinite(z) ||
        typeof worldToMap !== "function") return null;
    const point = worldToMap(x, z);
    return Array.isArray(point) && point.length >= 2 &&
      Number.isFinite(point[0]) && Number.isFinite(point[1]) ? point : null;
  }

  function drawCircle(point, radius, fill, stroke = "#101316", lineWidth = 1.4) {
    if (!point) return;
    ctx.beginPath();
    ctx.arc(point[0], point[1], radius / scale, 0, Math.PI * 2);
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.lineWidth = lineWidth / scale;
    ctx.strokeStyle = stroke;
    ctx.stroke();
  }

  function drawLine(points, color, width, alpha = 0.9) {
    if (!Array.isArray(points) || !points.length) return;
    ctx.beginPath();
    let started = false;
    for (const raw of points) {
      if (!Array.isArray(raw) || raw.length < 4) continue;
      const p = mapPoint(raw[1], raw[3]);
      if (!p) continue;
      if (!started) {
        ctx.moveTo(p[0], p[1]);
        started = true;
      } else {
        ctx.lineTo(p[0], p[1]);
      }
    }
    if (!started) return;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = width / scale;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
    ctx.restore();
  }

  function drawLabel(text, point, color, highlighted) {
    if (!point || !text) return;
    const label = String(text).slice(0, 18);
    ctx.save();
    ctx.font = `${11 / scale}px Segoe UI, Arial, sans-serif`;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 3 / scale;
    ctx.strokeStyle = "rgba(10,14,18,.9)";
    ctx.strokeText(label, point[0] + 8 / scale, point[1] - 7 / scale);
    ctx.fillStyle = highlighted ? "#ffffff" : color;
    ctx.fillText(label, point[0] + 8 / scale, point[1] - 7 / scale);
    ctx.restore();
  }

  function currentPostPoint() {
    if (!telemetry || telemetry.kind !== "post" ||
        !Array.isArray(telemetry.points) || !telemetry.points.length) return null;
    const index = Math.max(0, Math.min(
      telemetry.points.length - 1, Number(telemetry.frame) || 0
    ));
    const point = telemetry.points[index];
    return Array.isArray(point) ? mapPoint(point[1], point[3]) : null;
  }

  function drawPost() {
    const points = telemetry.points || [];
    drawLine(points, "#4c8dff", 5, 0.30);
    drawLine(points, "#4c8dff", 2, 0.98);

    const first = points.length ? mapPoint(points[0][1], points[0][3]) : null;
    const last = points.length ? mapPoint(points[points.length - 1][1], points[points.length - 1][3]) : null;
    drawCircle(first, 5, "#3ddc97");
    if (last) {
      ctx.save();
      ctx.fillStyle = "#ff5d73";
      ctx.strokeStyle = "#101316";
      ctx.lineWidth = 1.5 / scale;
      ctx.fillRect(last[0] - 4.5 / scale, last[1] - 4.5 / scale, 9 / scale, 9 / scale);
      ctx.strokeRect(last[0] - 4.5 / scale, last[1] - 4.5 / scale, 9 / scale, 9 / scale);
      ctx.restore();
    }

    for (const marker of telemetry.markers || []) {
      const p = mapPoint(marker.x, marker.z);
      if (!p) continue;
      const color = marker.category === "battle" ? "#ffb703" :
        marker.category === "self" ? "#4cc9f0" :
        marker.category === "log" ? "#b9a2ff" : "#8a98a6";
      drawCircle(p, marker.marker_id === telemetry.hoverMarkerId ? 5.2 : 3.2, color,
        marker.marker_id === telemetry.selectedMarkerId ? "#ffffff" : "#101316",
        marker.marker_id === telemetry.selectedMarkerId ? 2 : 1.2);
    }

    const current = currentPostPoint();
    if (current) {
      drawCircle(current, 8, "rgba(76,201,240,.25)", "transparent", 0);
      drawCircle(current, 4.5, "#ffffff", "#4cc9f0", 2);
    }
  }

  function drawLive() {
    const tracks = Array.isArray(telemetry.tracks) ? telemetry.tracks : [];
    for (const track of tracks) {
      if (!track || !Array.isArray(track.segments)) continue;
      const color = colorFor(track.relation);
      const highlighted = String(track.entity_id) === String(
        telemetry.hoverVehicleId ?? telemetry.selectedVehicleId ?? ""
      );
      for (const segment of track.segments) {
        drawLine(segment, color, highlighted ? 3 : 1.8, highlighted ? 1 : 0.82);
      }
    }

    const vehicles = Array.isArray(telemetry.vehicles) ? telemetry.vehicles : [];
    for (const vehicle of vehicles) {
      if (!vehicle || !vehicle.position) continue;
      const p = mapPoint(vehicle.position.x, vehicle.position.z);
      if (!p) continue;
      const id = String(vehicle.entity_id);
      const highlighted = id === String(telemetry.hoverVehicleId ?? telemetry.selectedVehicleId ?? "");
      const color = colorFor(vehicle.relation);
      if (highlighted) drawCircle(p, 10, "transparent", "#ffffff", 2);
      drawCircle(p, vehicle.relation === "self" ? 6 : 4.7, color);
      drawLabel(vehicle.nickname || `#${id}`, p, color, highlighted);
    }
  }

  function renderOverlay() {
    if (!telemetry || typeof ctx === "undefined" || typeof scale !== "number" ||
        !Number.isFinite(scale) || scale <= 0 ||
        typeof dpr !== "number" || typeof panX !== "number" || typeof panY !== "number") return;

    ctx.save();
    // Exactly the same world-to-canvas transform used by relief and geometry.
    ctx.setTransform(dpr * scale, 0, 0, dpr * scale, dpr * panX, dpr * panY);
    if (telemetry.kind === "live") drawLive();
    else if (telemetry.kind === "post") drawPost();
    ctx.restore();
  }

  function screenPoint(raw) {
    const p = mapPoint(raw.x, raw.z);
    if (!p) return null;
    return { x: panX + p[0] * scale, y: panY + p[1] * scale };
  }

  function nearestItem(event) {
    const rect = canvas.getBoundingClientRect();
    const cursor = { x: event.clientX - rect.left, y: event.clientY - rect.top };
    let best = null;
    let bestDistance = 11;

    if (telemetry && telemetry.kind === "live") {
      for (const vehicle of telemetry.vehicles || []) {
        if (!vehicle || !vehicle.position) continue;
        const p = screenPoint(vehicle.position);
        if (!p) continue;
        const distance = Math.hypot(cursor.x - p.x, cursor.y - p.y);
        if (distance < bestDistance) {
          bestDistance = distance;
          best = { kind: "vehicle", id: vehicle.entity_id, vehicle };
        }
      }
    } else if (telemetry && telemetry.kind === "post") {
      for (const marker of telemetry.markers || []) {
        const p = screenPoint(marker);
        if (!p) continue;
        const distance = Math.hypot(cursor.x - p.x, cursor.y - p.y);
        if (distance < bestDistance) {
          bestDistance = distance;
          best = { kind: "marker", id: marker.marker_id, marker };
        }
      }
    }
    return best;
  }

  function sendInteraction(action, item) {
    if (!item) return;
    const message = { type: "wotb:minimap:interaction", action, item };
    window.parent.postMessage(message, window.location.origin);
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent || event.origin !== window.location.origin) return;
    const message = event.data;
    if (!message || message.type !== "wotb:minimap:telemetry" ||
        !message.payload || typeof message.payload !== "object") return;
    telemetry = message.payload;
    renderOverlay();
  });

  canvas.addEventListener("pointermove", (event) => {
    const item = nearestItem(event);
    const key = item ? `${item.kind}:${item.id}` : "";
    if (key === lastHoverKey) return;
    lastHoverKey = key;
    if (item) sendInteraction("hover", item);
    else window.parent.postMessage({
      type: "wotb:minimap:interaction", action: "hover-clear"
    }, window.location.origin);
  });

  canvas.addEventListener("pointerleave", () => {
    if (!lastHoverKey) return;
    lastHoverKey = "";
    window.parent.postMessage({
      type: "wotb:minimap:interaction", action: "hover-clear"
    }, window.location.origin);
  });

  canvas.addEventListener("click", (event) => {
    const item = nearestItem(event);
    if (!item) return;
    const key = `${item.kind}:${item.id}`;
    if (key === lastSelectedKey) lastSelectedKey = "";
    else lastSelectedKey = key;
    sendInteraction("select", item);
  });

  const previousRenderMap = window.renderMap;
  if (typeof previousRenderMap === "function") {
    window.renderMap = function (...args) {
      previousRenderMap.apply(this, args);
      renderOverlay();
    };
  }
})();
