// Full-bleed Bengaluru Metro map layered on real Web Mercator map tiles
// (pure JS — zero external libraries; falls back cleanly to dotted grid offline).
// Features:
// - Pixel-aligned CARTO Dark Matter (night/dawn/sunset) & Voyager (day) tiles
// - Progressive neon leg drawing + glowing moving head + smooth camera follow
// - Collision-free zoom-aware labels with leader lines
// - Search, click-to-plan, wheel zoom, drag pan, GPS "Near me"

let _mapState = null;

async function initMetroMap(stage, callbacks) {
  const { onJourney, onProgress, onNearby } = callbacks || {};
  const API_BASE = location.hostname.endsWith(".pages.dev") ? "https://friday-1-wss1.onrender.com" : "";
  const ns = "http://www.w3.org/2000/svg";
  const TILE_SIZE = 256;
  const MIN_ZOOM = 10;
  const MAX_ZOOM = 16;

  const svgEl = (tag, attrs = {}) => {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };

  let data;
  try {
    const response = await fetch(API_BASE + "/console-api/map?v=2");
    if (!response.ok) throw new Error("Map API returned " + response.status);
    data = await response.json();
  } catch {
    const response = await fetch("/metro-network.json");
    if (!response.ok) throw new Error("Map snapshot returned " + response.status);
    data = await response.json();
  }

  const { stations, edges } = data;
  if (!Array.isArray(stations) || !stations.length || !Array.isArray(edges)) {
    throw new Error("Map data is empty or invalid");
  }

  const colors = {
    purple: "#a855f7",
    green: "#22c55e",
    yellow: "#facc15",
    pink: "#f43f8f",
    blue: "#38bdf8",
  };
  const normLine = line => String(line || "").toLowerCase().split(" ")[0];
  const lineColor = line => colors[normLine(line)] || "#94a3b8";
  const shortLabel = name =>
    String(name || "").replace(/\s*\([^)]*\)\s*/g, " ").replace(/\s+/g, " ").trim();

  // Web Mercator projection helpers (lat/lon <-> world pixel at zoom z).
  const project = (lat, lon, z) => {
    const scale = TILE_SIZE * Math.pow(2, z);
    const x = ((lon + 180) / 360) * scale;
    const sinLat = Math.sin((lat * Math.PI) / 180);
    const y = (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * scale;
    return { x, y };
  };

  const stationById = new Map(stations.map(s => [s.id, s]));
  const sortedStations = [...stations].sort((a, b) => a.name.localeCompare(b.name));

  // Populate external left-panel dropdowns & datalist.
  const fromSel = document.getElementById("from-select");
  const toSel = document.getElementById("to-select");
  const planBtn = document.getElementById("plan-btn");
  const searchInput = document.getElementById("map-search");
  const datalist = document.getElementById("friday-station-list");

  if (datalist) {
    datalist.replaceChildren();
    sortedStations.forEach(s => datalist.append(new Option(s.name, s.name)));
  }
  for (const sel of [fromSel, toSel].filter(Boolean)) {
    sel.replaceChildren(new Option("Select station", ""));
    sortedStations.forEach(s => sel.append(new Option(shortLabel(s.name), s.id)));
  }

  // Per-line undirected adjacency + real GTFS curved path lookup for every edge.
  const adjByLine = new Map();
  const edgePathMap = new Map();
  const eKey = (lKey, a, b) => `${lKey}|${a}|${b}`;
  const addAdj = (lKey, a, b) => {
    if (!adjByLine.has(lKey)) adjByLine.set(lKey, new Map());
    const g = adjByLine.get(lKey);
    if (!g.has(a)) g.set(a, []);
    if (!g.has(b)) g.set(b, []);
    if (!g.get(a).includes(b)) g.get(a).push(b);
    if (!g.get(b).includes(a)) g.get(b).push(a);
  };
  for (const edge of edges) {
    const lKey = normLine(edge.line);
    addAdj(lKey, edge.from, edge.to);
    const pts = Array.isArray(edge.path) && edge.path.length >= 2
      ? edge.path
      : [
          [stationById.get(edge.from)?.lat, stationById.get(edge.from)?.lon],
          [stationById.get(edge.to)?.lat, stationById.get(edge.to)?.lon],
        ].filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
    if (pts.length >= 2) {
      edgePathMap.set(eKey(lKey, edge.from, edge.to), pts);
      edgePathMap.set(eKey(lKey, edge.to, edge.from), [...pts].reverse());
    }
  }

  const buildLegCoords = (lKey, pathIds) => {
    const coords = [];
    for (let i = 0; i < pathIds.length - 1; i++) {
      const a = pathIds[i], b = pathIds[i + 1];
      const seg = edgePathMap.get(eKey(lKey, a, b));
      const pts = seg || [
        [stationById.get(a)?.lat, stationById.get(a)?.lon],
        [stationById.get(b)?.lat, stationById.get(b)?.lon],
      ].filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
      for (let j = i === 0 ? 0 : 1; j < pts.length; j++) coords.push(pts[j]);
    }
    return coords;
  };

  const bfsLegPath = (lKey, start, goal) => {
    const g = adjByLine.get(lKey);
    if (!g || !g.has(start) || !g.has(goal)) return [start, goal];
    const queue = [start];
    const prev = new Map([[start, null]]);
    while (queue.length) {
      const cur = queue.shift();
      if (cur === goal) break;
      for (const nxt of g.get(cur) || []) {
        if (!prev.has(nxt)) { prev.set(nxt, cur); queue.push(nxt); }
      }
    }
    if (!prev.has(goal)) return [start, goal];
    const path = [];
    let cur = goal;
    while (cur !== null) { path.push(cur); cur = prev.get(cur); }
    return path.reverse();
  };

  // Layers: real slippy-map tiles underneath + crisp SVG metro overlay on top.
  const tileLayer = document.createElement("div");
  tileLayer.className = "tile-layer";
  const tileCache = new Map(); // key -> <img>

  const svg = svgEl("svg", {
    class: "metro-map",
    role: "img",
    "aria-label": "Bengaluru Metro live map",
  });
  const defs = svgEl("defs");
  const glow = svgEl("filter", { id: "neon-glow", x: "-35%", y: "-35%", width: "170%", height: "170%" });
  glow.append(svgEl("feGaussianBlur", { stdDeviation: "4", result: "blur" }));
  const merge = svgEl("feMerge");
  merge.append(svgEl("feMergeNode", { in: "blur" }), svgEl("feMergeNode", { in: "SourceGraphic" }));
  glow.append(merge);
  defs.append(glow);
  svg.append(defs);

  const baseLayer = svgEl("g");
  const routeLayer = svgEl("g");
  const stationLayer = svgEl("g");
  const trainLayer = svgEl("g");
  const labelLayer = svgEl("g");
  svg.append(baseLayer, routeLayer, stationLayer, trainLayer, labelLayer);
  stage.replaceChildren(tileLayer, svg);

  // Camera state (center lat/lon + floating zoom).
  let cam = { lat: 12.9716, lon: 77.5946, zoom: 12 };
  let activeJourney = null;
  let activeStationIds = new Set();
  let interchangeIds = new Set();
  let originId = null;
  let destId = null;
  let searchStopId = null;
  let userLocation = null; // { lat, lon }
  let trainRaf = 0;
  let followEnabled = true;
  let animPaused = false;
  let pauseSnapshot = null; // { legIdx, phase, elapsed, eased }
  let stepFn = null;
  let renderTrainAt = null;
  const pauseBtn = document.getElementById("pause-anim-btn");
  const syncPauseBtn = () => {
    if (pauseBtn) pauseBtn.textContent = animPaused ? "▶ Play" : "⏸ Pause";
  };

  // OpenStreetMap slippy-map tiles (styled via CSS filter for Night/Dawn/Sunset).
  let currentTileStyle = "";
  const getTileStyle = () => "osm";

  const tileUrl = (_style, z, x, y) =>
    `https://tile.openstreetmap.org/${z}/${x}/${y}.png`;

  const renderTiles = (vw, vh) => {
    const style = getTileStyle();
    if (style !== currentTileStyle) {
      currentTileStyle = style;
      tileLayer.replaceChildren();
      tileCache.clear();
    }
    const zInt = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(cam.zoom)));
    const tileScale = Math.pow(2, cam.zoom - zInt);
    const drawSize = TILE_SIZE * tileScale;
    const center = project(cam.lat, cam.lon, zInt);
    const maxTile = Math.pow(2, zInt);

    const minPxX = center.x - vw / (2 * tileScale);
    const maxPxX = center.x + vw / (2 * tileScale);
    const minPxY = center.y - vh / (2 * tileScale);
    const maxPxY = center.y + vh / (2 * tileScale);

    const startX = Math.floor(minPxX / TILE_SIZE);
    const endX = Math.floor(maxPxX / TILE_SIZE);
    const startY = Math.max(0, Math.floor(minPxY / TILE_SIZE));
    const endY = Math.min(maxTile - 1, Math.floor(maxPxY / TILE_SIZE));

    const visibleKeys = new Set();
    for (let tx = startX; tx <= endX; tx++) {
      for (let ty = startY; ty <= endY; ty++) {
        const wx = ((tx % maxTile) + maxTile) % maxTile;
        const key = `${style}/${zInt}/${wx}/${ty}/${tx}`;
        visibleKeys.add(key);
        let img = tileCache.get(key);
        if (!img) {
          img = document.createElement("img");
          img.className = "map-tile";
          img.alt = "";
          img.decoding = "async";
          img.referrerPolicy = "origin";
          img.src = tileUrl(style, zInt, wx, ty);
          img.onerror = () => { img.style.visibility = "hidden"; };
          tileLayer.append(img);
          tileCache.set(key, img);
        }
        const left = vw / 2 + (tx * TILE_SIZE - center.x) * tileScale;
        const top = vh / 2 + (ty * TILE_SIZE - center.y) * tileScale;
        img.style.width = `${drawSize + 0.6}px`;
        img.style.height = `${drawSize + 0.6}px`;
        img.style.transform = `translate3d(${left.toFixed(1)}px, ${top.toFixed(1)}px, 0)`;
      }
    }
    for (const [key, img] of tileCache.entries()) {
      if (!visibleKeys.has(key)) {
        img.remove();
        tileCache.delete(key);
      }
    }
  };

  // Screen projection for any lat/lon at current camera.
  const toScreen = (lat, lon, vw, vh) => {
    const c = project(cam.lat, cam.lon, cam.zoom);
    const p = project(lat, lon, cam.zoom);
    return { x: vw / 2 + (p.x - c.x), y: vh / 2 + (p.y - c.y) };
  };

  // Base network curved track paths.
  const baseEdges = edges
    .map(edge => {
      const a = stationById.get(edge.from);
      const b = stationById.get(edge.to);
      if (!a || !b) return null;
      const coords = Array.isArray(edge.path) && edge.path.length >= 2
        ? edge.path
        : [[a.lat, a.lon], [b.lat, b.lon]];
      const pathEl = svgEl("path", {
        fill: "none",
        stroke: lineColor(edge.line),
        "stroke-width": 3.4,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        class: "map-edge",
      });
      baseLayer.append(pathEl);
      return { edge, coords, el: pathEl };
    })
    .filter(Boolean);

  // Station dot elements.
  const dotMap = new Map();
  const updateSelection = () => {
    if (planBtn && fromSel && toSel) {
      planBtn.disabled = !fromSel.value || !toSel.value || fromSel.value === toSel.value;
    }
    dotMap.forEach((dot, id) => {
      dot.classList.toggle("selected", id === fromSel?.value || id === toSel?.value);
    });
  };
  const choose = id => {
    if (!fromSel || !toSel) return;
    if (!fromSel.value || toSel.value) { fromSel.value = id; toSel.value = ""; }
    else { toSel.value = id; }
    updateSelection();
  };

  for (const st of stations) {
    const dot = svgEl("circle", {
      r: 4, tabindex: 0, role: "button", "aria-label": st.name, class: "map-station",
    });
    const title = svgEl("title");
    title.textContent = st.name;
    dot.append(title);
    dot.addEventListener("click", () => choose(st.id));
    dot.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(st.id); }
    });
    stationLayer.append(dot);
    dotMap.set(st.id, dot);
  }

  fromSel?.addEventListener("change", updateSelection);
  toSel?.addEventListener("change", updateSelection);
  planBtn?.addEventListener("click", () => {
    if (stationById.has(fromSel.value) && stationById.has(toSel.value) && fromSel.value !== toSel.value) {
      onJourney?.(stationById.get(fromSel.value).name, stationById.get(toSel.value).name);
    }
  });

  // Collision-free screen-space labels (always crisp 14px regardless of zoom!).
  const boxesOverlap = (a, b) => !(a.x2 < b.x1 || a.x1 > b.x2 || a.y2 < b.y1 || a.y1 > b.y2);

  // Precomputed label offsets (locked per journey so labels NEVER flip or stutter while moving!).
  let cachedLabels = []; // { id, text, cls, fontSize, dx, dy, anchor, isMinor }

  const computeLabelLayout = () => {
    cachedLabels = [];
    if (!activeJourney?.legs?.length) return;
    // Compute in a stable reference screen space around the route overview.
    const rect = stage.getBoundingClientRect();
    const vw = rect.width || window.innerWidth;
    const vh = rect.height || window.innerHeight;
    const items = [];
    const seen = new Set();
    if (originId && stationById.has(originId)) {
      const s = stationById.get(originId);
      items.push({ id: originId, p: toScreen(s.lat, s.lon, vw, vh), text: shortLabel(s.name), cls: "is-endpoint", fontSize: 13.5 });
      seen.add(originId);
    }
    for (const cid of interchangeIds) {
      if (stationById.has(cid) && !seen.has(cid)) {
        const s = stationById.get(cid);
        items.push({ id: cid, p: toScreen(s.lat, s.lon, vw, vh), text: "◇ " + shortLabel(s.name), cls: "is-interchange", fontSize: 13.5 });
        seen.add(cid);
      }
    }
    if (destId && stationById.has(destId) && !seen.has(destId)) {
      const s = stationById.get(destId);
      items.push({ id: destId, p: toScreen(s.lat, s.lon, vw, vh), text: shortLabel(s.name), cls: "is-endpoint", fontSize: 13.5 });
      seen.add(destId);
    }
    for (const sid of activeStationIds) {
      if (seen.has(sid) || !stationById.has(sid)) continue;
      const s = stationById.get(sid);
      items.push({ id: sid, p: toScreen(s.lat, s.lon, vw, vh), text: shortLabel(s.name), cls: "is-stop", fontSize: 11 });
      seen.add(sid);
    }
    if (!items.length) return;

    const cx = items.reduce((sum, i) => sum + i.p.x, 0) / items.length;
    const cy = items.reduce((sum, i) => sum + i.p.y, 0) / items.length;
    const obstacles = [...activeStationIds]
      .map(id => stationById.get(id))
      .filter(Boolean)
      .map(s => {
        const sp = toScreen(s.lat, s.lon, vw, vh);
        return { x1: sp.x - 9, y1: sp.y - 9, x2: sp.x + 9, y2: sp.y + 9 };
      });
    const placed = [];

    for (const item of items) {
      const { p, fontSize } = item;
      const isMinor = item.cls === "is-stop";
      const charW = fontSize * 0.55;
      const padX = isMinor ? 4 : 6;
      const padY = isMinor ? 2.5 : 4;
      const lineH = fontSize + 4;
      const w = item.text.length * charW + padX * 2;
      const pr = p.x >= cx;
      const pd = p.y >= cy;
      const d = isMinor ? 14 : 20;
      const cands = [
        { dx: pr ? d : -d, dy: 0, anchor: pr ? "start" : "end" },
        { dx: pr ? -d : d, dy: 0, anchor: pr ? "end" : "start" },
        { dx: 0, dy: pd ? 24 : -19, anchor: "middle" },
        { dx: 0, dy: pd ? -19 : 24, anchor: "middle" },
        { dx: d, dy: -16, anchor: "start" },
        { dx: -d, dy: -16, anchor: "end" },
        { dx: d, dy: 20, anchor: "start" },
        { dx: -d, dy: 20, anchor: "end" },
      ];
      const makeBox = (tx, ty, anchor) => {
        const x1 = anchor === "start" ? tx - padX : anchor === "end" ? tx - w + padX : tx - w / 2;
        return { x1, y1: ty - lineH + padY, x2: x1 + w, y2: ty + padY };
      };
      let chosen = null;
      for (const mult of [1, 1.5, 2.2, 3.0]) {
        for (const c of cands) {
          const dx = c.dx * mult;
          const dy = c.dy * mult + 4;
          const box = makeBox(p.x + dx, p.y + dy, c.anchor);
          if (placed.every(b => !boxesOverlap(box, b)) && obstacles.every(b => !boxesOverlap(box, b))) {
            chosen = { dx, dy, anchor: c.anchor, box };
            break;
          }
        }
        if (chosen) break;
      }
      if (!chosen) {
        if (isMinor) continue;
        const c = cands[0];
        chosen = { dx: c.dx * 1.4, dy: c.dy * 1.4 + 4, anchor: c.anchor, box: makeBox(p.x + c.dx * 1.4, p.y + c.dy * 1.4 + 4, c.anchor) };
      }
      placed.push(chosen.box);
      cachedLabels.push({
        id: item.id,
        text: item.text,
        cls: item.cls,
        fontSize: item.fontSize,
        dx: chosen.dx,
        dy: chosen.dy,
        anchor: chosen.anchor,
        isMinor,
      });
    }
  };

  // Build label DOM nodes once per journey, then smoothly translate every frame!
  let labelDomNodes = []; // { info, textEl, lineEl }
  let userMarkerGroup = null;
  let searchMarkerEl = null;

  const rebuildLabelDom = () => {
    labelLayer.replaceChildren();
    labelDomNodes = [];
    for (const info of cachedLabels) {
      let lineEl = null;
      if (!info.isMinor) {
        lineEl = svgEl("line", {
          "stroke-width": 1.2,
          class: info.cls === "is-interchange" ? "map-label-leader is-interchange" : "map-label-leader",
        });
        labelLayer.append(lineEl);
      }
      const textEl = svgEl("text", {
        "text-anchor": info.anchor,
        "font-size": info.fontSize,
        "stroke-width": info.isMinor ? 3 : 4,
        class: `map-label ${info.cls}`.trim(),
      });
      textEl.textContent = info.text;
      labelLayer.append(textEl);
      labelDomNodes.push({ info, textEl, lineEl });
    }
    userMarkerGroup = svgEl("g");
    userMarkerGroup.append(
      svgEl("circle", { r: 14, class: "map-interchange-pulse is-search" }),
      svgEl("circle", { r: 6, fill: "#38bdf8", stroke: "#fff", "stroke-width": 2.2 })
    );
    labelLayer.append(userMarkerGroup);
    searchMarkerEl = svgEl("circle", { r: 16, class: "map-interchange-pulse is-search" });
    labelLayer.append(searchMarkerEl);
  };

  const renderLabels = (vw, vh) => {
    for (const { info, textEl, lineEl } of labelDomNodes) {
      const s = stationById.get(info.id);
      if (!s) continue;
      const p = toScreen(s.lat, s.lon, vw, vh);
      const tx = p.x + info.dx;
      const ty = p.y + info.dy;
      textEl.setAttribute("x", tx.toFixed(1));
      textEl.setAttribute("y", ty.toFixed(1));
      if (lineEl) {
        const lx = info.anchor === "start" ? tx - 4 : info.anchor === "end" ? tx + 4 : tx;
        lineEl.setAttribute("x1", p.x.toFixed(1));
        lineEl.setAttribute("y1", p.y.toFixed(1));
        lineEl.setAttribute("x2", lx.toFixed(1));
        lineEl.setAttribute("y2", (ty - 4).toFixed(1));
      }
    }
    if (userMarkerGroup) {
      if (userLocation) {
        const up = toScreen(userLocation.lat, userLocation.lon, vw, vh);
        userMarkerGroup.setAttribute("opacity", "1");
        userMarkerGroup.setAttribute("transform", `translate(${up.x.toFixed(1)} ${up.y.toFixed(1)})`);
      } else {
        userMarkerGroup.setAttribute("opacity", "0");
      }
    }
    if (searchMarkerEl) {
      if (searchStopId && stationById.has(searchStopId)) {
        const s = stationById.get(searchStopId);
        const sp = toScreen(s.lat, s.lon, vw, vh);
        searchMarkerEl.setAttribute("opacity", "1");
        searchMarkerEl.setAttribute("cx", sp.x.toFixed(1));
        searchMarkerEl.setAttribute("cy", sp.y.toFixed(1));
      } else {
        searchMarkerEl.setAttribute("opacity", "0");
      }
    }
  };

  // Active route geometry state (updated on every render/pan/zoom).
  let routeSegments = []; // { leg, pathIds, color, underEl, glowEl }
  let trainHead = null;
  let trainPulse = null;
  let pulseEls = []; // { stopId, el }
  let lastLabelRenderMs = 0;

  const updateOverlay = (skipLabels = false) => {
    const rect = stage.getBoundingClientRect();
    const vw = rect.width || window.innerWidth;
    const vh = rect.height || window.innerHeight;
    svg.setAttribute("viewBox", `0 0 ${vw} ${vh}`);
    renderTiles(vw, vh);

    for (const item of baseEdges) {
      const pts = item.coords.map(([lat, lon]) => {
        const sp = toScreen(lat, lon, vw, vh);
        return `${sp.x.toFixed(1)},${sp.y.toFixed(1)}`;
      });
      if (pts.length >= 2) item.el.setAttribute("d", "M " + pts.join(" L "));
    }
    for (const st of stations) {
      const sp = toScreen(st.lat, st.lon, vw, vh);
      const dot = dotMap.get(st.id);
      if (dot) {
        dot.setAttribute("cx", sp.x.toFixed(1));
        dot.setAttribute("cy", sp.y.toFixed(1));
      }
    }
    for (const pe of pulseEls) {
      const s = stationById.get(pe.stopId);
      if (!s) continue;
      const sp = toScreen(s.lat, s.lon, vw, vh);
      pe.el.setAttribute("cx", sp.x.toFixed(1));
      pe.el.setAttribute("cy", sp.y.toFixed(1));
    }
    for (const seg of routeSegments) {
      const pts = seg.coords.map(([lat, lon]) => {
        const sp = toScreen(lat, lon, vw, vh);
        return `${sp.x.toFixed(1)},${sp.y.toFixed(1)}`;
      });
      if (pts.length >= 2) {
        const d = "M " + pts.join(" L ");
        seg.underEl.setAttribute("d", d);
        seg.glowEl.setAttribute("d", d);
      }
    }
    if (animPaused && renderTrainAt && pauseSnapshot) {
      renderTrainAt(pauseSnapshot.legIdx, pauseSnapshot.eased);
    }
    renderLabels(vw, vh);
  };

  // Fit camera smoothly to a set of stop IDs (biased right of the left card).
  const fitStops = ids => {
    const sts = [...ids].map(id => stationById.get(id)).filter(Boolean);
    if (!sts.length) {
      cam = { lat: 12.9716, lon: 77.5946, zoom: 11.7 };
      updateOverlay();
      return;
    }
    const rect = stage.getBoundingClientRect();
    const vw = rect.width || window.innerWidth;
    const vh = rect.height || window.innerHeight;
    const usableW = Math.max(320, vw - 450);
    const usableH = Math.max(260, vh - 220);

    const minLat = Math.min(...sts.map(s => s.lat));
    const maxLat = Math.max(...sts.map(s => s.lat));
    const minLon = Math.min(...sts.map(s => s.lon));
    const maxLon = Math.max(...sts.map(s => s.lon));

    let bestZoom = 14.5;
    for (let z = 14.5; z >= MIN_ZOOM; z -= 0.1) {
      const p1 = project(maxLat, minLon, z);
      const p2 = project(minLat, maxLon, z);
      if (Math.abs(p2.x - p1.x) <= usableW && Math.abs(p2.y - p1.y) <= usableH) {
        bestZoom = z;
        break;
      }
    }
    const cLat = (minLat + maxLat) / 2;
    const cLon = (minLon + maxLon) / 2;
    // Offset cleanly right so the left floating card never clips Majestic or edges.
    const centerPx = project(cLat, cLon, bestZoom);
    const offsetPxX = vw > 820 ? -175 : 0;
    const worldScale = TILE_SIZE * Math.pow(2, bestZoom);
    const shiftedLon = ((centerPx.x + offsetPxX) / worldScale) * 360 - 180;
    cam = { lat: cLat, lon: shiftedLon, zoom: Math.min(14.2, bestZoom) };
    updateOverlay();
  };

  // Zoom controls.
  const zoomBy = delta => {
    followEnabled = false;
    cam.zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, cam.zoom + delta));
    updateOverlay();
  };
  document.getElementById("zoom-in")?.addEventListener("click", () => zoomBy(0.6));
  document.getElementById("zoom-out")?.addEventListener("click", () => zoomBy(-0.6));
  document.getElementById("zoom-fit")?.addEventListener("click", () => {
    followEnabled = false;
    fitStops(activeStationIds.size ? activeStationIds : []);
  });

  svg.addEventListener("wheel", e => {
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 0.38 : -0.38);
  }, { passive: false });

  // Drag pan.
  let pan = null;
  svg.addEventListener("pointerdown", e => {
    if (e.target.classList?.contains("map-station")) return;
    followEnabled = false;
    pan = { x: e.clientX, y: e.clientY, c: project(cam.lat, cam.lon, cam.zoom) };
    svg.setPointerCapture(e.pointerId);
    svg.classList.add("is-panning");
  });
  svg.addEventListener("pointermove", e => {
    if (!pan) return;
    const worldScale = TILE_SIZE * Math.pow(2, cam.zoom);
    const nx = pan.c.x - (e.clientX - pan.x);
    const ny = pan.c.y - (e.clientY - pan.y);
    cam.lon = (nx / worldScale) * 360 - 180;
    const n = Math.PI - (2 * Math.PI * ny) / worldScale;
    cam.lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
    updateOverlay();
  });
  const endPan = () => { pan = null; svg.classList.remove("is-panning"); };
  svg.addEventListener("pointerup", endPan);
  svg.addEventListener("pointercancel", endPan);

  // Re-render tiles whenever the user switches Day <-> Night sky theme!
  const skyObserver = new MutationObserver(() => updateOverlay());
  skyObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-sky"] });
  window.addEventListener("resize", () => updateOverlay());

  // Search jump.
  const handleSearch = () => {
    const q = (searchInput?.value || "").trim().toLowerCase();
    if (!q) return;
    const match = sortedStations.find(s => s.name.toLowerCase() === q) ||
      sortedStations.find(s => s.name.toLowerCase().includes(q));
    if (!match) return;
    followEnabled = false;
    searchStopId = match.id;
    cam = { lat: match.lat, lon: match.lon, zoom: 14 };
    updateOverlay();
  };
  searchInput?.addEventListener("change", handleSearch);
  searchInput?.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); handleSearch(); } });

  // GPS "Near me".
  const nearBtn = document.getElementById("near-me");
  nearBtn?.addEventListener("click", () => {
    if (!navigator.geolocation) {
      onNearby?.({ error: "Location is not supported in this browser." });
      return;
    }
    nearBtn.disabled = true;
    navigator.geolocation.getCurrentPosition(
      async pos => {
        try {
          const { latitude, longitude } = pos.coords;
          const res = await fetch(
            `${API_BASE}/console-api/nearby?lat=${encodeURIComponent(latitude)}&lon=${encodeURIComponent(longitude)}&limit=3`
          );
          const payload = await res.json();
          if (!res.ok) throw new Error(payload.detail || "Nearby lookup failed.");
          const list = payload.stations || [];
          if (!list.length) throw new Error("No nearby stations found.");
          if (fromSel) fromSel.value = list[0].stop_id;
          updateSelection();
          userLocation = { lat: latitude, lon: longitude };
          followEnabled = false;
          fitStops(list.map(st => st.stop_id));
          onNearby?.({ stations: list, select: id => { if (fromSel) { fromSel.value = id; updateSelection(); } } });
        } catch (err) {
          onNearby?.({ error: err.message || "Could not find nearby stations." });
        } finally {
          nearBtn.disabled = false;
        }
      },
      () => {
        onNearby?.({ error: "Location permission denied or unavailable." });
        nearBtn.disabled = false;
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
    );
  });

  // Draw & animate a selected journey WITH smooth camera following along the route!
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  const interpLatLon = (coords, t) => {
    if (!coords || coords.length === 0) return { lat: 12.9716, lon: 77.5946 };
    if (coords.length === 1 || t <= 0) return { lat: coords[0][0], lon: coords[0][1] };
    if (t >= 1) return { lat: coords[coords.length - 1][0], lon: coords[coords.length - 1][1] };
    // True arc-length interpolation so camera speed stays uniform on curved corners.
    const cum = [0];
    let total = 0;
    for (let i = 0; i < coords.length - 1; i++) {
      total += Math.hypot(coords[i + 1][0] - coords[i][0], coords[i + 1][1] - coords[i][1]);
      cum.push(total);
    }
    if (total <= 0) return { lat: coords[0][0], lon: coords[0][1] };
    const target = t * total;
    let i = 0;
    while (i < cum.length - 2 && cum[i + 1] < target) i++;
    const segLen = cum[i + 1] - cum[i] || 1;
    const local = (target - cum[i]) / segLen;
    return {
      lat: coords[i][0] + (coords[i + 1][0] - coords[i][0]) * local,
      lon: coords[i][1] + (coords[i + 1][1] - coords[i][1]) * local,
    };
  };

  const setJourney = journey => {
    activeJourney = journey;
    if (trainRaf) { cancelAnimationFrame(trainRaf); trainRaf = 0; }
    routeLayer.replaceChildren();
    trainLayer.replaceChildren();
    stationLayer.querySelectorAll(".map-interchange-pulse").forEach(el => el.remove());
    pulseEls = [];
    routeSegments = [];
    activeStationIds = new Set();
    interchangeIds = new Set();
    originId = null;
    destId = null;
    followEnabled = true;
    animPaused = false;
    syncPauseBtn();

    const hasRoute = Boolean(journey?.legs?.length);
    baseEdges.forEach(({ el }) => el.classList.toggle("is-dimmed", hasRoute));
    dotMap.forEach(dot => {
      dot.className.baseVal = "map-station" + (hasRoute ? " is-dimmed" : "");
      dot.setAttribute("r", hasRoute ? 3 : 4);
    });

    if (!hasRoute) {
      fitStops([]);
      onProgress?.({ active: false });
      return;
    }

    interchangeIds = new Set((journey.interchanges || []).map(c => c.stop_id).filter(Boolean));
    originId = journey.legs[0].from_station;
    destId = journey.legs[journey.legs.length - 1].to_station;
    if (fromSel && stationById.has(originId)) fromSel.value = originId;
    if (toSel && stationById.has(destId)) toSel.value = destId;
    updateSelection();

    for (const leg of journey.legs) {
      const lKey = normLine(leg.line);
      const pathIds = bfsLegPath(lKey, leg.from_station, leg.to_station);
      const coords = buildLegCoords(lKey, pathIds);
      pathIds.forEach(id => activeStationIds.add(id));
      const color = lineColor(leg.line);
      const underEl = svgEl("path", {
        fill: "none", stroke: color, "stroke-width": 11,
        "stroke-linecap": "round", "stroke-linejoin": "round", opacity: 0.20,
      });
      const glowEl = svgEl("path", {
        fill: "none", stroke: color, "stroke-width": 5.8,
        "stroke-linecap": "round", "stroke-linejoin": "round",
      });
      routeLayer.append(underEl, glowEl);
      routeSegments.push({ leg, pathIds, coords, color, underEl, glowEl });
    }

    for (const sid of activeStationIds) {
      const dot = dotMap.get(sid);
      if (!dot) continue;
      dot.classList.remove("is-dimmed");
      dot.classList.add("is-route");
      if (interchangeIds.has(sid)) {
        dot.classList.add("is-interchange");
        dot.setAttribute("r", 6.2);
        const pulse = svgEl("circle", { r: 10, class: "map-interchange-pulse" });
        stationLayer.append(pulse);
        pulseEls.push({ stopId: sid, el: pulse });
      } else if (sid === originId || sid === destId) {
        dot.classList.add("is-endpoint");
        dot.setAttribute("r", 6.5);
        if (sid === destId) {
          const pulse = svgEl("circle", { r: 10, class: "map-interchange-pulse" });
          stationLayer.append(pulse);
          pulseEls.push({ stopId: sid, el: pulse });
        }
      } else {
        dot.setAttribute("r", 3.6);
      }
    }

    fitStops(activeStationIds);
    computeLabelLayout();
    rebuildLabelDom();
    const rectNow = stage.getBoundingClientRect();
    renderLabels(rectNow.width || window.innerWidth, rectNow.height || window.innerHeight);
    const overviewCam = { ...cam };

    if (!routeSegments.length || reduced.matches) {
      onProgress?.({
        active: true, pct: 100, legIdx: routeSegments.length - 1,
        label: `${shortLabel(journey.legs[0].from_station_name)} → ${shortLabel(journey.legs.at(-1).to_station_name)}`,
        status: "Route ready",
      });
      return;
    }

    trainPulse = svgEl("circle", { r: 15, class: "map-interchange-pulse is-head" });
    trainHead = svgEl("g", { class: "metro-realistic" });

    // Realistic top-down Namma Metro (single solid frame — zero gap glitch on bends!).
    // Brushed white-silver coaches, ribbed gangway, roof AC pods, wraparound cabs,
    // side window bands, official line-color livery stripe, headlights + taillights.
    trainHead.append(
      // Ground shadow
      svgEl("rect", { x: -27, y: -5.8, width: 54, height: 14.5, rx: 7, class: "mr-shadow" }),
      // Soft projected headlight cone
      svgEl("polygon", { points: "27,-4.6 50,-14 50,14 27,4.6", class: "mr-beam" }),
      // Outer shell (aerodynamic both ends)
      svgEl("path", {
        d: "M -21,-7.6 L 21,-7.6 Q 28.5,-7.2 28.5,0 Q 28.5,7.2 21,7.6 L -21,7.6 Q -28.5,7.2 -28.5,0 Q -28.5,-7.2 -21,-7.6 Z",
        class: "mr-shell",
      }),
      // Dark ribbed accordion gangway between Coach A & Coach B
      svgEl("rect", { x: -3.2, y: -7.4, width: 6.4, height: 14.8, rx: 1, class: "mr-gangway" }),
      svgEl("line", { x1: -1.1, y1: -7.2, x2: -1.1, y2: 7.2, class: "mr-rib" }),
      svgEl("line", { x1: 1.1, y1: -7.2, x2: 1.1, y2: 7.2, class: "mr-rib" }),
      // Line-color livery stripes along both coaches
      svgEl("rect", { x: -22.5, y: -6.8, width: 19, height: 1.5, rx: 0.7, class: "mr-stripe" }),
      svgEl("rect", { x: -22.5, y: 5.3, width: 19, height: 1.5, rx: 0.7, class: "mr-stripe" }),
      svgEl("rect", { x: 3.5, y: -6.8, width: 19, height: 1.5, rx: 0.7, class: "mr-stripe" }),
      svgEl("rect", { x: 3.5, y: 5.3, width: 19, height: 1.5, rx: 0.7, class: "mr-stripe" }),
      // Roof deck
      svgEl("rect", { x: -22, y: -4.6, width: 18, height: 9.2, rx: 2.2, class: "mr-roof" }),
      svgEl("rect", { x: 4, y: -4.6, width: 18, height: 9.2, rx: 2.2, class: "mr-roof" }),
      // HVAC / AC pods on roof
      svgEl("rect", { x: -18.5, y: -2.8, width: 6.5, height: 5.6, rx: 1.2, class: "mr-ac" }),
      svgEl("rect", { x: -10.5, y: -2.4, width: 4.5, height: 4.8, rx: 1, class: "mr-ac" }),
      svgEl("rect", { x: 7.5, y: -2.8, width: 6.5, height: 5.6, rx: 1.2, class: "mr-ac" }),
      svgEl("rect", { x: 15.2, y: -2.4, width: 4.5, height: 4.8, rx: 1, class: "mr-ac" }),
      // Center line-color accent band on roof
      svgEl("rect", { x: -21, y: -0.9, width: 16, height: 1.8, rx: 0.9, class: "mr-stripe" }),
      svgEl("rect", { x: 5, y: -0.9, width: 16, height: 1.8, rx: 0.9, class: "mr-stripe" }),
      // Subtle door seam ticks
      svgEl("line", { x1: -14.5, y1: -7.5, x2: -14.5, y2: -5.4, class: "mr-seam" }),
      svgEl("line", { x1: -14.5, y1: 5.4, x2: -14.5, y2: 7.5, class: "mr-seam" }),
      svgEl("line", { x1: 14.5, y1: -7.5, x2: 14.5, y2: -5.4, class: "mr-seam" }),
      svgEl("line", { x1: 14.5, y1: 5.4, x2: 14.5, y2: 7.5, class: "mr-seam" }),
      // Wraparound front driver windshield
      svgEl("path", { d: "M 21.5,-5.2 Q 26.8,-4.3 26.8,0 Q 26.8,4.3 21.5,5.2 Q 23.2,0 21.5,-5.2 Z", class: "mr-glass" }),
      // Rear cab glass
      svgEl("path", { d: "M -21.5,-5.2 Q -26.8,-4.3 -26.8,0 Q -26.8,4.3 -21.5,5.2 Q -23.2,0 -21.5,-5.2 Z", class: "mr-glass" }),
      // Twin warm front headlights
      svgEl("circle", { cx: 27.2, cy: -3.2, r: 1.4, class: "mr-headlight" }),
      svgEl("circle", { cx: 27.2, cy: 3.2, r: 1.4, class: "mr-headlight" }),
      // Twin crisp red rear taillights
      svgEl("circle", { cx: -27.2, cy: -3.2, r: 1.25, class: "mr-taillight" }),
      svgEl("circle", { cx: -27.2, cy: 3.2, r: 1.25, class: "mr-taillight" })
    );
    trainLayer.append(trainPulse, trainHead);

    const grandStops = routeSegments.reduce((s, r) => s + Math.max(1, r.pathIds.length - 1), 0);
    // Build full ordered station list for the left-panel live tracker.
    const flatStops = [];
    routeSegments.forEach((seg, sIdx) => {
      const ids = seg.pathIds;
      ids.forEach((sid, i) => {
        if (sIdx > 0 && i === 0) return;
        const st = stationById.get(sid);
        const isLastInSeg = i === ids.length - 1;
        const isChange = isLastInSeg && sIdx < routeSegments.length - 1;
        flatStops.push({
          id: sid,
          name: shortLabel(st?.name || sid),
          line: seg.leg.line,
          lKey: seg.lKey,
          color: seg.color,
          isOrigin: sIdx === 0 && i === 0,
          isDest: sIdx === routeSegments.length - 1 && isLastInSeg,
          isInterchange: isChange,
          nextLine: isChange ? routeSegments[sIdx + 1].leg.line : null,
          nextColor: isChange ? routeSegments[sIdx + 1].color : null,
        });
      });
    });
    const legBreadcrumb = routeSegments.map(s => ({ line: s.leg.line, lKey: s.lKey, color: s.color }));
    let legIdx = 0;
    let phase = "ride";
    let phaseStart = performance.now();
    pauseSnapshot = null;

    // Pure-math arc-length polyline sampler in screen space (zero DOM layout thrash!).
    const buildScreenPolyline = (coords, vw, vh) => {
      const pts = coords.map(([lat, lon]) => toScreen(lat, lon, vw, vh));
      const cum = [0];
      let total = 0;
      for (let i = 0; i < pts.length - 1; i++) {
        total += Math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y);
        cum.push(total);
      }
      return { pts, cum, total };
    };

    const samplePoly = (poly, dist) => {
      const { pts, cum, total } = poly;
      if (pts.length === 0) return { x: 0, y: 0 };
      if (pts.length === 1 || dist <= 0) return pts[0];
      if (dist >= total) return pts[pts.length - 1];
      let i = 0;
      while (i < cum.length - 2 && cum[i + 1] < dist) i++;
      const span = cum[i + 1] - cum[i] || 1;
      const u = (dist - cum[i]) / span;
      return {
        x: pts[i].x + (pts[i + 1].x - pts[i].x) * u,
        y: pts[i].y + (pts[i + 1].y - pts[i].y) * u,
      };
    };

    const getPoseSmooth = (poly, dist) => {
      const d = Math.max(0, Math.min(poly.total, dist));
      const p = samplePoly(poly, d);
      // Wide forward-safe look-ahead eliminates corner angle jitter.
      const d1 = d >= poly.total - 10 ? Math.max(0, poly.total - 14) : d;
      const d2 = Math.min(poly.total, d1 + 14);
      const p1 = samplePoly(poly, d1);
      const p2 = samplePoly(poly, d2);
      const angle = (Math.atan2(p2.y - p1.y, p2.x - p1.x) * 180) / Math.PI;
      return { x: p.x, y: p.y, angle };
    };

    // Draw partial polyline string directly in pure JS (no strokeDashoffset blur glitches!).
    const partialPathD = (poly, maxDist) => {
      const { pts, cum, total } = poly;
      if (pts.length < 2 || maxDist <= 0) return "";
      if (maxDist >= total) return "M " + pts.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" L ");
      const out = [`${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`];
      for (let i = 1; i < pts.length; i++) {
        if (cum[i] <= maxDist) {
          out.push(`${pts[i].x.toFixed(1)},${pts[i].y.toFixed(1)}`);
        } else {
          const end = samplePoly(poly, maxDist);
          out.push(`${end.x.toFixed(1)},${end.y.toFixed(1)}`);
          break;
        }
      }
      return "M " + out.join(" L ");
    };

    renderTrainAt = (idx, easedVal, opacityOverride = null) => {
      const seg = routeSegments[idx];
      if (!seg || !trainHead || !trainPulse) return;
      const rect = stage.getBoundingClientRect();
      const vw = rect.width || window.innerWidth;
      const vh = rect.height || window.innerHeight;

      routeSegments.forEach((s, i) => {
        s.glowEl.style.strokeDasharray = "";
        s.glowEl.style.strokeDashoffset = "";
        const poly = buildScreenPolyline(s.coords, vw, vh);
        if (i < idx) s.glowEl.setAttribute("d", partialPathD(poly, poly.total));
        else if (i > idx) s.glowEl.setAttribute("d", "");
        else s.glowEl.setAttribute("d", partialPathD(poly, poly.total * easedVal));
      });

      const poly = buildScreenPolyline(seg.coords, vw, vh);
      const len = poly.total || 1;
      const halfLen = 20;
      const dist = len > halfLen * 2
        ? halfLen + easedVal * (len - halfLen * 2)
        : easedVal * len;

      const pose = getPoseSmooth(poly, dist);
      const alpha = opacityOverride !== null ? opacityOverride : 1;

      trainHead.style.setProperty("--train-color", seg.color);
      trainPulse.style.stroke = seg.color;
      trainHead.setAttribute("opacity", alpha.toFixed(2));
      trainHead.setAttribute("transform", `translate(${pose.x.toFixed(1)} ${pose.y.toFixed(1)}) rotate(${pose.angle.toFixed(1)})`);
      trainPulse.setAttribute("cx", pose.x.toFixed(1));
      trainPulse.setAttribute("cy", pose.y.toFixed(1));
      trainPulse.setAttribute("opacity", animPaused ? "0.3" : (alpha * 0.6).toFixed(2));
    };

    const step = now => {
      if (animPaused) { trainRaf = 0; return; }
      const cur = routeSegments[legIdx];
      const elapsed = now - phaseStart;
      const doneStopsBefore = routeSegments.slice(0, legIdx).reduce((s, r) => s + Math.max(1, r.pathIds.length - 1), 0);
      const curStops = Math.max(1, cur.pathIds.length - 1);

      if (phase === "ride") {
        const dur = Math.max(3000, Math.min(18000, curStops * 760));
        const t = Math.min(1, elapsed / dur);
        const eased = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
        pauseSnapshot = { legIdx, phase, elapsed, eased };

        if (followEnabled) {
          const target = interpLatLon(cur.coords, eased);
          const followZoom = Math.max(overviewCam.zoom + 0.55, 13.4);
          cam.lat += (target.lat - cam.lat) * 0.068;
          cam.lon += (target.lon - cam.lon) * 0.068;
          cam.zoom += (Math.min(14.0, followZoom) - cam.zoom) * 0.055;
          updateOverlay(true);
        }

        renderTrainAt(legIdx, eased);

        const stopFloat = doneStopsBefore + eased * curStops;
        const activeStopIdx = Math.min(flatStops.length - 1, Math.round(stopFloat));
        const pct = (stopFloat / grandStops) * 100;
        onProgress?.({
          active: true, pct, legIdx, activeStopIdx, flatStops, legBreadcrumb,
          label: `Leg ${legIdx + 1} of ${routeSegments.length}: ${shortLabel(cur.leg.from_station_name)} → ${shortLabel(cur.leg.to_station_name)}`,
          status: `${cur.leg.line} Line`,
        });

        if (t >= 1) { phaseStart = now; phase = legIdx < routeSegments.length - 1 ? "pause" : "done"; }
      } else if (phase === "pause") {
        pauseSnapshot = { legIdx, phase, elapsed, eased: 1 };
        const nextSeg = routeSegments[legIdx + 1];
        const p = Math.min(1, elapsed / 1200);
        if (p < 0.45) {
          renderTrainAt(legIdx, 1, 1 - p / 0.45);
        } else {
          renderTrainAt(legIdx + 1, 0, Math.min(1, (p - 0.45) / 0.55));
        }
        onProgress?.({
          active: true, pct: ((doneStopsBefore + curStops) / grandStops) * 100, legIdx: legIdx + 1,
          activeStopIdx: doneStopsBefore + curStops, flatStops, legBreadcrumb,
          label: `Change at ${shortLabel(cur.leg.to_station_name)} → ${nextSeg.leg.line}`,
          status: "Interchange",
        });
        if (elapsed > 1250) { legIdx += 1; phase = "ride"; phaseStart = now; }
      } else {
        pauseSnapshot = { legIdx, phase, elapsed, eased: 1 };
        if (followEnabled) {
          cam.lat += (overviewCam.lat - cam.lat) * 0.045;
          cam.lon += (overviewCam.lon - cam.lon) * 0.045;
          cam.zoom += (overviewCam.zoom - cam.zoom) * 0.045;
          updateOverlay(true);
          renderTrainAt(legIdx, 1);
        }
        onProgress?.({
          active: true, pct: 100, legIdx: routeSegments.length - 1,
          activeStopIdx: flatStops.length - 1, flatStops, legBreadcrumb,
          label: `Arrived: ${shortLabel(journey.legs.at(-1).to_station_name)}`,
          status: "Route complete",
        });
        if (elapsed > 3800) {
          legIdx = 0; phase = "ride"; phaseStart = now;
        }
      }
      trainRaf = requestAnimationFrame(step);
    };
    stepFn = step;
    setJourneyResume = snap => {
      legIdx = snap.legIdx;
      phase = snap.phase;
      phaseStart = performance.now() - snap.elapsed;
      trainRaf = requestAnimationFrame(step);
    };
    trainRaf = requestAnimationFrame(step);
  };

  document.getElementById("replay-btn")?.addEventListener("click", () => {
    if (activeJourney) setJourney(activeJourney);
  });

  // Expose exact resume helper captured by closure inside setJourney.
  let setJourneyResume = () => setJourney(activeJourney);

  const pauseAnimation = () => {
    if (!activeJourney || !routeSegments.length || animPaused) return;
    animPaused = true;
    syncPauseBtn();
    if (trainRaf) { cancelAnimationFrame(trainRaf); trainRaf = 0; }
    followEnabled = false;
    if (pauseSnapshot && renderTrainAt) renderTrainAt(pauseSnapshot.legIdx, pauseSnapshot.eased);
    onProgress?.({ active: true, status: "Paused" });
  };

  pauseBtn?.addEventListener("click", () => {
    if (!activeJourney || !routeSegments.length) return;
    if (!animPaused) {
      pauseAnimation();
    } else if (stepFn && pauseSnapshot) {
      animPaused = false;
      syncPauseBtn();
      followEnabled = true;
      setJourneyResume(pauseSnapshot);
    } else {
      setJourney(activeJourney);
    }
  });

  fitStops([]);
  _mapState = { setJourney, pause: pauseAnimation, replay: () => activeJourney && setJourney(activeJourney) };
  return _mapState;
}
