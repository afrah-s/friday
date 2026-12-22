// Local interactive SVG Bengaluru Metro map with:
// - Live animated metro train gliding from origin -> interchange -> destination
// - Progressive trail reveal, interchange transfer pause + color morph, Replay button
// - Collision-free zoom-aware labels with leader lines
// - GPS "Near me", zoom/pan, station search. Zero external libs or tiles.

let _activeTrainRaf = 0;

async function renderMetroMap(container, onJourney, activeJourney = null) {
  if (_activeTrainRaf) {
    cancelAnimationFrame(_activeTrainRaf);
    _activeTrainRaf = 0;
  }

  const ns = "http://www.w3.org/2000/svg";
  const make = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const svgEl = (tag, attrs = {}) => {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };

  container.replaceChildren(make("p", "Loading local metro network…", "subtle"));

  try {
    let data;
    try {
      const response = await fetch("/console-api/map");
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

    container.replaceChildren();

    const colors = {
      purple: "#9b51e0",
      green: "#22c55e",
      yellow: "#facc15",
      pink: "#f43f8f",
      blue: "#38bdf8",
    };
    const normLine = line => String(line || "").toLowerCase().split(" ")[0];
    const lineColor = line => colors[normLine(line)] || "#94a3b8";
    const edgeKey = (a, b, line) => `${a}|${b}|${normLine(line)}`;
    const shortLabel = name =>
      String(name || "").replace(/\s*\([^)]*\)\s*/g, " ").replace(/\s+/g, " ").trim();

    // Geographic projection into 1000x680 world coordinates.
    const WORLD_W = 1000;
    const WORLD_H = 680;
    const lat0 = stations.reduce((s, p) => s + p.lat, 0) / stations.length;
    const raw = stations.map(s => ({
      ...s,
      x: s.lon * Math.cos((lat0 * Math.PI) / 180),
      y: -s.lat,
    }));
    const minX = Math.min(...raw.map(s => s.x));
    const maxX = Math.max(...raw.map(s => s.x));
    const minY = Math.min(...raw.map(s => s.y));
    const maxY = Math.max(...raw.map(s => s.y));
    const scale = Math.min(900 / (maxX - minX || 1), 580 / (maxY - minY || 1));
    const points = new Map(
      raw.map(s => [
        s.id,
        {
          ...s,
          x: WORLD_W / 2 + (s.x - (minX + maxX) / 2) * scale,
          y: WORLD_H / 2 + (s.y - (minY + maxY) / 2) * scale,
        },
      ])
    );

    // Per-line adjacency for recovering exact leg paths.
    const adjByLine = new Map();
    const addAdj = (lKey, a, b) => {
      if (!adjByLine.has(lKey)) adjByLine.set(lKey, new Map());
      const g = adjByLine.get(lKey);
      if (!g.has(a)) g.set(a, []);
      if (!g.has(b)) g.set(b, []);
      if (!g.get(a).includes(b)) g.get(a).push(b);
      if (!g.get(b).includes(a)) g.get(b).push(a);
    };
    for (const edge of edges) addAdj(normLine(edge.line), edge.from, edge.to);

    const bfsLegPath = (lKey, start, goal) => {
      const g = adjByLine.get(lKey);
      if (!g || !g.has(start) || !g.has(goal)) return [start, goal];
      const queue = [start];
      const prev = new Map([[start, null]]);
      while (queue.length) {
        const cur = queue.shift();
        if (cur === goal) break;
        for (const nxt of g.get(cur) || []) {
          if (!prev.has(nxt)) {
            prev.set(nxt, cur);
            queue.push(nxt);
          }
        }
      }
      if (!prev.has(goal)) return [start, goal];
      const path = [];
      let cur = goal;
      while (cur !== null) {
        path.push(cur);
        cur = prev.get(cur);
      }
      return path.reverse();
    };

    const hasRoute = Boolean(activeJourney?.legs?.length);
    const activeEdgeKeys = new Set();
    const activeStationIds = new Set();
    const orderedRouteSegments = [];
    const interchangeIds = new Set(
      (activeJourney?.interchanges || []).map(c => c.stop_id).filter(Boolean)
    );
    const originId = hasRoute ? activeJourney.legs[0].from_station : null;
    const destId = hasRoute
      ? activeJourney.legs[activeJourney.legs.length - 1].to_station
      : null;

    if (hasRoute) {
      for (const leg of activeJourney.legs) {
        const lKey = normLine(leg.line);
        const path = bfsLegPath(lKey, leg.from_station, leg.to_station);
        for (const sid of path) activeStationIds.add(sid);
        for (let i = 0; i < path.length - 1; i += 1) {
          activeEdgeKeys.add(edgeKey(path[i], path[i + 1], lKey));
          activeEdgeKeys.add(edgeKey(path[i + 1], path[i], lKey));
        }
        orderedRouteSegments.push({
          line: leg.line,
          lKey,
          path,
          fromName: leg.from_station_name,
          toName: leg.to_station_name,
        });
      }
    }

    // Toolbar: station search + Near me + Replay + zoom controls.
    const toolbar = make("div", null, "map-toolbar");
    const searchInput = make("input", null, "map-search");
    searchInput.type = "search";
    searchInput.placeholder = "Search station…";
    searchInput.setAttribute("aria-label", "Search metro station on map");
    const listId = "friday-station-list";
    searchInput.setAttribute("list", listId);
    const datalist = make("datalist");
    datalist.id = listId;
    const sortedStations = [...stations].sort((a, b) => a.name.localeCompare(b.name));
    sortedStations.forEach(s => datalist.append(new Option(s.name, s.name)));

    const zoomGroup = make("div", null, "map-zoom-group");
    const nearMeBtn = make("button", "◎ Near me", "map-tool-btn map-near-btn");
    const replayBtn = hasRoute ? make("button", "↻ Replay", "map-tool-btn map-replay-btn") : null;
    const zoomOutBtn = make("button", "−", "map-tool-btn");
    const zoomResetBtn = make("button", "Fit", "map-tool-btn");
    const zoomInBtn = make("button", "+", "map-tool-btn");
    for (const btn of [nearMeBtn, replayBtn, zoomOutBtn, zoomResetBtn, zoomInBtn].filter(Boolean)) {
      btn.type = "button";
    }
    nearMeBtn.setAttribute("aria-label", "Find nearest metro stations using GPS");
    zoomOutBtn.setAttribute("aria-label", "Zoom out");
    zoomInBtn.setAttribute("aria-label", "Zoom in");
    zoomGroup.append(nearMeBtn);
    if (replayBtn) zoomGroup.append(replayBtn);
    zoomGroup.append(zoomOutBtn, zoomResetBtn, zoomInBtn);

    const nearbyBar = make("div", null, "map-nearby-bar");
    nearbyBar.hidden = true;

    toolbar.append(searchInput, datalist, zoomGroup);
    container.append(toolbar, nearbyBar);

    // Active route summary banner with live train leg status pill.
    let livePill = null;
    if (hasRoute) {
      const banner = make("div", null, "map-route-banner");
      const chips = make("div", null, "map-route-chips");
      activeJourney.legs.forEach((leg, i) => {
        const badge = make("span", leg.line, "map-line-chip");
        badge.style.setProperty("--chip-color", lineColor(leg.line));
        if (normLine(leg.line) === "yellow") badge.classList.add("is-yellow");
        chips.append(badge);
        if (activeJourney.interchanges?.[i]) {
          chips.append(
            make("span", "◇ " + shortLabel(activeJourney.interchanges[i].stop_name), "map-change-chip")
          );
        }
      });
      const stats = make("div", null, "map-route-stats");
      livePill = make("span", "Live route", "train-live-pill");
      stats.append(
        livePill,
        make("span", `${activeJourney.stations_travelled} stops`),
        make(
          "strong",
          activeJourney.fare_rs == null ? "N/A" : `₹${activeJourney.fare_rs}`
        )
      );
      banner.append(chips, stats);
      container.append(banner);
    }

    // SVG canvas wrapper.
    const canvasWrap = make("div", null, "map-canvas-wrap");
    const svg = svgEl("svg", {
      class: hasRoute ? "metro-map has-route" : "metro-map",
      role: "img",
      "aria-label": "Bengaluru Metro station map",
    });

    const defs = svgEl("defs");
    const glow = svgEl("filter", { id: "route-glow", x: "-30%", y: "-30%", width: "160%", height: "160%" });
    glow.append(svgEl("feGaussianBlur", { stdDeviation: "3.5", result: "blur" }));
    const merge = svgEl("feMerge");
    merge.append(svgEl("feMergeNode", { in: "blur" }), svgEl("feMergeNode", { in: "SourceGraphic" }));
    glow.append(merge);
    defs.append(glow);
    svg.append(defs);

    const baseLayer = svgEl("g", { class: "map-layer-base" });
    const routeLayer = svgEl("g", { class: "map-layer-route" });
    const stationLayer = svgEl("g", { class: "map-layer-stations" });
    const trainLayer = svgEl("g", { class: "map-layer-train" });
    const labelLayer = svgEl("g", { class: "map-layer-labels" });
    svg.append(baseLayer, routeLayer, stationLayer, trainLayer, labelLayer);
    canvasWrap.append(svg);
    container.append(canvasWrap);

    // Base network edges.
    for (const edge of edges) {
      const a = points.get(edge.from);
      const b = points.get(edge.to);
      if (!a || !b) continue;
      const active = activeEdgeKeys.has(edgeKey(edge.from, edge.to, edge.line));
      baseLayer.append(
        svgEl("line", {
          x1: a.x, y1: a.y, x2: b.x, y2: b.y,
          stroke: lineColor(edge.line),
          "stroke-width": hasRoute ? 2.2 : 3.6,
          "stroke-linecap": "round",
          class: hasRoute && !active ? "map-edge is-dimmed" : "map-edge",
        })
      );
    }

    // Active route SVG paths (kept for train geometry & progressive reveal).
    const animatedLegs = [];
    for (const seg of orderedRouteSegments) {
      const coords = seg.path
        .map(id => points.get(id))
        .filter(Boolean)
        .map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`);
      if (coords.length < 2) continue;
      const d = "M " + coords.join(" L ");
      const color = lineColor(seg.line);

      const baseLeg = svgEl("path", {
        d, fill: "none", stroke: color, "stroke-width": 5.5,
        "stroke-linecap": "round", "stroke-linejoin": "round",
        opacity: 0.28,
      });
      const trailLeg = svgEl("path", {
        d, fill: "none", stroke: color, "stroke-width": 6,
        "stroke-linecap": "round", "stroke-linejoin": "round",
        filter: "url(#route-glow)",
      });
      const flowLeg = svgEl("path", {
        d, fill: "none",
        stroke: seg.lKey === "yellow" ? "#1c1705" : "#ffffff",
        "stroke-width": 1.6,
        "stroke-linecap": "round", "stroke-linejoin": "round",
        "stroke-dasharray": "6 10",
        class: "map-route-flow",
      });
      routeLayer.append(baseLeg, trailLeg, flowLeg);
      animatedLegs.push({ seg, trailLeg, color });
    }

    // Journey selector controls.
    const from = make("select");
    const to = make("select");
    from.setAttribute("aria-label", "Origin station");
    to.setAttribute("aria-label", "Destination station");
    for (const select of [from, to]) {
      select.append(new Option("From / To station", ""));
      sortedStations.forEach(s => select.append(new Option(s.name, s.id)));
    }
    if (originId && points.has(originId)) from.value = originId;
    if (destId && points.has(destId)) to.value = destId;

    const controls = make("div", null, "map-controls");
    const go = make("button", "Plan route");
    go.type = "button";
    go.addEventListener("click", () => {
      if (points.has(from.value) && points.has(to.value) && from.value !== to.value) {
        onJourney(points.get(from.value).name, points.get(to.value).name);
      }
    });

    const update = () => {
      go.disabled = !from.value || !to.value || from.value === to.value;
      stationLayer.querySelectorAll(".map-station").forEach(dot => {
        dot.classList.toggle("selected", dot.dataset.id === from.value || dot.dataset.id === to.value);
      });
    };
    for (const select of [from, to]) select.addEventListener("change", update);
    const choose = id => {
      if (!from.value || to.value) {
        from.value = id;
        to.value = "";
      } else {
        to.value = id;
      }
      update();
    };

    // Draw stations & pulsing interchange rings.
    for (const point of points.values()) {
      const isOrigin = point.id === originId;
      const isDest = point.id === destId;
      const isInterchange = interchangeIds.has(point.id);
      const isActive = activeStationIds.has(point.id);

      if (isInterchange) {
        stationLayer.append(
          svgEl("circle", { cx: point.x, cy: point.y, r: 9, class: "map-interchange-pulse" })
        );
      }

      const dot = svgEl("circle", {
        cx: point.x, cy: point.y,
        r: isOrigin || isDest ? 6 : isInterchange ? 5.4 : isActive ? 3.8 : 2.9,
        tabindex: 0, role: "button", "aria-label": point.name,
      });
      dot.classList.add("map-station");
      if (hasRoute && !isActive) dot.classList.add("is-dimmed");
      if (isActive) dot.classList.add("is-route");
      if (isInterchange) dot.classList.add("is-interchange");
      if (isOrigin || isDest) dot.classList.add("is-endpoint");
      dot.dataset.id = point.id;

      const title = svgEl("title");
      title.textContent = point.name;
      dot.append(title);
      dot.addEventListener("click", () => choose(point.id));
      dot.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          choose(point.id);
        }
      });
      stationLayer.append(dot);
    }

    // Collision-free zoom-aware label layout with leader lines.
    const routeLabelItems = [];
    if (hasRoute) {
      if (originId && points.has(originId)) {
        routeLabelItems.push({ point: points.get(originId), text: shortLabel(points.get(originId).name), cls: "is-endpoint" });
      }
      for (const cid of interchangeIds) {
        if (points.has(cid)) {
          routeLabelItems.push({ point: points.get(cid), text: "◇ " + shortLabel(points.get(cid).name), cls: "is-interchange" });
        }
      }
      if (destId && points.has(destId)) {
        routeLabelItems.push({ point: points.get(destId), text: shortLabel(points.get(destId).name), cls: "is-endpoint" });
      }
    }

    const boxesOverlap = (a, b) => !(a.x2 < b.x1 || a.x1 > b.x2 || a.y2 < b.y1 || a.y1 > b.y2);

    const layoutRouteLabels = () => {
      labelLayer.querySelectorAll(".map-label, .map-label-leader").forEach(el => el.remove());
      if (!routeLabelItems.length) return;

      const s = Math.max(0.32, Math.min(1.0, vb.w / WORLD_W));
      const fontSize = 18 * s;
      const charW = fontSize * 0.56;
      const padX = 5 * s;
      const padY = 3 * s;
      const lineH = fontSize * 1.3;
      const cx = routeLabelItems.reduce((sum, item) => sum + item.point.x, 0) / routeLabelItems.length;
      const cy = routeLabelItems.reduce((sum, item) => sum + item.point.y, 0) / routeLabelItems.length;
      const obstacles = [...activeStationIds]
        .map(id => points.get(id))
        .filter(Boolean)
        .map(p => ({ x1: p.x - 10 * s, y1: p.y - 10 * s, x2: p.x + 10 * s, y2: p.y + 10 * s }));
      const placed = [];

      for (const item of routeLabelItems) {
        const p = item.point;
        const w = item.text.length * charW + padX * 2;
        const preferRight = p.x >= cx;
        const preferDown = p.y >= cy;
        const baseCandidates = [
          { dx: preferRight ? 20 : -20, dy: 0, anchor: preferRight ? "start" : "end" },
          { dx: preferRight ? -20 : 20, dy: 0, anchor: preferRight ? "end" : "start" },
          { dx: 0, dy: preferDown ? 30 : -24, anchor: "middle" },
          { dx: 0, dy: preferDown ? -24 : 30, anchor: "middle" },
          { dx: 20, dy: -22, anchor: "start" },
          { dx: -20, dy: -22, anchor: "end" },
          { dx: 20, dy: 26, anchor: "start" },
          { dx: -20, dy: 26, anchor: "end" },
        ];
        const makeBox = (tx, ty, anchor) => {
          const x1 = anchor === "start" ? tx - padX : anchor === "end" ? tx - w + padX : tx - w / 2;
          return { x1, y1: ty - lineH + padY, x2: x1 + w, y2: ty + padY * 1.5 };
        };
        let chosen = null;
        for (const mult of [1, 1.8, 2.7, 3.6]) {
          for (const c of baseCandidates) {
            const tx = p.x + c.dx * s * mult;
            const ty = p.y + c.dy * s * mult + fontSize * 0.35;
            const box = makeBox(tx, ty, c.anchor);
            if (placed.every(b => !boxesOverlap(box, b)) && obstacles.every(b => !boxesOverlap(box, b))) {
              chosen = { tx, ty, anchor: c.anchor, box, leader: true };
              break;
            }
          }
          if (chosen) break;
        }
        if (!chosen) {
          const c = baseCandidates[0];
          const tx = p.x + c.dx * s * 1.5;
          const ty = p.y + c.dy * s * 1.5 + fontSize * 0.35;
          chosen = { tx, ty, anchor: c.anchor, box: makeBox(tx, ty, c.anchor), leader: true };
        }
        placed.push(chosen.box);
        labelLayer.append(
          svgEl("line", {
            x1: p.x, y1: p.y,
            x2: chosen.anchor === "start" ? chosen.tx - 3 * s : chosen.anchor === "end" ? chosen.tx + 3 * s : chosen.tx,
            y2: chosen.ty - fontSize * 0.3,
            "stroke-width": Math.max(0.6, 1.15 * s),
            class: item.cls === "is-interchange" ? "map-label-leader is-interchange" : "map-label-leader",
          })
        );
        const label = svgEl("text", {
          x: chosen.tx, y: chosen.ty,
          "text-anchor": chosen.anchor,
          "font-size": fontSize.toFixed(1),
          "stroke-width": Math.max(1.4, 3.5 * s).toFixed(1),
          class: `map-label ${item.cls || ""}`.trim(),
        });
        label.textContent = item.text;
        labelLayer.append(label);
      }
    };

    // Animated Metro Train Engine (glides along route, morphs color at interchanges).
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    let trainNode = null;
    let transferRing = null;

    const startTrainAnimation = () => {
      if (_activeTrainRaf) {
        cancelAnimationFrame(_activeTrainRaf);
        _activeTrainRaf = 0;
      }
      if (!animatedLegs.length) return;
      trainLayer.replaceChildren();

      const prepared = animatedLegs.map(item => {
        const total = item.trailLeg.getTotalLength() || 1;
        item.trailLeg.style.strokeDasharray = `${total}`;
        item.trailLeg.style.strokeDashoffset = reduced.matches ? "0" : `${total}`;
        return { ...item, total };
      });

      if (reduced.matches) {
        if (livePill) livePill.textContent = `${prepared.length} leg${prepared.length > 1 ? "s" : ""}`;
        return;
      }

      transferRing = svgEl("circle", { cx: 0, cy: 0, r: 10, class: "map-interchange-pulse is-transfer", opacity: 0 });
      trainNode = svgEl("g", { class: "metro-train" });
      trainNode.append(
        svgEl("circle", { cx: 0, cy: 0, r: 11, class: "metro-train-halo" }),
        svgEl("rect", { x: -11, y: -5.5, width: 22, height: 11, rx: 5, class: "metro-train-body" }),
        svgEl("rect", { x: -6, y: -2.5, width: 5, height: 5, rx: 1.5, class: "metro-train-window" }),
        svgEl("rect", { x: 1, y: -2.5, width: 5, height: 5, rx: 1.5, class: "metro-train-window" })
      );
      trainLayer.append(transferRing, trainNode);

      // Build timeline: travel each leg, pause at interchange, linger at destination.
      let legIdx = 0;
      let phase = "ride"; // "ride" | "transfer" | "arrive"
      let phaseStart = performance.now();

      const legDuration = leg => Math.max(1500, Math.min(3600, leg.total * 11));

      const step = now => {
        if (!document.body.contains(svg)) {
          _activeTrainRaf = 0;
          return;
        }
        const current = prepared[legIdx];
        const elapsed = now - phaseStart;

        if (phase === "ride") {
          const t = Math.min(1, elapsed / legDuration(current));
          const eased = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
          const dist = eased * current.total;
          const pt = current.trailLeg.getPointAtLength(dist);
          const ahead = current.trailLeg.getPointAtLength(Math.min(current.total, dist + 2));
          const behind = current.trailLeg.getPointAtLength(Math.max(0, dist - 2));
          const angle = (Math.atan2(ahead.y - behind.y, ahead.x - behind.x) * 180) / Math.PI;
          const ts = Math.max(0.42, Math.min(1.0, vb.w / WORLD_W));

          current.trailLeg.style.strokeDashoffset = `${current.total * (1 - eased)}`;
          trainNode.style.setProperty("--train-color", current.color);
          trainNode.setAttribute("transform", `translate(${pt.x.toFixed(1)} ${pt.y.toFixed(1)}) rotate(${angle.toFixed(1)}) scale(${ts.toFixed(2)})`);
          transferRing.setAttribute("opacity", "0");

          if (livePill) {
            livePill.textContent = `Leg ${legIdx + 1}/${prepared.length} · ${current.seg.line}`;
            livePill.style.setProperty("--pill-color", current.color);
          }

          if (t >= 1) {
            phaseStart = now;
            phase = legIdx < prepared.length - 1 ? "transfer" : "arrive";
          }
        } else if (phase === "transfer") {
          const endPt = current.trailLeg.getPointAtLength(current.total);
          transferRing.setAttribute("cx", endPt.x.toFixed(1));
          transferRing.setAttribute("cy", endPt.y.toFixed(1));
          transferRing.setAttribute("opacity", "1");
          if (livePill) {
            livePill.textContent = `Change → ${prepared[legIdx + 1].seg.line}`;
            livePill.style.setProperty("--pill-color", "#f59e0b");
          }
          if (elapsed > 1050) {
            legIdx += 1;
            phase = "ride";
            phaseStart = now;
          }
        } else {
          transferRing.setAttribute("opacity", "0");
          if (livePill) {
            livePill.textContent = "Arrived ✓";
            livePill.style.setProperty("--pill-color", "#22c55e");
          }
          if (elapsed > 2200) {
            // Restart loop cleanly.
            prepared.forEach(item => { item.trailLeg.style.strokeDashoffset = `${item.total}`; });
            legIdx = 0;
            phase = "ride";
            phaseStart = now;
          }
        }

        _activeTrainRaf = requestAnimationFrame(step);
      };

      _activeTrainRaf = requestAnimationFrame(step);
    };

    if (replayBtn) replayBtn.addEventListener("click", startTrainAnimation);

    // Interactive viewBox zoom & pan.
    let vb = { x: 0, y: 0, w: WORLD_W, h: WORLD_H };
    const applyViewBox = () => {
      vb.w = Math.max(180, Math.min(WORLD_W * 1.1, vb.w));
      vb.h = (vb.w * WORLD_H) / WORLD_W;
      svg.setAttribute("viewBox", `${vb.x.toFixed(1)} ${vb.y.toFixed(1)} ${vb.w.toFixed(1)} ${vb.h.toFixed(1)}`);
      layoutRouteLabels();
    };

    const fitPoints = ids => {
      const pts = [...ids].map(id => points.get(id)).filter(Boolean);
      if (!pts.length) {
        vb = { x: 0, y: 0, w: WORLD_W, h: WORLD_H };
        applyViewBox();
        return;
      }
      const lx = Math.min(...pts.map(p => p.x));
      const rx = Math.max(...pts.map(p => p.x));
      const ty = Math.min(...pts.map(p => p.y));
      const by = Math.max(...pts.map(p => p.y));
      const pad = 120;
      const boxW = Math.max(380, rx - lx + pad * 2);
      const boxH = Math.max(250, by - ty + pad * 2);
      const finalW = Math.max(boxW, (boxH * WORLD_W) / WORLD_H);
      const finalH = (finalW * WORLD_H) / WORLD_W;
      vb = { x: (lx + rx) / 2 - finalW / 2, y: (ty + by) / 2 - finalH / 2, w: finalW, h: finalH };
      applyViewBox();
    };

    const zoomAt = factor => {
      const cx = vb.x + vb.w / 2;
      const cy = vb.y + vb.h / 2;
      const newW = Math.max(180, Math.min(WORLD_W * 1.1, vb.w * factor));
      const newH = (newW * WORLD_H) / WORLD_W;
      vb = { x: cx - newW / 2, y: cy - newH / 2, w: newW, h: newH };
      applyViewBox();
    };

    zoomInBtn.addEventListener("click", () => zoomAt(0.75));
    zoomOutBtn.addEventListener("click", () => zoomAt(1.33));
    zoomResetBtn.addEventListener("click", () => (hasRoute ? fitPoints(activeStationIds) : fitPoints([])));

    svg.addEventListener("wheel", event => {
      event.preventDefault();
      zoomAt(event.deltaY < 0 ? 0.85 : 1.18);
    }, { passive: false });

    let pan = null;
    svg.addEventListener("pointerdown", event => {
      if (event.target.classList?.contains("map-station")) return;
      pan = { x: event.clientX, y: event.clientY, vx: vb.x, vy: vb.y };
      svg.setPointerCapture(event.pointerId);
      svg.classList.add("is-panning");
    });
    svg.addEventListener("pointermove", event => {
      if (!pan) return;
      const rect = svg.getBoundingClientRect();
      vb.x = pan.vx - ((event.clientX - pan.x) * vb.w) / (rect.width || 1);
      vb.y = pan.vy - ((event.clientY - pan.y) * vb.h) / (rect.height || 1);
      applyViewBox();
    });
    const endPan = () => { pan = null; svg.classList.remove("is-panning"); };
    svg.addEventListener("pointerup", endPan);
    svg.addEventListener("pointercancel", endPan);

    // Station search jump & pulse.
    let searchMarker = null;
    const handleSearch = () => {
      const q = searchInput.value.trim().toLowerCase();
      if (!q) return;
      const match =
        sortedStations.find(s => s.name.toLowerCase() === q) ||
        sortedStations.find(s => s.name.toLowerCase().includes(q));
      if (!match || !points.has(match.id)) return;
      const p = points.get(match.id);
      if (searchMarker) searchMarker.remove();
      searchMarker = svgEl("circle", { cx: p.x, cy: p.y, r: 15, class: "map-interchange-pulse is-search" });
      stationLayer.append(searchMarker);
      vb = { x: p.x - 190, y: p.y - 130, w: 380, h: (380 * WORLD_H) / WORLD_W };
      applyViewBox();
    };
    searchInput.addEventListener("change", handleSearch);
    searchInput.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); handleSearch(); }
    });

    // GPS "Near me" lookup.
    let userMarker = null;
    const projectLatLon = (lat, lon) => ({
      x: WORLD_W / 2 + (lon * Math.cos((lat0 * Math.PI) / 180) - (minX + maxX) / 2) * scale,
      y: WORLD_H / 2 + (-lat - (minY + maxY) / 2) * scale,
    });
    nearMeBtn.addEventListener("click", () => {
      if (!navigator.geolocation) {
        nearbyBar.hidden = false;
        nearbyBar.replaceChildren(make("span", "Location is not supported in this browser.", "subtle"));
        return;
      }
      nearMeBtn.disabled = true;
      nearMeBtn.textContent = "Locating…";
      nearbyBar.hidden = false;
      nearbyBar.replaceChildren(make("span", "Finding nearest metro stations…", "subtle"));
      navigator.geolocation.getCurrentPosition(
        async pos => {
          try {
            const { latitude, longitude } = pos.coords;
            const res = await fetch(
              `/console-api/nearby?lat=${encodeURIComponent(latitude)}&lon=${encodeURIComponent(longitude)}&limit=3`
            );
            const payload = await res.json();
            if (!res.ok) throw new Error(payload.detail || "Nearby lookup failed.");
            const list = payload.stations || [];
            if (!list.length) throw new Error("No nearby stations found.");
            nearbyBar.replaceChildren(make("span", "Nearest:", "nearby-label"));
            list.forEach((st, idx) => {
              const chip = make(
                "button",
                `${shortLabel(st.stop_name)} (${Number(st.distance_km).toFixed(1)} km)`,
                idx === 0 ? "nearby-chip is-primary" : "nearby-chip"
              );
              chip.type = "button";
              chip.addEventListener("click", () => { from.value = st.stop_id; update(); });
              nearbyBar.append(chip);
            });
            from.value = list[0].stop_id;
            update();
            if (userMarker) userMarker.remove();
            const up = projectLatLon(latitude, longitude);
            userMarker = svgEl("g", { class: "map-user-marker" });
            userMarker.append(
              svgEl("circle", { cx: up.x, cy: up.y, r: 12, class: "map-interchange-pulse is-search" }),
              svgEl("circle", { cx: up.x, cy: up.y, r: 5.5, fill: "#38bdf8", stroke: "#fff", "stroke-width": 2 })
            );
            labelLayer.append(userMarker);
            fitPoints([...list.map(st => st.stop_id)]);
          } catch (err) {
            nearbyBar.replaceChildren(make("span", err.message || "Could not find nearby stations.", "subtle"));
          } finally {
            nearMeBtn.disabled = false;
            nearMeBtn.textContent = "◎ Near me";
          }
        },
        () => {
          nearbyBar.replaceChildren(make("span", "Location permission denied or unavailable.", "subtle"));
          nearMeBtn.disabled = false;
          nearMeBtn.textContent = "◎ Near me";
        },
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
      );
    });

    controls.append(from, to, go);
    container.append(controls, make("p", "Scroll to zoom · Drag to pan · Click two stations to plan a route.", "map-hint"));
    update();
    if (hasRoute) {
      fitPoints(activeStationIds);
      startTrainAnimation();
    } else {
      applyViewBox();
    }
  } catch (error) {
    console.error("Friday metro map:", error);
    container.replaceChildren(make("p", "The metro map could not be displayed. " + error.message));
  }
}
