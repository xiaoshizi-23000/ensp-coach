(function () {
  const $ = id => document.getElementById(id);
  const T = window.Topology;
  const panel = $('networkPanel'), detail = $('networkDetail');
  const from = $('pathFrom'), to = $('pathTo');
  let lab = null, step = null, state = null, selected = '', edge = -1, finding = false;
  let results = new Map(), status = new Map(), lastChecks = [];
  const samples = new Map();
  const log = [];
  let pending = null, autoTimer, expiryTimer, lastSample = '';
  let route = null, hopIndex = -1, playTimer = null, routeKey = '';
  const pressed = id => $(id).getAttribute('aria-pressed') === 'true';
  const press = (id, on) => $(id).setAttribute('aria-pressed', String(on));
  const canvas = new T.Canvas($('labMap'), {
    node: i => pick(lab.devices[i].name),
    edge: i => {
      const hop = route?.findIndex(h => h.index === i) ?? -1;
      if (finding && hop >= 0) return goHop(hop);
      pathMode(false); selected = ''; edge = i; redraw();
    },
    clear: () => { selected = ''; edge = -1; redraw(); },
    zoom: n => { $('mapFit').textContent = `适应 · ${n}%`; }
  });

  function add(tag, text, cls = '', parent = detail) {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }

  function action(text, fn, parent = detail) {
    const node = add('button', text, 'net-tool', parent);
    node.onclick = fn;
    return node;
  }

  function switchView(list) {
    press('listView', list);
    press('mapView', !list);
    $('mapContent').classList.toggle('hidden', list);
    $('devices').classList.toggle('hidden', !list);
    if (list && finding) pathMode(false);
    redraw();
  }

  function pathMode(on) {
    stopPlayback();
    finding = on;
    press('mapPath', on);
    $('pathPicker').classList.toggle('hidden', !on);
    from.value = on ? selected : '';
    to.value = selected = '';
    edge = -1;
    press('pathAvoid', false);
  }

  function pick(name) {
    if (finding) {
      if (!from.value || to.value) { from.value = name; to.value = ''; }
      else to.value = name;
    } else {
      selected = name;
      edge = -1;
    }
    redraw();
  }

  function setMonitor(open) {
    $('monitorBar').classList.toggle('hidden', !open);
    $('networkMonitor').setAttribute('aria-expanded', String(open));
    if (!open) watch(false);
    if (lab) monitorSummary();
  }

  const clock = seconds => new Date(seconds * 1000).toLocaleTimeString('zh-CN', { hour12: false });
  const portText = info => `${info.phy === '*down' ? '管理关闭' : info.phy.toUpperCase()}/${info.protocol.toUpperCase()}` +
    (info.stp ? ` · ${info.role} ${info.stp}` : '');
  const online = name => status.get(name)?.up && status.get(name)?.port;
  const abnormal = value => value === 'down' || value === 'blocked';
  const stateName = { up: '双端 UP', down: '接口 DOWN', blocked: '生成树未转发', partial: '单端 UP', unknown: '未采集' };

  function expireSamples() {
    clearTimeout(expiryTimer);
    let next = Infinity;
    for (const [name, row] of samples) {
      const left = row.at * 1000 + 60000 - Date.now();
      if (left <= 0) samples.delete(name);
      else next = Math.min(next, left);
    }
    if (next < Infinity) expiryTimer = setTimeout(() => { expireSamples(); redraw(); }, next + 5);
  }

  function clearSamples() {
    pending = null;
    clearTimeout(expiryTimer);
    samples.clear();
    log.length = 0;
    lastSample = '';
  }

  function scheduleWatch() {
    clearTimeout(autoTimer);
    if (!pressed('watchAll') || document.hidden || pending) return;
    autoTimer = setTimeout(() => collect(null, true), 15000);
  }

  function watch(on) {
    press('watchAll', on);
    $('watchAll').textContent = on ? '停止自动' : '自动 · 15 秒';
    clearTimeout(autoTimer);
    if (on) collect(null, true);
  }

  function saveSample(name, sample) {
    const at = sample.at || Date.now() / 1000, time = clock(at);
    const previous = samples.get(name), ports = {};
    const device = lab.devices.find(d => d.name === name);
    for (const c of T.connections(lab, name)) {
      const row = sample.ports?.[T.portName(device, c.out)];
      if (!row) continue;
      ports[c.out] = row;
      const old = previous?.ports[c.out];
      if (old && portText(old) !== portText(row)) {
        log.unshift({ index: c.index, text: `${time} · ${name} ${c.out}　${portText(old)} → ${portText(row)}` });
        if (log.length > 30) log.pop();
      }
    }
    samples.set(name, { ...sample, ports, at, time, port: status.get(name).port });
  }

  async function collect(names = null, automatic = false) {
    if (!lab || pending) return;
    if (automatic && (document.hidden || document.querySelector('.modal:not(.hidden),dialog[open]') || window.NetworkPanel.busy?.())) {
      scheduleWatch();
      return;
    }
    const batch = { names: [] };
    pending = batch;
    clearTimeout(autoTimer);
    redraw();
    try {
      if (!names || automatic) {
        const fresh = await window.NetworkPanel.refresh();
        if (pending !== batch || !fresh || (automatic && !pressed('watchAll'))) return;
      }
      // A full-graph sample includes console devices even when a design has
      // an intentionally isolated node; linked endpoints are filtered below.
      const requested = new Set(names || lab.devices.map(d => d.name));
      batch.names = lab.devices.filter(d => requested.has(d.name) && !T.isEndpoint(d) && online(d.name)).map(d => d.name);
      if (!batch.names.length) { lastSample = '当前范围内没有在线控制台'; return; }
      const mapping = new Map(batch.names.map(n => [n, status.get(n).port]));
      redraw();
      const response = await window.enspJSON(`/api/lab/${encodeURIComponent(lab.id)}/interfaces`, { devices: batch.names });
      if (pending !== batch || (automatic && !pressed('watchAll'))) return;
      if (!response.ok) {
        lastSample = response.error || '采集失败';
        batch.names.forEach(name => samples.delete(name));
        setMonitor(true);
        return;
      }
      if (response.built_at !== state.built_at || batch.names.some(name => online(name) !== mapping.get(name))) {
        lastSample = '工程状态已变更，请刷新';
        return;
      }
      expireSamples();
      let count = 0;
      for (const name of batch.names) {
        const row = response.samples[name];
        if (row.ok) count++;
        saveSample(name, row);
      }
      expireSamples();
      lastSample = `${clock(Date.now() / 1000)} · 已采集 ${count}/${batch.names.length} 台`;
      if (count < batch.names.length) setMonitor(true);
    } finally {
      if (pending === batch) {
        pending = null;
        redraw();
        scheduleWatch();
      }
    }
  }

  function monitorSummary() {
    const counts = { up: 0, partial: 0, down: 0, blocked: 0, unknown: 0 };
    const issues = [];
    lab.links.forEach((link, index) => {
      const value = T.linkState(link, samples);
      counts[value]++;
      if (abnormal(value)) issues.push({ index, text: `${link.a} ${link.aPort} ↔ ${link.b} ${link.bPort} · ${stateName[value]}` });
    });
    const errors = [...samples].filter(([, row]) => row.error);
    $('networkMonitor').textContent = pressed('watchAll') ? '监测中' : '监测';
    $('sampleAll').disabled = !!pending || !state?.built || !state.total;
    $('watchAll').disabled = !pressed('watchAll') && (!state?.built || !state.total);
    $('clearSamples').disabled = !samples.size && !pending && !log.length;
    $('sampleStatus').textContent = pending ? `正在读取${pending.names.length ? ' ' + pending.names.length + ' 台设备' : '控制台状态'}…` :
      lastSample || (state?.built ? '只读取在线设备，读数保留 60 秒' : '搭建并启动设备后可采集接口');
    $('sampleCounts').replaceChildren();
    for (const [value, count] of Object.entries(counts)) {
      if (count) add('span', `${stateName[value]} ${count}`, 'link-state ' + value, $('sampleCounts'));
    }
    $('sampleChanges').hidden = !log.length && !issues.length && !errors.length;
    $('sampleChanges').querySelector('summary').textContent = `未转发或 DOWN ${issues.length} · 读取失败 ${errors.length} · 状态变化 ${log.length}`;
    $('sampleEvents').replaceChildren();
    for (const [name, row] of errors) action(`${name} · ${row.error}`, () => { pathMode(false); pick(name); }, $('sampleEvents'));
    for (const item of [...issues, ...log]) action(item.text,
      () => { pathMode(false); edge = item.index; redraw(); }, $('sampleEvents'));
  }

  function interfaceLabel(name, port, parent, withTime) {
    const sample = samples.get(name);
    if (sample?.error) return add('small', sample.error, 'issue', parent);
    if (!sample?.ok) return;
    const info = sample.ports[port];
    const time = withTime ? ' · ' + sample.time : '';
    if (!info) return add('small', `未读到该接口${time}`, '', parent);
    const up = info.phy === 'up' && info.protocol === 'up';
    const phy = info.phy === '*down' ? '管理关闭' : info.phy.toUpperCase();
    add('small', `物理 ${phy} · 协议 ${info.protocol.toUpperCase()}${time}`, up ? 'good' : 'issue', parent);
    if (info.stp) add('small', `CIST · ${info.role} ${info.stp}`, info.stp === 'FORWARDING' ? 'good' : 'caution', parent);
  }

  function stopPlayback() {
    clearTimeout(playTimer);
    playTimer = null;
    hopIndex = -1;
    routeKey = '';
  }

  function goHop(index, play = false) {
    clearTimeout(playTimer);
    playTimer = null;
    if (!route?.length) return;
    hopIndex = Math.max(0, Math.min(route.length - 1, index));
    if (play) playTimer = setTimeout(() => {
      if (hopIndex + 1 < route.length) goHop(hopIndex + 1, true);
      else goHop(hopIndex);
    }, 1550);
    showHop();
  }

  function showHop() {
    const hop = route?.[hopIndex];
    canvas.showHop(hop, !!playTimer);
    $('pathPlayback').classList.toggle('hidden', !route?.length);
    if (!route?.length) return;
    $('pathCurrent').textContent = hop ? `接线演示 ${hopIndex + 1}/${route.length} · ${hop.from} → ${hop.to} · ${stateName[T.linkState(lab.links[hop.index], samples)]}` :
      '按图演示 · 未发送数据包';
    $('pathPlay').textContent = playTimer ? '暂停' : hopIndex === route.length - 1 ? '重播' : hop ? '继续演示' : '逐跳演示';
    $('pathPrev').disabled = hopIndex <= 0;
    $('pathNext').disabled = hopIndex === route.length - 1;
    $('pathSample').disabled = !!pending || !route.some(h => online(h.from) || online(h.to));
    $('pathCompare').classList.toggle('hidden', !hop || !status.get(hop.from)?.port || !status.get(hop.to)?.port);
    $('pathCompare').onclick = () => { goHop(hopIndex); window.Studio.openTerminal(lab, hop.from, hop.to); };
    detail.querySelectorAll('.hop').forEach((item, i) => {
      item.classList.toggle('current', i === hopIndex);
      item.setAttribute('aria-pressed', String(i === hopIndex));
      if (i === hopIndex && pressed('networkExpand')) {
        const d = detail.getBoundingClientRect(), r = item.getBoundingClientRect();
        if (r.bottom > d.bottom) detail.scrollTop += r.bottom - d.bottom + 8;
        if (r.top < d.top) detail.scrollTop -= d.top - r.top + 8;
      }
    });
  }

  function describePath(hops) {
    if (!from.value || !to.value) {
      add('span', from.value ? `已选 ${from.value}，再点一台设备作为终点` : '依次点击图中的两台设备，或用上方列表选择起点和终点');
      return;
    }
    if (!hops) {
      const wifi = lab.devices.some(d => T.isWifi(d) && [from.value, to.value].includes(d.name));
      const filtered = pressed('pathAvoid') && T.pathBetween(lab, from.value, to.value);
      add('span', wifi ? '无线关联由 eNSP 管理。请在 AC 上核实实际接入的 AP，再从该 AP 查看有线路径。' :
        filtered ? '排除已测 DOWN 和生成树未转发的链路后，没有剩余路径。可关闭「避开已测异常」查看原接线。' : '这两台设备之间没有有线接线通路。');
      return;
    }
    if (!hops.length) { add('span', '起点和终点相同，请重新选择。'); return; }
    add('strong', `${from.value} → ${to.value} · ${hops.length} 条有线链路`);
    if (pressed('pathAvoid')) add('span', '已排除 DOWN 和 CIST 未转发的链路，未测链路仍可入选。');
    const log = add('div', '', 'network-hops');
    for (const [i, hop] of hops.entries()) {
      const value = T.linkState(lab.links[hop.index], samples);
      const row = add('button', '', 'hop', log);
      row.onclick = () => goHop(i);
      row.title = '查看第 ' + (i + 1) + ' 跳';
      add('span', i + 1, 'hop-num', row);
      add('b', hop.from, '', row);
      add('code', `${hop.out || '自动'} → ${hop.in || '自动'}`, '', row);
      add('b', hop.to, '', row);
      if (value !== 'unknown') add('small', stateName[value], 'link-state ' + value, row);
    }
  }

  function describeSelection() {
    const link = lab.links[edge];
    if (link) {
      add('strong', '有线链路');
      const left = action(`${link.a} · ${link.aPort || '自动'}`, () => pick(link.a));
      interfaceLabel(link.a, link.aPort, left, true);
      add('span', '↔');
      const right = action(`${link.b} · ${link.bPort || '自动'}`, () => pick(link.b));
      interfaceLabel(link.b, link.bPort, right, true);
      const names = [link.a, link.b].filter(name => status.get(name)?.port);
      if (names.length) {
        const btn = action(names.length === 2 ? '读取两端' : '读取接口', () => collect(names));
        btn.disabled = !!pending || !names.some(online);
        action(names.length === 2 ? '双屏对照' : '打开终端', () => window.Studio.openTerminal(lab, ...names));
      }
      action('取消选择', () => { edge = -1; redraw(); });
      return;
    }
    const d = lab.devices.find(item => item.name === selected);
    if (!d) {
      if (lastChecks.length) {
        const failed = lastChecks.filter(x => !x.pass);
        add('strong', `本次通过 ${lastChecks.length - failed.length} / ${lastChecks.length} 项`, failed.length ? 'issue' : 'good');
        for (const name of new Set(failed.map(x => x.dev))) action(`查看 ${name}`, () => pick(name));
      } else if (step?.focusDevices?.length) {
        add('span', '本步涉及');
        step.focusDevices.forEach(name => action(name, () => pick(name)));
      } else add('span', '点击设备查看邻居和接口，拖动画布平移');
      return;
    }
    const st = status.get(d.name);
    const sample = samples.get(d.name);
    const neighbors = T.connections(lab, selected);
    add('strong', d.name);
    add('span', d.model);
    if (T.isEndpoint(d)) {
      if (d.ip && d.ip !== '0.0.0.0') add('code', `${d.ip} / ${d.mask}　网关 ${d.gateway}`);
      else if (T.isWifi(d)) add('span', '在 eNSP 中关联 SSID 并获取地址');
      else add('span', '在 eNSP 中查看地址');
    } else if (st?.port) {
      add('span', `Console ${st.port} · ${st.up ? '已就绪' : '未就绪'}`, st.up ? 'good' : '');
      const btn = action('打开终端', () => window.Studio.openTerminal(lab, d.name));
      btn.disabled = !st.up;
      if (neighbors.length) {
        const sampleButton = action(pending?.names.includes(d.name) ? '读取中…' : '读取接口', () => collect([d.name]));
        sampleButton.title = '读取物理和协议状态，交换机同时读取 CIST 端口角色';
        sampleButton.disabled = !st.up || !!pending;
      }
    } else add('span', state?.ok === false ? '状态读取失败' : state ? '尚未搭建' : '正在读取状态');
    if (results.has(d.name)) {
      const checks = lastChecks.filter(r => r.dev === d.name);
      add('span', `本次通过 ${checks.filter(r => r.pass).length}/${checks.length} 项`, results.get(d.name) ? 'good' : 'issue');
    }
    action('定位到图中', () => { switchView(false); canvas.center(d); });
    action('取消选择', () => { selected = ''; redraw(); });
    if (sample?.error) add('span', sample.error, 'issue');
    if (sample?.ok) add('span', `接口采集于 ${sample.time}`);
    if (neighbors.length) {
      const links = add('div', '', 'network-hops');
      neighbors.forEach(c => {
        const btn = action(`${c.out || '自动'} → ${c.to} · ${c.in || '自动'}`, () => { edge = c.index; selected = ''; redraw(); }, links);
        interfaceLabel(d.name, c.out, btn, false);
      });
    }
  }

  function redraw() {
    if (!lab) return;
    const names = step?.focusDevices || [];
    const excluded = new Set();
    if (finding && pressed('pathAvoid')) lab.links.forEach((l, i) => {
      if (abnormal(T.linkState(l, samples))) excluded.add(i);
    });
    route = finding && from.value && to.value ? T.pathBetween(lab, from.value, to.value, excluded) : null;
    const key = route?.map(h => `${h.index}:${h.from}`).join('/') || '';
    if (routeKey !== key) { stopPlayback(); routeKey = key; detail.scrollTop = 0; }
    canvas.show(lab, { selected: finding ? from.value : selected, edge, status, results, samples,
      focus: finding ? [] : names, route, ports: pressed('mapPorts'), notes: pressed('mapNotes') });
    const mode = !state ? '读取中' : state.ok === false ? '状态不可用' : !state.built ? '未搭建' :
      state.total ? `控制台 ${state.up}/${state.total} 在线` : '无控制台';
    $('networkCount').textContent = `${lab.devices.length} 台设备 · ${lab.links.length} 条链路 · ${mode}`;
    const scroll = detail.scrollTop;
    detail.replaceChildren();
    if (finding) describePath(route);
    else describeSelection();
    detail.scrollTop = scroll;
    showHop();
    monitorSummary();
    for (const button of $('devices').children) {
      button.classList.toggle('current', button.dataset.name === selected);
      button.classList.toggle('relevant', names.includes(button.dataset.name));
    }
  }

  function showStatus(next) {
    if (!lab) return;
    if (state?.built && next?.ok && (!next.built || state.built_at !== next.built_at)) {
      clearSamples();
      watch(false);
    }
    state = next;
    status = new Map((state?.devices || []).map(row => [row.name, row]));
    for (const [name, sample] of samples) {
      const current = status.get(name);
      if (!current?.up || current.port !== sample.port || (sample.at && Date.now() - sample.at * 1000 > 60000)) samples.delete(name);
    }
    const list = $('devices');
    list.replaceChildren();
    for (const d of lab.devices) {
      const st = status.get(d.name);
      const item = add('button', '', 'dev' + (T.isEndpoint(d) ? ' gui' : st?.up ? ' up' : ''), list);
      item.dataset.name = d.name;
      add('i', '', 'd', item);
      add('b', d.name, '', item);
      const caption = T.isWifi(d) ? '无线终端' : T.isEndpoint(d) ? `${d.model} · 图形界面` :
        st?.port ? `Console ${st.port} · ${st.up ? '在线' : '未就绪'}` : d.model;
      add('small', caption, '', item);
      item.onclick = () => pick(d.name);
    }
    redraw();
  }

  function expand(on) {
    panel.classList.toggle('map-expanded', on);
    press('networkExpand', on);
    $('networkExpand').textContent = on ? '收起' : '展开';
    canvas.fit();
  }
  $('networkExpand').onclick = () => expand(!pressed('networkExpand'));
  $('networkMonitor').onclick = () => setMonitor($('monitorBar').classList.contains('hidden'));
  $('sampleAll').onclick = () => collect();
  $('watchAll').onclick = () => { watch(!pressed('watchAll')); monitorSummary(); };
  $('clearSamples').onclick = () => { watch(false); clearSamples(); redraw(); };
  $('pathPlay').onclick = () => {
    if (playTimer) return goHop(hopIndex);
    goHop(hopIndex < 0 || hopIndex === route.length - 1 ? 0 : hopIndex, true);
  };
  $('pathPrev').onclick = () => goHop(hopIndex - 1);
  $('pathNext').onclick = () => goHop(hopIndex + 1);
  $('pathSample').onclick = () => { setMonitor(true); collect(route.flatMap(h => [h.from, h.to])); };
  $('pathAvoid').onclick = () => { press('pathAvoid', !pressed('pathAvoid')); redraw(); };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearTimeout(autoTimer);
      if (playTimer) goHop(hopIndex);
    } else if (lab) { expireSamples(); redraw(); scheduleWatch(); }
  });
  $('mapIn').onclick = () => canvas.scale(1.25);
  $('mapOut').onclick = () => canvas.scale(.8);
  $('mapFit').onclick = () => canvas.fit();
  $('mapView').onclick = () => switchView(false);
  $('listView').onclick = () => switchView(true);
  $('mapPath').onclick = () => { pathMode(!finding); redraw(); };
  $('mapExport').onclick = () => canvas.download(lab.title);
  for (const id of ['mapNotes', 'mapPorts']) $(id).onclick = () => { press(id, !pressed(id)); redraw(); };
  from.onchange = to.onchange = redraw;
  $('pathSwap').onclick = () => { [from.value, to.value] = [to.value, from.value]; redraw(); };
  $('pathReset').onclick = () => { from.value = to.value = ''; redraw(); };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && pressed('networkExpand') && !document.querySelector('.modal:not(.hidden),dialog[open]')) expand(false);
  });

  window.NetworkPanel = {
    open(next) {
      setMonitor(false);
      clearSamples();
      if (!next && pressed('networkExpand')) expand(false);
      lab = next;
      panel.classList.toggle('hidden', !lab);
      step = null;
      state = null;
      results = new Map();
      lastChecks = [];
      pathMode(false);
      if (!lab) { $('devices').replaceChildren(); return; }
      panel.querySelector('.network-heading').dataset.title = lab.title;
      for (const field of [from, to]) {
        field.replaceChildren(new Option(field === from ? '选择起点' : '选择终点', ''),
          ...lab.devices.map(d => new Option(d.name, d.name)));
      }
      $('mapNotes').disabled = !lab.txttips?.length;
      press('mapNotes', lab.level === 'HCIE' && !!lab.txttips?.length);
      press('mapPorts', false);
      canvas.auto = true;
      showStatus(null);
    },
    status: showStatus,
    step(next) {
      step = next;
      if (finding) pathMode(false);
      selected = '';
      edge = -1;
      this.checks([]);
    },
    checks(items) {
      lastChecks = items;
      results = new Map();
      for (const item of items) results.set(item.dev, results.get(item.dev) !== false && !!item.pass);
      redraw();
    },
    redraw
  };
})();
