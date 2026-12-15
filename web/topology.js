// Shared, dependency-free SVG canvas for the lab and the sandbox designer.
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  function svg(tag, attrs, text) {
    const node = document.createElementNS(NS, tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    if (text != null) node.textContent = text;
    return node;
  }
  const clamp = (v, low, high) => Math.max(low, Math.min(v, high));
  const isWifi = d => ['STA', 'Cellphone'].includes(d.model);
  const isEndpoint = d => isWifi(d) || ['PC', 'Server'].includes(d.model);
  function portName(device, value) {
    if (!value) return '';
    if (device.model === 'PC') return 'GE0/0/0';
    return String(value).replace(/^(GigabitEthernet|GE)/i, 'GE').replace(/^(?:Ethernet|Eth)/i, 'Ethernet')
      .replace(/^GE0\/(\d+)$/, 'GE0/0/$1').replace(/\/0+(\d+)$/, '/$1');
  }
  const iconPaths = {
    router: 'M3 8h8l-3-3m3 3-3 3m13 5h-8l3 3m-3-3 3-3M16 4h4v4M4 16v4h4',
    switch: 'M3 5h18v14H3zM6 9h4m4 0h4M6 13h2m3 0h2m3 0h2M6 16h2m3 0h2m3 0h2',
    PC: 'M3 4h18v13H3zM12 17v4m-5 0h10',
    Server: 'M4 3h16v8H4zM4 13h16v8H4zM7 7h1m-1 10h1m4-10h5m-5 10h5',
    Cellphone: 'M7 2h10v20H7zM11 19h2m-3-14h4',
    STA: 'M5 7h14v11H5zM2 21h20M9 4q3-3 6 0',
    AP6050: 'M3 8q9-9 18 0M6 12q6-6 12 0m-9 4q3-3 6 0M12 19v1',
    AC6005: 'M3 14h18v7H3zM7 18h2m3 0h5M6 7q6-7 12 0m-9 3q3-3 6 0',
  };
  function kind(model) {
    return model.startsWith('AR') ? 'router' : /^S\d/.test(model) ? 'switch' : model;
  }
  function icon(model, size = 24) {
    const icon = svg('svg', { viewBox: '0 0 24 24', width: size, height: size, 'aria-hidden': true });
    icon.append(svg('path', { d: iconPaths[kind(model)] || iconPaths.PC, fill: 'none', stroke: 'currentColor',
      'stroke-width': 1.7, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
    return icon;
  }

  function connections(graph, name) {
    const list = [];
    graph.links.forEach((link, index) => {
      if (link.a === name || link.b === name) {
        const [a, b] = link.a === name ? ['a', 'b'] : ['b', 'a'];
        list.push({ index, from: name, to: link[b], out: link[a + 'Port'], in: link[b + 'Port'] });
      }
    });
    return list;
  }

  // Shortest wired path in the diagram, without assumptions about forwarding.
  function pathBetween(graph, from, to, excluded = new Set()) {
    const queue = [from], previous = new Map([[from, null]]);
    for (const name of queue) {
      if (name === to) break;
      for (const edge of connections(graph, name)) {
        if (excluded.has(edge.index) || previous.has(edge.to)) continue;
        previous.set(edge.to, edge);
        queue.push(edge.to);
      }
    }
    if (!previous.has(to)) return null;
    const hops = [];
    for (let edge = previous.get(to); edge; edge = previous.get(edge.from)) hops.unshift(edge);
    return hops;
  }

  function linkState(link, samples) {
    const rows = ['a', 'b'].map(side => samples?.get(link[side])?.ports?.[link[side + 'Port']]);
    if (rows.some(p => p && (p.phy !== 'up' || p.protocol !== 'up'))) return 'down';
    if (rows.some(p => p?.stp && p.stp !== 'FORWARDING')) return 'blocked';
    if (rows.every(Boolean)) return 'up';
    return rows.some(Boolean) ? 'partial' : 'unknown';
  }

  // Keep labels close to their own port or annotation, without covering nodes.
  function labelPosition(occupied, x, y, w, h) {
    for (let ring = 0; ring < 25; ring++) {
      const dx = ring * 14, dy = ring * 21;
      for (const [sx, sy] of [[dx, 0], [-dx, 0], [0, -dy], [0, dy], [dx, -dy], [-dx, dy]]) {
        const p = { x: x + sx, y: y + sy, w, h };
        if (!occupied.some(r => Math.abs(p.x - r.x) * 2 < w + r.w + 5 &&
                                Math.abs(p.y - r.y) * 2 < h + r.h + 5)) {
          occupied.push(p);
          return p;
        }
      }
    }
    return { x, y };
  }

  class Canvas {
    constructor(host, options = {}) {
      this.host = host;
      this.options = options;
      this.svg = svg('svg', { width: '100%', height: '100%', class: 'network-graph',
        role: 'group', 'aria-label': '网络拓扑图', 'font-family': 'Segoe UI, Microsoft YaHei, sans-serif' });
      this.world = svg('g', {});
      this.svg.append(this.world);
      this.host.append(this.svg);
      this.zoom = 1;
      this.dx = this.dy = 0;
      this.auto = true;
      this.graph = { devices: [], links: [] };
      this.view = {};
      this.resize = new ResizeObserver(() => { if (this.auto) this.fit(); });
      this.resize.observe(host);
      this.svg.addEventListener('pointerdown', e => this.start(e));
      this.svg.addEventListener('pointermove', e => this.move(e));
      this.svg.addEventListener('pointerup', e => this.finish(e));
      this.svg.addEventListener('lostpointercapture', e => this.finish(e, true));
      this.svg.addEventListener('pointercancel', e => this.finish(e, true));
      this.svg.addEventListener('wheel', e => {
        if (!options.edit && !e.ctrlKey && !host.closest('.map-expanded')) return;
        e.preventDefault();
        const rect = this.svg.getBoundingClientRect();
        this.scale(e.deltaY > 0 ? 1 / 1.15 : 1.15, e.clientX - rect.left, e.clientY - rect.top);
      }, { passive: false });
      this.svg.addEventListener('keydown', e => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        const target = e.target.closest('[data-node],[data-edge]');
        if (!target) return;
        e.preventDefault();
        this.select(target.dataset);
      });
    }

    select(target) {
      if (target?.node != null) this.options.node?.(Number(target.node));
      else if (target?.edge != null) this.options.edge?.(Number(target.edge));
      else this.options.clear?.();
    }

    start(e) {
      if (e.button !== 0 || this.drag || !e.isPrimary) return;
      const target = e.target.closest('[data-node],[data-edge]')?.dataset;
      const d = this.options.edit && target?.node != null ? this.graph.devices[target.node] : null;
      this.drag = { id: e.pointerId, x: e.clientX, y: e.clientY, dx: this.dx, dy: this.dy,
        target, d, ox: d?.x, oy: d?.y, moved: false };
      this.svg.setPointerCapture(e.pointerId);
    }

    move(e) {
      const p = this.drag;
      if (!p || e.pointerId !== p.id) return;
      const dx = e.clientX - p.x, dy = e.clientY - p.y;
      if (!p.moved && Math.hypot(dx, dy) < 4) return;
      p.moved = true;
      this.auto = false;
      if (!p.d) {
        this.dx = p.dx + dx;
        this.dy = p.dy + dy;
        this.transform();
      } else {
        const snap = this.options.snap?.() && !e.altKey ? 10 : 1;
        p.d.x = clamp(Math.round((p.ox + dx / this.zoom) / snap) * snap, 0, 3000);
        p.d.y = clamp(Math.round((p.oy + dy / this.zoom) / snap) * snap, 0, 3000);
        this.paint();
      }
    }

    finish(e, cancel = false) {
      const p = this.drag;
      if (!p || e.pointerId !== p.id) return;
      this.drag = null;
      if (cancel && p.d) {
        p.d.x = p.ox;
        p.d.y = p.oy;
        this.paint();
      } else if (!cancel && !p.moved) this.select(p.target);
      else if (!cancel && p.d) this.options.moved?.(Number(p.target.node));
    }

    fit() {
      this.auto = true;
      const { clientWidth: w, clientHeight: h } = this.host;
      if (!w || !h) return;
      const b = this.bounds();
      this.zoom = Math.min(1.38, w / b.w, h / b.h);
      this.dx = (w - b.w * this.zoom) / 2 - b.x * this.zoom;
      this.dy = (h - b.h * this.zoom) / 2 - b.y * this.zoom;
      this.transform();
    }

    bounds() {
      // Include the extents of curved parallel links and displaced labels.
      const box = this.world.getBBox();
      return box.width ? { x: box.x - 24, y: box.y - 24, w: box.width + 48, h: box.height + 48 }
        : { x: 0, y: 0, w: 800, h: 460 };
    }

    scale(factor, x = this.host.clientWidth / 2, y = this.host.clientHeight / 2) {
      this.auto = false;
      const z = clamp(this.zoom * factor, .07, 3.5);
      this.dx = x - (x - this.dx) * z / this.zoom;
      this.dy = y - (y - this.dy) * z / this.zoom;
      this.zoom = z;
      this.transform();
    }

    center(device) {
      this.auto = false;
      this.zoom = Math.max(.95, this.zoom);
      this.dx = this.host.clientWidth / 2 - (device.x + 58) * this.zoom;
      this.dy = this.host.clientHeight / 2 - (device.y + 34) * this.zoom;
      this.transform();
    }

    transform() {
      this.world.setAttribute('transform', `translate(${this.dx},${this.dy}) scale(${this.zoom})`);
      this.options.zoom?.(Math.round(this.zoom * 100));
    }

    show(graph, view = {}, fit = false) {
      this.graph = graph;
      this.view = view;
      this.paint();
      if (fit || this.auto) this.fit();
    }

    // Follow the chosen SVG curve, including reversed and parallel hops.
    showHop(hop, playing) {
      this.world.querySelector('.hop-marker')?.remove();
      this.world.querySelector('.current-hop')?.classList.remove('current-hop');
      if (!hop) return;
      const line = this.world.querySelector(`[data-edge="${hop.index}"] .route-line`);
      if (!line) return;
      line.classList.add('current-hop');
      const forward = this.graph.links[hop.index].a === hop.from;
      const length = line.getTotalLength();
      const marker = svg('g', { class: 'hop-marker', 'pointer-events': 'none' });
      marker.append(svg('circle', { r: 10, fill: '#0675e5', stroke: '#fff', 'stroke-width': 2 }),
        svg('path', { d: 'M-2 -4L3 0L-2 4', fill: 'none', stroke: 'white', 'stroke-width': 2 }));
      const place = fraction => {
        const offset = length * (forward ? fraction : 1 - fraction);
        const p = line.getPointAtLength(offset), next = line.getPointAtLength(offset + (forward ? 1 : -1));
        marker.setAttribute('transform', `translate(${p.x} ${p.y}) rotate(${Math.atan2(next.y - p.y, next.x - p.x) * 180 / Math.PI})`);
      };
      this.world.append(marker);
      place(.5);
      if (!playing || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      const start = performance.now();
      const tick = now => {
        if (!marker.isConnected) return;
        const t = Math.min(1, (now - start) / 1150);
        place(.12 + .76 * t);
        if (t < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }

    paint() {
      const { devices, links, txttips } = this.graph;
      const { selected, edge, focus = [], route, status, ports, notes, results, samples } = this.view;
      const scene = document.createDocumentFragment();
      const dark = document.documentElement.dataset.theme === 'huawei';
      const ink = dark ? '#eef5ff' : '#193654', dim = dark ? '#acc3dc' : '#546e89';
      const accent = dark ? '#78bcff' : '#096ad7', card = dark ? '#172941' : '#ffffff';
      const map = new Map(devices.map((d, i) => [d.name, { x: (d.x ?? 100 + 190 * (i % 5)) + 58,
        y: (d.y ?? 80 + 135 * Math.floor(i / 5)) + 34 }]));
      const active = new Set(route?.map(hop => hop.index) || []);
      const visited = new Set(route?.flatMap(hop => [hop.from, hop.to]) || []);
      const pairs = new Map();
      links.forEach((l, i) => {
        const key = [l.a, l.b].sort().join('|');
        if (!pairs.has(key)) pairs.set(key, []);
        pairs.get(key).push(i);
      });
      const labels = [], occupied = [...map.values()].map(p => ({ ...p, w: 120, h: 72 }));
      links.forEach((l, i) => {
        const a = map.get(l.a), b = map.get(l.b);
        if (!a || !b) return;
        const parallel = pairs.get([l.a, l.b].sort().join('|'));
        const bend = (parallel.indexOf(i) - (parallel.length - 1) / 2) * 80 * (l.a < l.b ? 1 : -1);
        const dist = Math.hypot(b.x - a.x, b.y - a.y) || 1;
        const cx = (a.x + b.x) / 2 - (b.y - a.y) / dist * bend;
        const cy = (a.y + b.y) / 2 + (b.x - a.x) / dist * bend;
        const hot = route ? active.has(i) : edge === i || (selected && (l.a === selected || l.b === selected));
        const state = linkState(l, samples), down = state === 'down', blocked = state === 'blocked';
        const color = down ? '#db5252' : blocked ? (dark ? '#ffba4d' : '#b86b00') : hot ? accent :
          state === 'up' ? '#009a76' : dark ? '#6583a4' : '#91a9c3';
        const g = svg('g', { 'data-edge': i, 'data-link-state': state, role: 'button', tabindex: 0,
          'aria-label': `${l.a} ${l.aPort || '自动'} 连接 ${l.b} ${l.bPort || '自动'}` });
        const d = `M ${a.x} ${a.y} Q ${cx} ${cy} ${b.x} ${b.y}`;
        g.append(svg('title', {}, g.getAttribute('aria-label')),
          svg('path', { d, fill: 'none', stroke: color, 'stroke-width': hot ? 4 : 2.5,
            'stroke-dasharray': blocked ? '6 5' : active.has(i) ? '10 5' : 'none',
            class: active.has(i) ? 'route-line' : 'wire-line' }),
          svg('path', { d, fill: 'none', stroke: 'transparent', 'stroke-width': 18 }));
        scene.append(g);
        if (ports || edge === i || down || blocked) {
          const portNames = [l.aPort, l.bPort];
          if (Math.abs(a.x - b.x) > Math.abs(a.y - b.y) ? a.x > b.x : a.y > b.y) portNames.reverse();
          const text = (down ? 'DOWN  ' : blocked ? 'STP  ' : '') + portNames.map(s => String(s ?? '自动').replace(/^GigabitEthernet/i, 'GE')
            .replace(/^(?:Ethernet|Eth)0\/0\//i, 'E').replace(/^GE0\/(?:0\/)?/i, 'G')).join(' · ');
          const x = (a.x + 2 * cx + b.x) / 4, y = (a.y + 2 * cy + b.y) / 4;
          const w = text.length * 7.2 + 12;
          const pos = labelPosition(occupied, x, y, w, 20);
          const bg = svg('g', { transform: `translate(${pos.x} ${pos.y})`, 'data-edge': i, class: 'port-label' });
          if (pos.x !== x || pos.y !== y) bg.append(svg('path', { d: `M0 0L${x - pos.x} ${y - pos.y}`, stroke: color }));
          bg.append(svg('rect', { x: -w / 2, y: -10, width: w, height: 20, rx: 6, fill: card, stroke: color }),
            svg('text', { 'text-anchor': 'middle', y: 4, fill: down || blocked || hot ? color : ink, 'font-size': 12 }, text));
          labels.push(bg);
        }
      });
      if (notes) (txttips || []).forEach((t, i) => {
        const width = Array.from(t.text).reduce((w, c) => w + (c.charCodeAt(0) > 255 ? 13 : 7), 0);
        const p = labelPosition(occupied, (t.x ?? 100) + width / 2, (t.y ?? 60 + i * 20) + 9, width, 15);
        scene.append(svg('text', { x: p.x - width / 2, y: p.y + 4, 'font-size': 12, fill: dim,
          'pointer-events': 'none', 'paint-order': 'stroke', stroke: dark ? '#0e1c30' : '#f7faff', 'stroke-width': 3 }, t.text));
      });
      devices.forEach((d, i) => {
        const pos = map.get(d.name), row = status?.get(d.name), chosen = d.name === selected;
        const hot = route ? visited.has(d.name) : focus.includes(d.name);
        const result = results?.get(d.name);
        const tone = result === false ? '#db5252' : result ? '#049b78' : accent;
        const color = isEndpoint(d) ? '#098773' : ['AC6005', 'AP6050'].includes(d.model) ? '#8665d6' : '#2277ce';
        const g = svg('g', { 'data-node': i, transform: `translate(${pos.x - 58} ${pos.y - 34})`,
          role: 'button', tabindex: 0, 'aria-label': `${d.name} ${d.model}`, 'aria-pressed': String(chosen) });
        const desc = isWifi(d) ? '无线终端' : d.ip || d.model;
        g.append(svg('title', {}, `${d.name} · ${d.model} ${d.ip || ''}`));
        if (chosen || hot) g.append(svg('rect', { x: -4, y: -4, width: 124, height: 76, rx: 15, fill: tone, opacity: .14 }));
        g.append(svg('rect', { class: 'node-face', width: 116, height: 68, rx: 11, fill: card,
          stroke: chosen || hot || result != null ? tone : dark ? '#476280' : '#bccfe2',
          'stroke-width': chosen ? 3 : hot || result != null ? 2.5 : 1.6 }));
        const pict = icon(d.model, 24);
        pict.setAttribute('x', 9); pict.setAttribute('y', 9); pict.setAttribute('color', color);
        g.append(pict, svg('text', { x: 39, y: 28, fill: ink, 'font-size': d.name.length > 7 ? 12 : 16,
          'font-weight': 650 }, d.name.length > 10 ? d.name.slice(0, 9) + '…' : d.name),
          svg('text', { x: 10, y: 54, fill: dim, 'font-size': 12.5 }, desc));
        if (row?.port) g.append(svg('circle', { cx: 108, cy: 8, r: 5.5, stroke: card, 'stroke-width': 2,
          fill: row.up ? '#03b483' : '#9baabe' }));
        if (result != null) g.append(svg('circle', { cx: 110, cy: 59, r: 10, fill: tone }),
          svg('text', { x: 110, y: 64, 'text-anchor': 'middle', fill: 'white', 'font-size': 14 }, result ? '✓' : '×'));
        scene.append(g);
      });
      scene.append(...labels);
      const focusKey = document.activeElement?.dataset;
      const refocus = this.world.contains(document.activeElement) ?
        (focusKey.node != null ? `[data-node="${focusKey.node}"]` : `[data-edge="${focusKey.edge}"]`) : null;
      this.world.replaceChildren(scene);
      if (refocus) this.world.querySelector(refocus)?.focus({ preventScroll: true });
    }

    download(title) {
      const b = this.bounds();
      const copy = this.svg.cloneNode(true);
      copy.querySelector('.hop-marker')?.remove();
      copy.setAttribute('viewBox', `${b.x} ${b.y} ${b.w} ${b.h}`);
      copy.setAttribute('width', b.w * 2); copy.setAttribute('height', b.h * 2);
      copy.querySelector('g').removeAttribute('transform');
      copy.prepend(svg('rect', { x: b.x, y: b.y, width: b.w, height: b.h,
        fill: document.documentElement.dataset.theme === 'huawei' ? '#0e1c30' : '#f6faff' }));
      const blob = new Blob([new XMLSerializer().serializeToString(copy)], { type: 'image/svg+xml' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = (title || '网络拓扑').replace(/[\\/:*?"<>|]/g, '_') + '.svg';
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1500);
    }
  }

  window.Topology = { Canvas, icon, connections, pathBetween, linkState, isWifi, isEndpoint, portName };
})();
