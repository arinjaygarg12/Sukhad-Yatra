// Interactive HiDPI Canvas atlas map of India with pan/zoom, radius rings, hubs, and animated routes.

import {
  AMBIENT_CORRIDORS,
  ANDAMAN_DOTS,
  ANDAMAN_POLYS,
  INDIA_OUTLINE,
  MAJOR_RIVERS,
  REFERENCE_CITIES,
  SRI_LANKA_OUTLINE,
} from "/static/india_geo.js?v=5";

const INDIA_BOUNDS = {
  minLon: 66.8,
  maxLon: 98.4,
  minLat: 5.5,
  maxLat: 37.9,
};

function readPalette() {
  const s = getComputedStyle(document.documentElement);
  const g = (name, fb) => s.getPropertyValue(name).trim() || fb;
  return {
    ocean1: g("--map-ocean-1", "#eef6fb"),
    ocean2: g("--map-ocean-2", "#d3e7f5"),
    grid: g("--map-grid", "rgba(15,76,92,0.08)"),
    land: g("--map-land", "#fcfdfa"),
    landStroke: g("--map-land-stroke", "#769c88"),
    landShadow: g("--map-land-shadow", "rgba(20,62,74,0.14)"),
    river: g("--map-river", "rgba(56,152,214,0.34)"),
    island: g("--map-island", "#e3ece5"),
    label: g("--map-label", "#324a3f"),
    bgElevated: g("--bg-elevated", "#ffffff"),
    origin: g("--origin", "#16a34a"),
    dest: g("--dest", "#e11d48"),
    rail: g("--rail", "#0d9488"),
    flight: g("--flight", "#2563eb"),
    bus: g("--bus", "#d97706"),
    transfer: g("--transfer", "#7c3aed"),
    muted: g("--text-muted", "#697d73"),
  };
}

function latToMerc(lat) {
  const rad = (lat * Math.PI) / 180;
  return (Math.log(Math.tan(Math.PI / 4 + rad / 2)) * 180) / Math.PI;
}

function mercToLat(y) {
  const radY = (y * Math.PI) / 180;
  return (2 * Math.atan(Math.exp(radY)) - Math.PI / 2) * (180 / Math.PI);
}

export class IndiaAtlasMap {
  constructor(canvas, tooltipEl) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tooltipEl = tooltipEl;
    this.palette = readPalette();
    this.reducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    this.width = 640;
    this.height = 560;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);

    // Camera state in lon + mercator-y center + zoom multiplier
    const centerLon = (INDIA_BOUNDS.minLon + INDIA_BOUNDS.maxLon) / 2;
    const centerY = (latToMerc(INDIA_BOUNDS.minLat) + latToMerc(INDIA_BOUNDS.maxLat)) / 2;
    this.cam = { lon: centerLon, my: centerY, zoom: 1 };
    this.targetCam = { ...this.cam };

    // Data state
    this.origin = null;
    this.dest = null;
    this.originRadiusKm = 80;
    this.destRadiusKm = 80;
    this.includedOriginHubs = [];
    this.excludedOriginHubs = [];
    this.includedDestHubs = [];
    this.excludedDestHubs = [];
    this.routes = [];
    this.selectedRouteIndex = -1;

    // Interaction state
    this.dragging = false;
    this.lastPointer = null;
    this.pinchDist = null;
    this.hitTargets = [];
    this.hoveredKey = null;
    this.phase = 0;
    this.rafId = null;

    this._cityLookup = new Map(REFERENCE_CITIES.map((c) => [c.name, c]));
    this._bindEvents();
    this._resize();
    this._startLoop();
  }

  refreshTheme() {
    this.palette = readPalette();
    this.render();
  }

  setPreviewData(preview) {
    this.origin = preview.origin || null;
    this.dest = preview.dest || null;
    this.originRadiusKm = preview.originRadiusKm ?? this.originRadiusKm;
    this.destRadiusKm = preview.destRadiusKm ?? this.destRadiusKm;
    this.includedOriginHubs = preview.included_origin_hubs || [];
    this.excludedOriginHubs = preview.excluded_origin_hubs || [];
    this.includedDestHubs = preview.included_dest_hubs || [];
    this.excludedDestHubs = preview.excluded_dest_hubs || [];
    this.render();
  }

  setRoutes(routes, selectedIndex = 0) {
    this.routes = Array.isArray(routes) ? routes : [];
    this.selectedRouteIndex = this.routes.length > 0 ? selectedIndex : -1;
    if (this.origin && this.dest) {
      this.fitCorridor();
    } else {
      this.render();
    }
  }

  setSelectedRoute(index) {
    this.selectedRouteIndex = index;
    this.render();
  }

  clearRoutes() {
    this.routes = [];
    this.selectedRouteIndex = -1;
    this.render();
  }

  _baseScale() {
    const lonSpan = INDIA_BOUNDS.maxLon - INDIA_BOUNDS.minLon;
    const mySpan = latToMerc(INDIA_BOUNDS.maxLat) - latToMerc(INDIA_BOUNDS.minLat);
    const pad = 28;
    const sx = (this.width - pad * 2) / lonSpan;
    const sy = (this.height - pad * 2) / mySpan;
    return Math.min(sx, sy);
  }

  project(lat, lon) {
    const scale = this._baseScale() * this.cam.zoom;
    const x = this.width / 2 + (lon - this.cam.lon) * scale;
    const y = this.height / 2 - (latToMerc(lat) - this.cam.my) * scale;
    return [x, y];
  }

  unproject(x, y) {
    const scale = this._baseScale() * this.cam.zoom;
    const lon = this.cam.lon + (x - this.width / 2) / scale;
    const my = this.cam.my - (y - this.height / 2) / scale;
    return [mercToLat(my), lon];
  }

  kmToPixels(km, lat) {
    // At latitude `lat`, Web Mercator scales degrees uniformly by sec(lat),
    // so 1 degree of longitude (111.32 * cos(lat) km) is always `scale` pixels
    // and `km` converts via sec(lat) / 111.32.
    const cosLat = Math.max(0.25, Math.cos((lat * Math.PI) / 180));
    const scale = this._baseScale() * this.cam.zoom;
    return (km / (111.32 * cosLat)) * scale;
  }

  zoomBy(factor, anchorX = this.width / 2, anchorY = this.height / 2) {
    const nextZoom = Math.max(0.85, Math.min(12, this.targetCam.zoom * factor));
    const [latBefore, lonBefore] = this.unproject(anchorX, anchorY);
    this.targetCam.zoom = nextZoom;
    const scaleNext = this._baseScale() * nextZoom;
    this.targetCam.lon = lonBefore - (anchorX - this.width / 2) / scaleNext;
    this.targetCam.my = latToMerc(latBefore) + (anchorY - this.height / 2) / scaleNext;
    this._clampCamera();
  }

  resetView() {
    this.targetCam = {
      lon: (INDIA_BOUNDS.minLon + INDIA_BOUNDS.maxLon) / 2,
      my: (latToMerc(INDIA_BOUNDS.minLat) + latToMerc(INDIA_BOUNDS.maxLat)) / 2,
      zoom: 1,
    };
  }

  fitCorridor() {
    const pts = [];
    if (this.origin) pts.push([this.origin.latitude, this.origin.longitude]);
    if (this.dest) pts.push([this.dest.latitude, this.dest.longitude]);
    const active = this.routes[this.selectedRouteIndex];
    if (active) {
      pts.push([active.origin_hub.latitude, active.origin_hub.longitude]);
      pts.push([active.dest_hub.latitude, active.dest_hub.longitude]);
      if (active.transfer_hub) {
        pts.push([active.transfer_hub.latitude, active.transfer_hub.longitude]);
      }
    }
    if (pts.length === 0) {
      this.resetView();
      return;
    }
    if (pts.length === 1) {
      this.targetCam = { lon: pts[0][1], my: latToMerc(pts[0][0]), zoom: 3.4 };
      return;
    }
    let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
    for (const [la, lo] of pts) {
      if (la < minLat) minLat = la;
      if (la > maxLat) maxLat = la;
      if (lo < minLon) minLon = lo;
      if (lo > maxLon) maxLon = lo;
    }
    const rDeg = Math.max(this.originRadiusKm, this.destRadiusKm) / 111.0;
    minLat -= rDeg * 0.65;
    maxLat += rDeg * 0.65;
    minLon -= rDeg * 0.85;
    maxLon += rDeg * 0.85;

    const lonSpan = Math.max(2.2, maxLon - minLon);
    const mySpan = Math.max(2.2, latToMerc(maxLat) - latToMerc(minLat));
    const base = this._baseScale();
    const fitZoomX = ((this.width * 0.78) / lonSpan) / base;
    const fitZoomY = ((this.height * 0.76) / mySpan) / base;
    const zoom = Math.max(1.0, Math.min(7.5, Math.min(fitZoomX, fitZoomY)));

    this.targetCam = {
      lon: (minLon + maxLon) / 2,
      my: (latToMerc(minLat) + latToMerc(maxLat)) / 2,
      zoom,
    };
    this._clampCamera();
  }

  _clampCamera() {
    this.targetCam.lon = Math.max(60, Math.min(104, this.targetCam.lon));
    const minMy = latToMerc(2);
    const maxMy = latToMerc(42);
    this.targetCam.my = Math.max(minMy, Math.min(maxMy, this.targetCam.my));
  }

  _resize() {
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    this.width = rect.width;
    this.height = rect.height;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.canvas.width = Math.round(this.width * this.dpr);
    this.canvas.height = Math.round(this.height * this.dpr);
    this.render();
  }

  _bindEvents() {
    if (window.ResizeObserver) {
      this._ro = new ResizeObserver(() => this._resize());
      this._ro.observe(this.canvas);
    } else {
      window.addEventListener("resize", () => this._resize());
    }

    this.canvas.addEventListener("pointerdown", (e) => {
      this.dragging = true;
      this.lastPointer = { x: e.clientX, y: e.clientY };
      this.canvas.setPointerCapture(e.pointerId);
    });

    this.canvas.addEventListener("pointermove", (e) => {
      const rect = this.canvas.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;

      if (this.dragging && this.lastPointer) {
        const dx = e.clientX - this.lastPointer.x;
        const dy = e.clientY - this.lastPointer.y;
        const scale = this._baseScale() * this.cam.zoom;
        this.cam.lon -= dx / scale;
        this.cam.my += dy / scale;
        this.targetCam.lon = this.cam.lon;
        this.targetCam.my = this.cam.my;
        this._clampCamera();
        this.lastPointer = { x: e.clientX, y: e.clientY };
        this.render();
        return;
      }

      this._updateHover(px, py);
    });

    const endDrag = () => {
      this.dragging = false;
      this.lastPointer = null;
    };
    this.canvas.addEventListener("pointerup", endDrag);
    this.canvas.addEventListener("pointercancel", endDrag);
    this.canvas.addEventListener("pointerleave", () => {
      endDrag();
      this.hoveredKey = null;
      this.tooltipEl.classList.add("hidden");
    });

    this.canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const rect = this.canvas.getBoundingClientRect();
        const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
        this.zoomBy(factor, e.clientX - rect.left, e.clientY - rect.top);
      },
      { passive: false }
    );

    this.canvas.addEventListener("dblclick", (e) => {
      const rect = this.canvas.getBoundingClientRect();
      this.zoomBy(1.75, e.clientX - rect.left, e.clientY - rect.top);
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !this.rafId) this._startLoop();
    });
  }

  _updateHover(px, py) {
    let best = null;
    let bestDist = 14;
    for (const t of this.hitTargets) {
      const d = Math.hypot(t.x - px, t.y - py);
      if (d < bestDist) {
        bestDist = d;
        best = t;
      }
    }
    if (!best) {
      this.hoveredKey = null;
      this.tooltipEl.classList.add("hidden");
      return;
    }
    this.hoveredKey = best.key;
    this.tooltipEl.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = best.title;
    const span = document.createElement("span");
    span.textContent = best.sub;
    this.tooltipEl.appendChild(strong);
    this.tooltipEl.appendChild(span);

    const tx = Math.min(this.width - 230, Math.max(10, best.x + 12));
    const ty = Math.max(10, Math.min(this.height - 64, best.y - 18));
    this.tooltipEl.style.left = `${tx}px`;
    this.tooltipEl.style.top = `${ty}px`;
    this.tooltipEl.classList.remove("hidden");
  }

  _startLoop() {
    const tick = () => {
      if (document.hidden) {
        this.rafId = null;
        return;
      }
      // Smooth camera interpolation
      const dLon = this.targetCam.lon - this.cam.lon;
      const dMy = this.targetCam.my - this.cam.my;
      const dZoom = this.targetCam.zoom - this.cam.zoom;
      const lerp = this.reducedMotion ? 1 : 0.14;

      if (Math.abs(dLon) > 0.0005 || Math.abs(dMy) > 0.0005 || Math.abs(dZoom) > 0.001) {
        this.cam.lon += dLon * lerp;
        this.cam.my += dMy * lerp;
        this.cam.zoom += dZoom * lerp;
      }

      if (!this.reducedMotion) {
        this.phase = (this.phase + 0.014) % 1;
      }
      this.render();
      this.rafId = requestAnimationFrame(tick);
    };
    this.rafId = requestAnimationFrame(tick);
  }

  _tracePolygon(ctx, coords) {
    if (!coords || !coords.length) return;
    ctx.beginPath();
    coords.forEach(([lat, lon], idx) => {
      const [x, y] = this.project(lat, lon);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.closePath();
  }

  _drawCurvedLeg(ctx, aLat, aLon, bLat, bLon, color, width, dashed = false, curvature = 0.16, animateDot = false) {
    const [x1, y1] = this.project(aLat, aLon);
    const [x2, y2] = this.project(bLat, bLon);
    const dx = x2 - x1;
    const dy = y2 - y1;
    const dist = Math.hypot(dx, dy);
    if (dist < 1) return;
    const nx = -dy / dist;
    const ny = dx / dist;
    const offset = Math.min(95, dist * curvature);
    const cx = (x1 + x2) / 2 + nx * offset;
    const cy = (y1 + y2) / 2 + ny * offset;

    ctx.save();
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.quadraticCurveTo(cx, cy, x2, y2);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = "round";
    if (dashed) {
      ctx.setLineDash([6, 5]);
      ctx.lineDashOffset = -this.phase * 22;
    }
    ctx.stroke();

    if (animateDot && !this.reducedMotion) {
      const t = this.phase;
      const mt = 1 - t;
      const px = mt * mt * x1 + 2 * mt * t * cx + t * t * x2;
      const py = mt * mt * y1 + 2 * mt * t * cy + t * t * y2;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(px, py, width + 3.2, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.25;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(px, py, width * 0.75 + 1.4, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(px, py, width * 0.45 + 0.8, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
    ctx.restore();
  }

  _drawPillLabel(ctx, x, y, text, borderColor) {
    ctx.save();
    ctx.font = '700 10.5px "Inter", system-ui, sans-serif';
    const w = ctx.measureText(text).width + 12;
    const h = 19;
    const rx = x - w / 2;
    const ry = y - h - 10;
    ctx.beginPath();
    ctx.roundRect(rx, ry, w, h, 6);
    ctx.fillStyle = this.palette.bgElevated;
    ctx.fill();
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 1.25;
    ctx.stroke();
    ctx.fillStyle = this.palette.label;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x, ry + h / 2 + 0.5);
    ctx.restore();
  }

  render() {
    const ctx = this.ctx;
    const p = this.palette;
    this.hitTargets = [];

    ctx.save();
    ctx.scale(this.dpr, this.dpr);

    // 1. Ocean background gradient
    const bg = ctx.createRadialGradient(
      this.width * 0.45,
      this.height * 0.4,
      30,
      this.width * 0.5,
      this.height * 0.5,
      Math.max(this.width, this.height) * 0.75
    );
    bg.addColorStop(0, p.ocean1);
    bg.addColorStop(1, p.ocean2);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, this.width, this.height);

    // 2. Subtle graticule lines (every 5°)
    ctx.strokeStyle = p.grid;
    ctx.lineWidth = 1;
    for (let lon = 65; lon <= 100; lon += 5) {
      const [x1, y1] = this.project(5, lon);
      const [x2, y2] = this.project(39, lon);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }
    for (let lat = 5; lat <= 38; lat += 5) {
      const [x1, y1] = this.project(lat, 65);
      const [x2, y2] = this.project(lat, 100);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    // 3. Soft Sri Lanka neighbor silhouette
    ctx.fillStyle = p.island;
    this._tracePolygon(ctx, SRI_LANKA_OUTLINE);
    ctx.fill();

    // 4. India mainland shadow + landmass
    ctx.save();
    ctx.shadowColor = p.landShadow;
    ctx.shadowBlur = 18;
    ctx.shadowOffsetY = 6;
    ctx.fillStyle = p.land;
    this._tracePolygon(ctx, INDIA_OUTLINE);
    ctx.fill();
    ctx.restore();

    ctx.strokeStyle = p.landStroke;
    ctx.lineWidth = 1.2;
    this._tracePolygon(ctx, INDIA_OUTLINE);
    ctx.stroke();

    // Andaman & Nicobar + Lakshadweep
    ctx.fillStyle = p.land;
    ctx.strokeStyle = p.landStroke;
    ctx.lineWidth = 0.85;
    for (const poly of ANDAMAN_POLYS) {
      this._tracePolygon(ctx, poly);
      ctx.fill();
      ctx.stroke();
    }
    for (const [lat, lon] of ANDAMAN_DOTS) {
      const [x, y] = this.project(lat, lon);
      ctx.beginPath();
      ctx.arc(x, y, 2, 0, Math.PI * 2);
      ctx.fill();
    }

    // 5. Major rivers (smooth quadratic curves)
    ctx.save();
    ctx.strokeStyle = p.river;
    ctx.lineWidth = 1.25;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    for (const river of MAJOR_RIVERS) {
      if (river.length < 2) continue;
      const pts = river.map(([lat, lon]) => this.project(lat, lon));
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length - 1; i++) {
        const mx = (pts[i][0] + pts[i + 1][0]) / 2;
        const my = (pts[i][1] + pts[i + 1][1]) / 2;
        ctx.quadraticCurveTo(pts[i][0], pts[i][1], mx, my);
      }
      const last = pts[pts.length - 1];
      ctx.lineTo(last[0], last[1]);
      ctx.stroke();
    }
    ctx.restore();

    // 6. Ambient corridors when no active route search
    if (!this.routes.length && !(this.origin && this.dest)) {
      ctx.save();
      ctx.globalAlpha = 0.28;
      for (const [aName, bName, mode] of AMBIENT_CORRIDORS) {
        const a = this._cityLookup.get(aName);
        const b = this._cityLookup.get(bName);
        if (!a || !b) continue;
        this._drawCurvedLeg(
          ctx,
          a.lat,
          a.lon,
          b.lat,
          b.lon,
          mode === "flight" ? p.flight : p.rail,
          1.2,
          mode === "flight",
          0.14
        );
      }
      ctx.restore();
    }

    // 7. Reference cities (subtle dots/labels)
    for (const city of REFERENCE_CITIES) {
      if (this.cam.zoom < 1.6 && city.tier > 2) continue;
      if (this.origin && Math.hypot(this.origin.latitude - city.lat, this.origin.longitude - city.lon) < 0.25) continue;
      if (this.dest && Math.hypot(this.dest.latitude - city.lat, this.dest.longitude - city.lon) < 0.25) continue;
      const [x, y] = this.project(city.lat, city.lon);
      if (x < -20 || x > this.width + 20 || y < -20 || y > this.height + 20) continue;
      ctx.beginPath();
      ctx.arc(x, y, city.tier === 1 ? 2.8 : 2, 0, Math.PI * 2);
      ctx.fillStyle = p.muted;
      ctx.globalAlpha = city.tier === 1 ? 0.55 : 0.35;
      ctx.fill();
      ctx.globalAlpha = 1;
      if (city.tier === 1 || this.cam.zoom >= 1.9) {
        const alignRight =
          city.name === "Bengaluru" ||
          city.name === "Kochi" ||
          city.name === "Thiruvananthapuram" ||
          city.name === "Pune" ||
          city.name === "Goa" ||
          city.name === "Mangaluru";
        const lx = alignRight ? x - 6 : x + 6;
        const ly = y + 3;
        ctx.save();
        ctx.font = '600 10.5px "Inter", system-ui, sans-serif';
        ctx.textAlign = alignRight ? "right" : "left";
        ctx.lineJoin = "round";
        ctx.lineWidth = 3;
        ctx.strokeStyle = p.land;
        ctx.globalAlpha = 0.85;
        ctx.strokeText(city.name, lx, ly);
        ctx.fillStyle = p.label;
        ctx.globalAlpha = 0.72;
        ctx.fillText(city.name, lx, ly);
        ctx.restore();
      }
    }

    // 8. Radius rings around origin & destination
    const drawRadiusRing = (loc, radiusKm, color) => {
      if (!loc || !radiusKm) return;
      const [x, y] = this.project(loc.latitude, loc.longitude);
      const rPx = this.kmToPixels(radiusKm, loc.latitude);
      ctx.save();
      ctx.beginPath();
      ctx.arc(x, y, rPx, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.08;
      ctx.fill();
      ctx.globalAlpha = 0.45;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.restore();
    };
    drawRadiusRing(this.origin, this.originRadiusKm, p.origin);
    drawRadiusRing(this.dest, this.destRadiusKm, p.dest);

    // 9. Excluded hubs first (dimmed background context)
    const drawHubDots = (hubs, included, side) => {
      for (const h of hubs) {
        const [x, y] = this.project(h.latitude, h.longitude);
        if (x < -10 || x > this.width + 10 || y < -10 || y > this.height + 10) continue;
        const color = h.mode === "flight" ? p.flight : p.rail;
        const r = included ? (h.tier === "major" || h.mode === "flight" ? 4.3 : 3.2) : 2.3;
        ctx.beginPath();
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fillStyle = included ? color : p.muted;
        ctx.globalAlpha = included ? 0.92 : 0.25;
        ctx.fill();
        if (included) {
          ctx.lineWidth = 1.2;
          ctx.strokeStyle = p.bgElevated;
          ctx.stroke();
        }
        ctx.globalAlpha = 1;

        const dist = side === "origin" ? h.distance_from_origin_km : h.distance_from_destination_km;
        this.hitTargets.push({
          key: `${side}:${h.code}`,
          x,
          y,
          title: `${h.code} · ${h.name}`,
          sub: `${h.mode === "flight" ? "Airport" : `Rail (${h.tier})`} · ${dist != null ? `${dist.toFixed(1)} km from ${side}` : h.city}`,
        });
      }
    };
    drawHubDots(this.excludedOriginHubs, false, "origin");
    drawHubDots(this.excludedDestHubs, false, "dest");
    drawHubDots(this.includedOriginHubs, true, "origin");
    drawHubDots(this.includedDestHubs, true, "dest");

    // 10. Non-selected alternative route arcs (subtle preview)
    const active = this.routes[this.selectedRouteIndex];
    if (this.routes.length > 0) {
      ctx.save();
      ctx.globalAlpha = 0.2;
      this.routes.slice(0, 8).forEach((route, idx) => {
        if (idx === this.selectedRouteIndex) return;
        const color = route.transit_leg.mode === "flight" ? p.flight : p.rail;
        if (route.transfer_hub) {
          this._drawCurvedLeg(ctx, route.origin_hub.latitude, route.origin_hub.longitude, route.transfer_hub.latitude, route.transfer_hub.longitude, color, 1.3, false, 0.14);
          this._drawCurvedLeg(ctx, route.transfer_hub.latitude, route.transfer_hub.longitude, route.dest_hub.latitude, route.dest_hub.longitude, color, 1.3, false, 0.14);
        } else {
          this._drawCurvedLeg(ctx, route.origin_hub.latitude, route.origin_hub.longitude, route.dest_hub.latitude, route.dest_hub.longitude, color, 1.4, route.transit_leg.mode === "flight", 0.15);
        }
      });
      ctx.restore();
    } else if (this.origin && this.dest) {
      // Pre-search corridor arc preview
      this._drawCurvedLeg(
        ctx,
        this.origin.latitude,
        this.origin.longitude,
        this.dest.latitude,
        this.dest.longitude,
        p.rail,
        2,
        true,
        0.16
      );
    }

    // 11. Active selected route with 1st-mile + main leg(s) + last-mile
    if (active && this.origin && this.dest) {
      // First mile
      this._drawCurvedLeg(
        ctx,
        this.origin.latitude,
        this.origin.longitude,
        active.origin_hub.latitude,
        active.origin_hub.longitude,
        p.bus,
        2.3,
        true,
        0.08
      );
      // Last mile
      this._drawCurvedLeg(
        ctx,
        active.dest_hub.latitude,
        active.dest_hub.longitude,
        this.dest.latitude,
        this.dest.longitude,
        p.bus,
        2.3,
        true,
        0.08
      );
      const mainColor = active.transit_leg.mode === "flight" ? p.flight : p.rail;
      if (active.transfer_hub) {
        this._drawCurvedLeg(
          ctx,
          active.origin_hub.latitude,
          active.origin_hub.longitude,
          active.transfer_hub.latitude,
          active.transfer_hub.longitude,
          mainColor,
          3.4,
          false,
          0.16,
          true
        );
        this._drawCurvedLeg(
          ctx,
          active.transfer_hub.latitude,
          active.transfer_hub.longitude,
          active.dest_hub.latitude,
          active.dest_hub.longitude,
          mainColor,
          3.4,
          false,
          0.16,
          true
        );
        const [tx, ty] = this.project(active.transfer_hub.latitude, active.transfer_hub.longitude);
        ctx.beginPath();
        ctx.arc(tx, ty, 10, 0, Math.PI * 2);
        ctx.fillStyle = p.transfer;
        ctx.globalAlpha = 0.2;
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.beginPath();
        ctx.arc(tx, ty, 5.5, 0, Math.PI * 2);
        ctx.fillStyle = p.transfer;
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
        this._drawPillLabel(ctx, tx, ty, `VIA ${active.transfer_hub.code}`, p.transfer);
        this.hitTargets.push({
          key: `tx:${active.transfer_hub.code}`,
          x: tx,
          y: ty,
          title: `Transfer · ${active.transfer_hub.code}`,
          sub: `${active.transfer_hub.name} (${active.transfer_buffer_minutes}m layover)`,
        });
      } else {
        this._drawCurvedLeg(
          ctx,
          active.origin_hub.latitude,
          active.origin_hub.longitude,
          active.dest_hub.latitude,
          active.dest_hub.longitude,
          mainColor,
          3.6,
          active.transit_leg.mode === "flight",
          0.18,
          true
        );
      }
    }

    // 12. Origin & Destination pulsing beacons
    const drawBeacon = (loc, color, label, role) => {
      if (!loc) return;
      const [x, y] = this.project(loc.latitude, loc.longitude);
      const pulse = this.reducedMotion ? 0 : Math.sin(this.phase * Math.PI * 2) * 3;
      ctx.save();
      ctx.beginPath();
      ctx.arc(x, y, 11 + pulse, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.18;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(x, y, 6.2, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.restore();
      this._drawPillLabel(ctx, x, y, label, color);
      this.hitTargets.push({
        key: `city:${role}`,
        x,
        y,
        title: loc.name,
        sub: `${role === "origin" ? "Origin" : "Destination"}${loc.state ? ` · ${loc.state}` : ""}`,
      });
    };

    drawBeacon(this.origin, p.origin, this.origin?.name || "Origin", "origin");
    drawBeacon(this.dest, p.dest, this.dest?.name || "Dest", "dest");

    ctx.restore();
  }
}
