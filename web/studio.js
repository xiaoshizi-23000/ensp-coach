(function () {
  const $ = (selector, root) => (root || document).querySelector(selector);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const api = (path, body) => window.enspJSON(path, body);
  const T = window.Topology;

  function notify(message) {
    if (typeof window.toast === "function") window.toast(message);
    else {
      const node = $("#toast");
      if (!node) return;
      node.textContent = message;
      node.classList.add("on");
      setTimeout(() => node.classList.remove("on"), 2600);
    }
  }

  function closeModal(id) {
    const modal = $("#" + id);
    if (modal) modal.classList.add("hidden");
  }

  function openModal(id) {
    const modal = $("#" + id);
    if (modal) modal.classList.remove("hidden");
    return modal;
  }

  function modal(id, html) {
    const box = el("div", "modal hidden");
    box.id = id;
    box.innerHTML = html;
    document.body.appendChild(box);
    box.addEventListener("click", (event) => {
      if (event.target === box) box.querySelector("[data-close]").click();
    });
    box.querySelectorAll("[data-close]").forEach((button) => {
      button.onclick = () => box.classList.add("hidden");
    });
    return box;
  }

  function fmtTime(seconds) {
    if (!seconds) return "-";
    return new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });
  }

  function announce(lab) {
    window.dispatchEvent(new CustomEvent("studio:labs-changed", { detail: { select: lab && lab.id } }));
  }

  // ---------------------------------------------------------------------
  // Topology editor
  // ---------------------------------------------------------------------
  const topo = {
    modal: null, models: null, modelsPromise: null,
    devices: [], links: [], txttips: [], selected: -1, linkFrom: null, linking: false,
    title: "", subtitle: "", copyOnly: true, existingId: "", busy: false,
    canvas: null, maxDevices: 32, maxLinks: 64, selectedLink: -1,
    history: [], cursor: -1, revision: 0, timer: null, initial: '', loadSeq: 0
  };

  function loadModels() {
    if (topo.models) return Promise.resolve(topo.models);
    if (!topo.modelsPromise) {
      topo.modelsPromise = api("/api/topology/capabilities").then((result) => {
        if (!result.ok) throw new Error(result.error || "读取设备型号失败");
        topo.models = result.models || [];
        topo.maxDevices = result.maxDevices || 32;
        topo.maxLinks = result.maxLinks || 64;
        return topo.models;
      }).catch((err) => {
        topo.modelsPromise = null;
        throw err;
      });
    }
    return topo.modelsPromise;
  }

  function modelInfo(model) {
    return (topo.models || []).find((item) => item.model === model) || {};
  }

  function defaultName(model) {
    const prefix = ({ PC: "PC", Server: "Server", STA: "STA", Cellphone: "Cellphone",
      AC6005: "AC", AP6050: "AP", S5700: "SW", S3700: "SW" })[model] || "R";
    const used = new Set(topo.devices.map((item) => item.name));
    for (let index = 1; index < 100; index += 1) {
      const name = prefix + index;
      if (!used.has(name)) return name;
    }
    return prefix + Date.now();
  }

  function ensureTopoModal() {
    if (topo.modal) return topo.modal;
    topo.modal = modal("topoModal", `
      <div class="modal-box studio-box topo-box">
        <div class="studio-head">
          <div class="studio-title">
            <h3>拓扑设计</h3>
            <p>拖动设备调整位置，点击连线选择两端的接口。</p>
          </div>
          <div class="studio-head-actions">
            <button id="topoUndo" class="btn ghost" title="Ctrl+Z">撤销</button>
            <button id="topoRedo" class="btn ghost" title="Ctrl+Shift+Z">重做</button>
            <button id="topoNew" class="btn ghost">新建设计</button>
            <button class="x" aria-label="关闭拓扑设计" data-close>×</button>
          </div>
        </div>
        <div class="topo-meta">
          <label>实验名<input id="topoTitle" maxlength="40" placeholder="例如：三交换机 VLAN 实验"></label>
          <label>说明<input id="topoSubtitle" maxlength="120" placeholder="一句话说明这张拓扑"></label>
        </div>
        <div class="topo-layout">
          <aside class="topo-panel topo-palette">
            <div class="studio-label">设备库</div>
            <input id="topoSearch" type="search" placeholder="搜索型号或类型" aria-label="搜索设备型号">
            <div id="topoModels" class="topo-models"></div>
            <p class="studio-note">点击或拖入画布添加设备。按住 Alt 拖动可临时关闭吸附。</p>
          </aside>
          <div class="topo-stage-wrap">
            <div class="topo-toolbar">
              <button id="topoLinkMode" class="net-tool">添加连线</button>
              <button id="topoArrange" class="net-tool">自动布局</button>
              <button id="topoSnap" class="net-tool" aria-pressed="true">吸附</button>
              <button id="topoPorts" class="net-tool" aria-pressed="false">端口</button>
              <button id="topoDownload" class="net-tool">导出 SVG</button>
              <span class="network-space"></span>
              <button id="topoZoomOut" class="net-tool" aria-label="缩小设计图">−</button>
              <button id="topoFit" class="net-tool">适应</button>
              <button id="topoZoomIn" class="net-tool" aria-label="放大设计图">＋</button>
            </div>
            <div id="topoStage" class="network-canvas"></div>
            <div class="topo-foot">
              <span id="topoCount"></span><span id="topoModeHint"></span>
            </div>
          </div>
          <aside class="topo-panel topo-inspector">
            <div id="topoFindings" aria-live="polite"></div>
            <div class="studio-label">选中项</div>
            <div id="topoInspector" class="topo-inspector-body"></div>
            <div class="studio-label">链路</div>
            <div id="topoLinks" class="topo-link-list"></div>
          </aside>
        </div>
        <div id="topoError" class="studio-error hidden" role="alert"></div>
        <div class="studio-actions">
          <span id="topoSaveNote" class="studio-dim"></span>
          <button id="topoSave" class="btn primary">保存沙箱</button>
        </div>
      </div>`);
    const stage = $("#topoStage");
    topo.canvas = new T.Canvas(stage, {
      edit: true, node: chooseTopoNode, edge: selectLink, clear: () => selectDevice(-1),
      moved: index => { selectDevice(index); commitDesign(); },
      snap: () => activeTool('topoSnap'),
      zoom: n => { $("#topoFit").textContent = `适应 · ${n}%`; }
    });
    stage.ondragover = e => e.preventDefault();
    stage.ondrop = e => {
      e.preventDefault();
      const model = modelInfo(e.dataTransfer.getData('application/x-coach-model'));
      if (!model.model) return;
      const rect = stage.getBoundingClientRect(), c = topo.canvas;
      addDevice(model, (e.clientX - rect.left - c.dx) / c.zoom - 58, (e.clientY - rect.top - c.dy) / c.zoom - 34);
    };
    $("#topoNew").onclick = () => {
      if (canCloseDesign()) resetTopology(null, true);
    };
    $("[data-close]", topo.modal).onclick = () => {
      if (!canCloseDesign()) return;
      clearTimeout(topo.timer);
      topo.revision++;
      closeModal(topo.modal.id);
    };
    $("#topoLinkMode").onclick = () => {
      topo.linking = !topo.linking;
      topo.linkFrom = null;
      renderTopology();
    };
    $("#topoSearch").oninput = renderTopoPalette;
    $("#topoZoomIn").onclick = () => topo.canvas.scale(1.25);
    $("#topoZoomOut").onclick = () => topo.canvas.scale(.8);
    $("#topoFit").onclick = () => topo.canvas.fit();
    $("#topoDownload").onclick = () => topo.canvas.download($("#topoTitle").value);
    $("#topoArrange").onclick = () => inspectDesign(true);
    for (const id of ['topoSnap', 'topoPorts']) $('#' + id).onclick = () => {
      $('#' + id).setAttribute('aria-pressed', String(!activeTool(id)));
      paintDesign();
    };
    $("#topoUndo").onclick = () => travel(-1);
    $("#topoRedo").onclick = () => travel(1);
    for (const id of ['topoTitle', 'topoSubtitle']) $('#' + id).onchange = commitDesign;
    document.addEventListener('keydown', e => {
      if (topo.modal.classList.contains('hidden') || topo.busy || e.isComposing) return;
      if (e.key === 'Escape') {
        if (topo.linking) selectDevice(topo.selected);
        else $('[data-close]', topo.modal).click();
        return;
      }
      if (e.target.matches('input,textarea,select')) return;
      const key = e.key.toLowerCase();
      if ((e.ctrlKey || e.metaKey) && ['z', 'y'].includes(key)) {
        e.preventDefault();
        travel(e.shiftKey || key === 'y' ? 1 : -1);
      } else if (e.key === 'Delete') {
        e.preventDefault();
        $('#topoInspector .studio-danger')?.click();
      }
    });
    $("#topoSave", topo.modal).onclick = saveTopology;
    return topo.modal;
  }

  function resetTopology(lab, blank) {
    topo.devices = blank ? [] : structuredClone(lab.devices || []);
    topo.links = blank ? [] : structuredClone(lab.links || []);
    topo.txttips = blank ? [] : structuredClone(lab.txttips || []);
    topo.devices.forEach((device, i) => {
      device.x ??= 100 + 190 * (i % 5);
      device.y ??= 80 + 135 * Math.floor(i / 5);
    });
    topo.selected = topo.devices.length ? 0 : -1;
    topo.selectedLink = -1;
    topo.linkFrom = null;
    topo.linking = false;
    topo.existingId = lab && !blank ? lab.id : "";
    topo.copyOnly = !(lab && !blank && lab.sandbox && lab.source === "user");
    topo.title = lab && !blank ? (topo.copyOnly ? `${lab.title} · 副本` : lab.title) : "未命名拓扑";
    topo.subtitle = lab && !blank ? (lab.subtitle || "") : "自定义拓扑沙箱";
    $("#topoTitle", topo.modal).value = topo.title;
    $("#topoSubtitle", topo.modal).value = topo.subtitle;
    $("#topoSearch").value = '';
    $("#topoSave", topo.modal).textContent = topo.copyOnly ? "另存为沙箱" : "保存沙箱";
    $("#topoSaveNote", topo.modal).textContent = topo.copyOnly
      ? "内置/模板实验不会原地修改，会另存一个自定义沙箱。"
      : "只更改布局或标题可保留控制台映射。更改接线、设备或地址后需重新搭建。";
    $("#topoError", topo.modal).classList.add("hidden");
    topo.initial = designJSON();
    topo.history = [topo.initial];
    topo.cursor = 0;
    topo.canvas.auto = true;
    renderTopoPalette();
    renderTopology();
    scheduleInspection();
  }

  async function openTopology(lab) {
    const seq = ++topo.loadSeq;
    try {
      await loadModels();
    } catch (err) {
      return notify(err.message || "读取设备型号失败");
    }
    if (seq !== topo.loadSeq || topo.busy) return;
    ensureTopoModal();
    openModal(topo.modal.id);
    resetTopology(lab, !lab);
    $("#topoFit").focus();
  }

  function activeTool(id) { return $('#' + id).getAttribute('aria-pressed') === 'true'; }

  function designJSON() {
    return JSON.stringify({ devices: topo.devices, links: topo.links, txttips: topo.txttips,
      title: $('#topoTitle').value, subtitle: $('#topoSubtitle').value });
  }

  function canCloseDesign() {
    return !topo.busy && (topo.initial === designJSON() || confirm('放弃本次还未保存的设计？'));
  }

  function historyButtons() {
    $('#topoUndo').disabled = topo.cursor <= 0;
    $('#topoRedo').disabled = topo.cursor >= topo.history.length - 1;
  }

  function commitDesign() {
    const entry = designJSON();
    if (topo.history[topo.cursor] === entry) return;
    topo.history.splice(topo.cursor + 1);
    topo.history.push(entry);
    if (topo.history.length > 61) topo.history.shift();
    topo.cursor = topo.history.length - 1;
    historyButtons();
    scheduleInspection();
  }

  function travel(direction) {
    if (topo.busy || topo.canvas.drag) return;
    const saved = topo.history[topo.cursor + direction];
    if (!saved) return;
    topo.cursor += direction;
    const data = JSON.parse(saved);
    $('#topoTitle').value = data.title;
    $('#topoSubtitle').value = data.subtitle;
    Object.assign(topo, data);
    selectDevice(-1);
    topo.canvas.fit();
    scheduleInspection();
  }

  function scheduleInspection() {
    clearTimeout(topo.timer);
    topo.revision++;
    $('#topoError').classList.add('hidden');
    $('#topoFindings').textContent = topo.devices.length ? '正在检查接线…' : '从设备库添加第一台设备';
    $('#topoSave').disabled = !topo.devices.length;
    if (topo.devices.length) topo.timer = setTimeout(() => inspectDesign(false), 160);
  }

  async function inspectDesign(arrange) {
    if (!topo.devices.length || topo.busy) return;
    if (topo.canvas.drag) return scheduleInspection();
    clearTimeout(topo.timer);
    const seq = ++topo.revision;
    const before = designJSON();
    const r = await api('/api/topology/validate', { devices: topo.devices, links: topo.links, arrange });
    if (seq !== topo.revision || topo.busy) return;
    if (topo.canvas.drag || before !== designJSON()) return scheduleInspection();
    const box = $('#topoFindings');
    box.replaceChildren();
    if (!r.ok) {
      const message = r.errors?.join('；') || r.error || '接线检查暂不可用';
      box.append(el('div', 'issue', message));
      $('#topoSave').disabled = !!r.errors?.length;
      return;
    }
    $('#topoSave').disabled = false;
    if (arrange) {
      r.devices.forEach((p, i) => Object.assign(topo.devices[i], { x: p.x, y: p.y }));
      topo.canvas.auto = true;
      commitDesign();
      renderTopology();
    }
    const { ports, spare_ports: spare } = r.summary;
    box.append(el('b', r.warnings.length ? 'caution' : 'good', r.warnings.length ? `${r.warnings.length} 条设计提示` : '接线检查通过'),
      el('small', '', `有线接口已用 ${ports} · 空闲 ${spare}`));
    for (const warning of r.warnings) {
      const target = topo.devices.findIndex(d => warning.devices.includes(d.name));
      const item = el(target >= 0 ? 'button' : 'div', 'topo-warning', warning.message);
      if (target >= 0) item.onclick = () => { selectDevice(target); topo.canvas.center(topo.devices[target]); };
      box.append(item);
    }
  }

  function paintDesign() {
    topo.canvas.show(topo, { selected: topo.devices[topo.selected]?.name, edge: topo.selectedLink,
      ports: activeTool('topoPorts') });
  }

  function renderTopology() {
    paintDesign();
    renderTopoInspector();
    renderTopoLinks();
    historyButtons();
    $('#topoLinkMode').setAttribute('aria-pressed', String(topo.linking));
    $('#topoLinkMode').textContent = topo.linking ? '取消连线' : '添加连线';
    $('#topoModeHint').textContent = !topo.linking ? '拖动空白平移 · 滚轮缩放' :
      topo.linkFrom == null ? '请点选第一台设备' : `从 ${topo.devices[topo.linkFrom].name} 连到哪台设备？`;
    $('#topoCount').textContent = `${topo.devices.length}/${topo.maxDevices} 台设备 · ${topo.links.length}/${topo.maxLinks} 条链路`;
  }

  function addDevice(item, x, y) {
    if (topo.devices.length >= topo.maxDevices) return notify(`最多添加 ${topo.maxDevices} 台设备`);
    const model = item.model;
    if (x == null) {
      for (let i = 0; i < 200; i++) {
        x = 90 + i % 6 * 192;
        y = 80 + Math.floor(i / 6) * 122;
        if (!topo.devices.some(d => Math.abs(d.x - x) < 123 && Math.abs(d.y - y) < 76)) break;
      }
    }
    const snap = activeTool('topoSnap') ? 10 : 1;
    const position = v => Math.max(0, Math.min(3000, Math.round(v / snap) * snap));
    const d = { name: defaultName(model), model, x: position(x), y: position(y) };
    setEndpointDefaults(d, item);
    topo.devices.push(d);
    selectDevice(topo.devices.length - 1);
    topo.canvas.fit();
    commitDesign();
  }

  function setEndpointDefaults(d, item) {
    if (!item.endpoint) return;
    let host = 10;
    while (topo.devices.some(device => device.ip === `192.168.10.${host}`)) host++;
    d.ip = item.wireless ? '0.0.0.0' : `192.168.10.${host}`;
    d.mask = item.wireless ? '0.0.0.0' : '255.255.255.0';
    d.gateway = item.wireless ? '0.0.0.0' : '192.168.10.1';
  }

  function renderTopoPalette() {
    const box = $("#topoModels", topo.modal);
    box.innerHTML = "";
    const query = $('#topoSearch').value.trim().toLowerCase();
    (topo.models || []).filter(item => item.label.toLowerCase().includes(query)).forEach((item) => {
      const button = el("button", "topo-model");
      button.append(T.icon(item.model, 20), el('b', '', item.label));
      button.draggable = true;
      button.ondragstart = e => e.dataTransfer.setData('application/x-coach-model', item.model);
      button.onclick = () => addDevice(item);
      box.appendChild(button);
    });
    if (!box.childElementCount) box.append(el('span', 'studio-empty', '没有匹配的型号'));
  }

  function selectDevice(index) {
    Object.assign(topo, { selected: index, selectedLink: -1, linkFrom: null, linking: false });
    renderTopology();
    $('.topo-inspector', topo.modal).scrollTop = 0;
  }

  function selectLink(index) {
    Object.assign(topo, { selected: -1, selectedLink: index, linkFrom: null, linking: false });
    renderTopology();
    $('.topo-inspector', topo.modal).scrollTop = 0;
  }

  function portChoices(device, skip = -1) {
    const ports = modelInfo(device.model).ports || [];
    const used = T.connections(topo, device.name).filter(c => c.index !== skip).map(c => T.portName(device, c.out));
    return ports.filter(port => !used.includes(port));
  }

  function chooseTopoNode(index) {
    if (!topo.linking) return selectDevice(index);
    if (topo.links.length >= topo.maxLinks) return notify(`最多添加 ${topo.maxLinks} 条链路`);
    const device = topo.devices[index];
    if (T.isWifi(device)) return notify('无线终端请在 eNSP 中关联 SSID');
    if (!portChoices(device).length) return notify(`${device.name} 已无空闲有线接口`);
    if (topo.linkFrom == null) {
      topo.linkFrom = index;
      topo.selected = index;
      topo.selectedLink = -1;
      renderTopology();
      return;
    }
    if (topo.linkFrom === index) {
      topo.linkFrom = null;
      renderTopology();
      return;
    }
    const a = topo.devices[topo.linkFrom];
    const b = topo.devices[index];
    const aPort = portChoices(a)[0], bPort = portChoices(b)[0];
    if (!aPort || !bPort) return notify('没有空闲接口');
    topo.links.push({ a: a.name, aPort, b: b.name, bPort });
    selectLink(topo.links.length - 1);
    commitDesign();
  }

  function removeLink(index) {
    topo.links.splice(index, 1);
    selectDevice(-1);
    commitDesign();
  }

  function inspectLink(box, link) {
    for (const side of ['a', 'b']) {
      const d = topo.devices.find(item => item.name === link[side]);
      if (!d) continue;
      const field = side + 'Port', options = portChoices(d, topo.selectedLink);
      const label = el('label', '', d.name + ' 的接口');
      const select = el('select');
      const current = T.portName(d, link[field]);
      if (current && !options.includes(current)) options.unshift(current);
      for (const port of options) select.add(new Option(port, port));
      select.value = current;
      select.onchange = () => { link[field] = select.value; renderTopology(); commitDesign(); };
      label.append(select);
      box.append(label);
    }
    const remove = el('button', 'btn ghost studio-danger', '删除链路');
    remove.onclick = () => removeLink(topo.selectedLink);
    box.append(remove);
  }

  function renderTopoInspector() {
    const box = $("#topoInspector", topo.modal);
    box.innerHTML = "";
    if (topo.links[topo.selectedLink]) return inspectLink(box, topo.links[topo.selectedLink]);
    const device = topo.devices[topo.selected];
    if (!device) {
      box.appendChild(el("p", "studio-empty", "选择设备后在这里编辑名称、型号和终端地址。"));
      return;
    }
    const nameLabel = el("label", null, "设备名");
    const name = el("input");
    name.maxLength = 16;
    name.value = device.name;
    name.onchange = () => {
      const value = name.value.trim();
      if (!/^[A-Za-z][A-Za-z0-9_-]{0,15}$/.test(value)) {
        name.value = device.name;
        return notify("设备名必须以字母开头，只含字母数字_-");
      }
      const old = device.name;
      if (topo.devices.some((item, index) => index !== topo.selected && item.name === value)) {
        name.value = device.name;
        return notify("设备名重复");
      }
      topo.links.forEach((link) => {
        if (link.a === old) link.a = value;
        if (link.b === old) link.b = value;
      });
      name.value = device.name = value;
      paintDesign();
      renderTopoLinks();
      commitDesign();
    };
    nameLabel.appendChild(name);
    box.appendChild(nameLabel);

    const modelLabel = el("label", null, "型号");
    const model = el("select");
    (topo.models || []).forEach((item) => {
      const option = el("option", null, item.label);
      option.value = item.model;
      option.selected = item.model === device.model;
      model.appendChild(option);
    });
    model.onchange = () => {
      const info = modelInfo(model.value);
      const incompatible = new Set(T.connections(topo, device.name)
        .filter(c => !info.ports.includes(T.portName(device, c.out))).map(c => c.index));
      if (incompatible.size) {
        if (!confirm(`新型号缺少所需接口，将删除 ${incompatible.size} 条链路，继续？`)) {
          model.value = device.model;
          return;
        }
        topo.links = topo.links.filter((_, i) => !incompatible.has(i));
      }
      const old = modelInfo(device.model);
      device.model = model.value;
      if (old.model === 'AP6050') { delete device.serial; delete device.mac; }
      if (!info.endpoint || !old.endpoint || info.wireless !== old.wireless) {
        for (const key of ['ip', 'mask', 'gateway']) delete device[key];
        setEndpointDefaults(device, info);
      }
      selectDevice(topo.selected);
      commitDesign();
    };
    modelLabel.appendChild(model);
    box.appendChild(modelLabel);

    const fields = T.isEndpoint(device) ? [['ip', 'IP 地址'], ['mask', '子网掩码'], ['gateway', '默认网关']]
      : device.model === 'AP6050' ? [['mac', 'AP MAC 地址'], ['serial', 'AP 序列号']] : [];
    for (const [key, label] of fields) {
      const wrapper = el('label', '', label), input = el('input');
      input.value = device[key] || '';
      input.maxLength = key === 'serial' ? 32 : key === 'mac' ? 17 : 15;
      input.oninput = () => {
        device[key] = input.value.trim();
        if (key === 'ip') paintDesign();
        scheduleInspection();
      };
      input.onchange = commitDesign;
      wrapper.append(input);
      box.append(wrapper);
    }
    if (modelInfo(device.model).ports.length) {
      const free = portChoices(device).length, total = modelInfo(device.model).ports.length;
      box.append(el('small', 'studio-dim', `有线接口已用 ${total - free}/${total} · 空闲 ${free}`));
    }
    if (modelInfo(device.model).wireless) {
      box.appendChild(el("p", "studio-note", "在 eNSP 的无线终端窗口选择 SSID 并获取 DHCP 地址。"));
    }
    const remove = el("button", "btn ghost studio-danger", "删除设备");
    remove.onclick = () => {
      const current = topo.devices[topo.selected];
      topo.links = topo.links.filter((link) => link.a !== current.name && link.b !== current.name);
      topo.devices.splice(topo.selected, 1);
      selectDevice(-1);
      commitDesign();
    };
    box.appendChild(remove);
  }

  function renderTopoLinks() {
    const box = $("#topoLinks", topo.modal);
    box.innerHTML = "";
    if (!topo.links.length) {
      box.appendChild(el("p", "studio-empty", "还没有链路。"));
      return;
    }
    topo.links.forEach((link, index) => {
      const row = el("div", "topo-link-row");
      const text = el('button', 'topo-link');
      text.setAttribute('aria-pressed', String(topo.selectedLink === index));
      text.onclick = () => selectLink(index);
      text.appendChild(el("b", null, `${link.a} ↔ ${link.b}`));
      text.appendChild(el("small", null, `${link.aPort || "自动"} / ${link.bPort || "自动"}`));
      const remove = el("button", "topo-remove", "×");
      remove.title = `删除 ${link.a} 到 ${link.b} 的链路`;
      remove.setAttribute('aria-label', remove.title);
      remove.onclick = () => removeLink(index);
      row.appendChild(text);
      row.appendChild(remove);
      box.appendChild(row);
    });
  }

  async function saveTopology() {
    if (topo.busy || topo.canvas.drag) return;
    const error = $("#topoError", topo.modal);
    error.classList.add("hidden");
    const title = ($("#topoTitle", topo.modal).value || "").trim();
    const subtitle = ($("#topoSubtitle", topo.modal).value || "").trim();
    const payload = {
      title, subtitle,
      devices: topo.devices,
      links: topo.links,
      txttips: topo.txttips
    };
    if (!topo.copyOnly && topo.existingId) payload.id = topo.existingId;
    clearTimeout(topo.timer);
    topo.revision++;
    const button = $('#topoSave'), caption = button.textContent;
    topo.modal.inert = topo.busy = true;
    button.textContent = '保存中…';
    let result;
    try {
      result = await api('/api/topology/save', payload);
    } finally {
      topo.modal.inert = topo.busy = false;
      button.textContent = caption;
    }
    if (!result.ok) {
      scheduleInspection();
      error.textContent = result.error || "保存失败";
      error.classList.remove("hidden");
      return;
    }
    closeModal(topo.modal.id);
    notify(result.sameTopology && result.mappingRetained ? '已保存，保留原有控制台映射' : '沙箱已保存，点「一键搭建」生成 eNSP 工程');
    announce(result.lab);
  }

  // ---------------------------------------------------------------------
  // Web terminal
  // ---------------------------------------------------------------------
  const terminal = { modal: null, lab: null, active: null, tabs: new Map(), panes: [], generation: 0 };

  function ensureTerminalModal() {
    if (terminal.modal) return terminal.modal;
    terminal.modal = modal("terminalModal", `
      <div class="modal-box studio-box terminal-box" role="dialog" aria-modal="true" aria-label="Web 终端">
        <div class="studio-head">
          <div class="studio-title">
            <h3>Web 终端</h3>
            <p id="termCaption"></p>
          </div>
          <div class="studio-head-actions">
            <span id="termCount" class="studio-dim"></span>
            <div class="map-switch" id="termLayout" role="group" aria-label="终端布局">
              <button data-count="1" aria-pressed="true">单屏</button>
              <button data-count="2" aria-pressed="false">双屏</button>
              <button data-count="4" aria-pressed="false">四屏</button>
            </div>
            <button class="x" aria-label="关闭全部终端" data-close>×</button>
          </div>
        </div>
        <div id="termDevices" class="term-devices"></div>
        <div id="termScreens" data-count="1"></div>
        <p class="studio-note">点击窗格后，从上方选择要显示的设备。切换布局保留会话，关闭窗口断开全部连接。↑↓ 历史 · Ctrl+L 清屏</p>
      </div>`);
    for (const button of $('#termLayout').children) {
      button.onclick = () => arrangeTerminals(Number(button.dataset.count));
    }
    terminal.modal.querySelector('[data-close]').onclick = closeTerminal;
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && !e.isComposing && terminal.lab) closeTerminal();
    });
    window.addEventListener('pagehide', closeTerminal);
    return terminal.modal;
  }

  function createTerminal({ name, up, port }) {
    const button = el('button', 'term-device', name), pane = el('section', 'term-pane');
    pane.innerHTML = `
      <div class="term-head">
        <b></b><small></small><span class="term-state" role="status"></span>
        <button class="term-clear" title="Ctrl+L">清屏</button>
        <button class="term-reconnect">重连</button>
      </div>
      <pre class="term-out" tabindex="0"></pre>
      <div class="term-composer">
        <span class="term-prompt"></span>
        <input autocomplete="off" spellcheck="false" placeholder="输入命令，Enter 执行">
        <button class="btn primary term-send">执行</button>
      </div>`;
    const screen = $('.term-out', pane), input = $('input', pane);
    const tab = { name, up, button, pane, screen, input, history: [], index: 0, draft: '', follow: true,
      send: $('.term-send', pane), reconnect: $('.term-reconnect', pane), stateLabel: $('.term-state', pane),
      socket: null, connecting: false, ready: false, pending: false, seq: 0, started: false };
    terminal.tabs.set(name, tab);
    button.dataset.device = pane.dataset.device = name;
    button.title = `Console ${port}`;
    button.onclick = () => activateTerminal(tab, true);
    pane.hidden = true;
    pane.setAttribute('aria-label', name + ' 控制台');
    $('.term-head b', pane).textContent = name;
    $('.term-head small', pane).textContent = `Console ${port}`;
    $('.term-prompt', pane).textContent = `${name} >`;
    screen.setAttribute('aria-label', name + ' 终端输出');
    input.setAttribute('aria-label', name + ' 设备命令');
    for (const event of ['pointerdown', 'focusin']) pane.addEventListener(event, () => activateTerminal(tab));
    tab.send.onclick = () => sendTerminalCommand(tab);
    $('.term-clear', pane).onclick = () => { screen.replaceChildren(); input.focus(); };
    tab.reconnect.onclick = () => {
      if (tab.socket || tab.connecting) {
        disconnect(tab);
        terminalState(tab, '已断开', true);
      } else connectTerminal(tab);
    };
    input.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === "Enter") {
        event.preventDefault();
        sendTerminalCommand(tab);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (tab.index === tab.history.length) tab.draft = input.value;
        tab.index = Math.max(0, tab.index - 1);
        input.value = tab.history[tab.index] ?? tab.draft;
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        if (tab.index === tab.history.length) return;
        tab.index = Math.min(tab.history.length, tab.index + 1);
        input.value = tab.history[tab.index] ?? tab.draft;
      } else if (event.key.toLowerCase() === "l" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        tab.screen.replaceChildren();
      }
    });
    $('#termDevices').append(button);
    $('#termScreens').append(pane);
    terminalState(tab, up ? '可连接' : '未就绪', !up);
    if (!up) terminalAppend(tab, `${name} 的控制台尚未就绪。请在 eNSP 中启动设备后点「重连」。`, 'term-system');
  }

  function terminalAppend(tab, text, cls) {
    const out = tab.screen;
    const follow = out.scrollHeight - out.clientHeight - out.scrollTop < 36;
    const span = el("span", cls || "");
    span.textContent = text.endsWith("\n") ? text : text + "\n";
    out.appendChild(span);
    while (out.childElementCount > 1 && (out.childElementCount > 500 || out.textContent.length > 600000)) {
      out.firstChild.remove();
    }
    if (follow && !tab.pane.hidden) out.scrollTop = out.scrollHeight;
  }

  function terminalState(tab, text, bad = false) {
    tab.button.classList.toggle('up', tab.ready);
    tab.button.textContent = tab.name + (tab.pending ? ' · 执行中' : bad ? ' · ' + text : '');
    tab.stateLabel.textContent = text;
    tab.stateLabel.classList.toggle('bad', bad);
    tab.stateLabel.classList.toggle('waiting', !bad && (!tab.ready || tab.pending));
    tab.input.disabled = !tab.ready;
    tab.send.disabled = !tab.ready || tab.pending;
    tab.reconnect.textContent = tab.socket || tab.connecting ? '断开' : '重连';
    tab.reconnect.disabled = tab.pending;
    const ready = [...terminal.tabs.values()].filter(item => item.ready).length;
    $('#termCount').textContent = `已连接 ${ready} / 8`;
  }

  function displayTerminals(panes, active) {
    for (const tab of terminal.panes) {
      const out = tab.screen;
      tab.scroll = out.scrollTop;
      tab.follow = out.scrollHeight - out.clientHeight - out.scrollTop < 36;
    }
    terminal.panes = panes;
    $('#termScreens').dataset.count = String(panes.length);
    for (const button of $('#termLayout').children) {
      const count = Number(button.dataset.count);
      button.disabled = count > terminal.tabs.size;
      button.setAttribute('aria-pressed', String(count === panes.length));
    }
    for (const tab of terminal.tabs.values()) {
      const index = panes.indexOf(tab);
      tab.pane.hidden = index < 0;
      tab.pane.style.order = index;
      tab.button.classList.toggle('visible', index >= 0);
      tab.button.dataset.slot = index < 0 ? '' : String(index + 1);
    }
    for (const tab of panes) {
      tab.screen.scrollTop = tab.follow ? tab.screen.scrollHeight : tab.scroll;
      if (!tab.started && tab.up) connectTerminal(tab);
    }
    activateTerminal(active, true);
  }

  function arrangeTerminals(count) {
    const active = terminal.active;
    if (!active || count > terminal.tabs.size || terminal.panes.length === count) return;
    const tabs = [...terminal.tabs.values()];
    const choices = new Set([...terminal.panes, ...tabs.filter(t => t.ready), ...tabs.filter(t => t.up), ...tabs]);
    const panes = [...choices].slice(0, count);
    if (!panes.includes(active)) panes[count - 1] = active;
    displayTerminals(panes, active);
  }

  function activateTerminal(tab, focus = false) {
    if (!terminal.panes.includes(tab)) {
      const panes = terminal.panes.map(t => t === terminal.active ? tab : t);
      return displayTerminals(panes, tab);
    }
    if (terminal.active === tab && !focus) return;
    const old = terminal.active;
    old?.button.classList.remove('on');
    old?.pane.classList.remove('active');
    terminal.active = tab;
    tab.button.classList.add('on');
    tab.pane.classList.add('active');
    if (focus) {
      tab.pane.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      (tab.ready ? tab.input : tab.screen).focus({ preventScroll: true });
    }
  }

  async function openTerminal(lab, preferredDevice, otherDevice) {
    if (!lab) return notify("先选一个实验");
    ensureTerminalModal();
    closeTerminal();
    const generation = terminal.generation;
    terminal.lab = lab;
    $('#termCaption').textContent = lab.title;
    $('#termCount').textContent = '读取状态…';
    for (const button of $('#termLayout').children) button.disabled = true;
    openModal(terminal.modal.id);
    $('[data-close]', terminal.modal).focus();
    const status = await api(`/api/lab/${encodeURIComponent(lab.id)}/status`);
    if (generation !== terminal.generation) return;
    const devices = (status.devices || []).filter(item => item.port && lab.devices.some(d => d.name === item.name && !T.isEndpoint(d)));
    if (!devices.length) {
      $('#termCount').textContent = '未连接';
      const reason = status.error || (status.built ? '这张拓扑没有命令行设备，请在 eNSP 界面操作终端。' : '请先一键搭建并在 eNSP 中启动设备。');
      const retry = el('button', 'net-tool', '刷新');
      retry.onclick = () => openTerminal(lab, preferredDevice, otherDevice);
      $('#termDevices').append(retry);
      $('#termScreens').append(el('p', 'studio-empty', reason));
      return;
    }
    devices.forEach(createTerminal);
    const first = terminal.tabs.get(preferredDevice) || terminal.tabs.get((devices.find(d => d.up) || devices[0]).name);
    const second = terminal.tabs.get(otherDevice);
    displayTerminals(second && second !== first ? [first, second] : [first], first);
  }

  async function connectTerminal(tab) {
    if (tab.socket || tab.connecting) return;
    const seq = ++tab.seq;
    const current = () => seq === tab.seq;
    tab.started = tab.connecting = true;
    terminalState(tab, '连接中…');
    let socket;
    try {
      const token = await window.enspGetToken(true);
      if (!current()) return;
      const url = new URL('/ws/terminal', location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      url.search = new URLSearchParams({ token, lab_id: terminal.lab.id, device: tab.name });
      socket = tab.socket = new WebSocket(url);
    } catch (err) {
      if (current()) {
        tab.connecting = false;
        terminalState(tab, '连接失败', true);
        terminalAppend(tab, err.message || '无法建立本地会话', 'term-error');
      }
      return;
    }
    socket.onopen = () => {
      if (!current()) return;
      terminalState(tab, '等待设备…');
    };
    socket.onmessage = (event) => {
      if (!current()) return;
      let data;
      try { data = JSON.parse(event.data); } catch (err) { return; }
      if (data.type === "ready") {
        tab.ready = true;
        tab.connecting = false;
        terminalAppend(tab, `--- ${data.device} 已连接 ---`, 'term-system');
        if (data.output) terminalAppend(tab, data.output);
        terminalState(tab, '已连接');
        if (terminal.active === tab && document.activeElement === tab.screen) tab.input.focus();
      } else if (data.type === 'output' || data.type === 'error') {
        tab.pending = false;
        if (data.type === 'error') terminalAppend(tab, data.message || '执行失败', 'term-error');
        else if (data.output) terminalAppend(tab, data.output);
        terminalState(tab, tab.ready ? '已连接' : '连接失败', !tab.ready);
      } else if (data.type === "closed") {
        socket.close();
      }
    };
    socket.onerror = () => {
      if (current()) terminalAppend(tab, '连接失败，请检查设备状态后重连。', 'term-error');
    };
    socket.onclose = () => {
      if (!current()) return;
      const reason = tab.ready ? '已断开' : '连接失败';
      disconnect(tab);
      terminalState(tab, reason, true);
    };
  }

  function disconnect(tab) {
    tab.seq++;
    tab.connecting = tab.ready = tab.pending = false;
    tab.socket?.close();
    tab.socket = null;
  }

  function closeTerminal() {
    terminal.generation += 1;
    terminal.tabs.forEach(disconnect);
    terminal.tabs.clear();
    terminal.active = terminal.lab = null;
    terminal.panes = [];
    $('#termScreens').dataset.count = '1';
    $('#termDevices').replaceChildren();
    $('#termScreens').replaceChildren();
    closeModal(terminal.modal.id);
  }

  function sendTerminalCommand(tab) {
    const input = tab.input;
    const command = (input.value || "").trim();
    if (!command || !tab.ready || tab.pending || tab.socket?.readyState !== WebSocket.OPEN) return;
    tab.socket.send(JSON.stringify({ type: 'command', command }));
    tab.pending = true;
    terminalState(tab, '执行中…');
    if (tab.history.at(-1) !== command) tab.history.push(command);
    if (tab.history.length > 100) tab.history.shift();
    tab.index = tab.history.length;
    tab.draft = '';
    tab.screen.scrollTop = tab.screen.scrollHeight;
    input.value = "";
    input.focus();
  }

  // ---------------------------------------------------------------------
  // Snapshots
  // ---------------------------------------------------------------------
  const snapshots = { modal: null, lab: null, items: [], busy: false, viewingId: "" };

  function setSnapshotBusy(value) {
    snapshots.busy = value;
    if (!snapshots.modal) return;
    snapshots.modal.querySelectorAll("button").forEach((button) => {
      if (button.hasAttribute("data-close")) return;
      button.disabled = value || button.dataset.incompatible === "1";
    });
  }

  function ensureSnapshotModal() {
    if (snapshots.modal) return snapshots.modal;
    snapshots.modal = modal("snapshotModal", `
      <div class="modal-box studio-box snapshot-box">
        <div class="studio-head">
          <div class="studio-title">
            <h3>配置快照</h3>
            <p>保存所有 console 设备的运行配置，稍后可逐台重放。恢复前会自动再存一份。</p>
          </div>
          <button class="x" data-close>×</button>
        </div>
        <div class="snapshot-capture">
          <input id="snapLabel" maxlength="80" placeholder="快照名称，例如：OSPF 完成态">
          <button id="snapCapture" class="btn primary">保存当前配置</button>
        </div>
        <p class="studio-note">重放会覆盖同名配置并保留快照外现有配置，不会清空整机。配置可能含口令，请勿公开分享沙箱包。</p>
        <div id="snapList" class="snapshot-list"></div>
        <pre id="snapDetail" class="snapshot-detail hidden"></pre>
      </div>`);
    $("#snapCapture", snapshots.modal).onclick = captureSnapshot;
    return snapshots.modal;
  }

  async function openSnapshots(lab) {
    ensureSnapshotModal();
    if (!lab) return notify("先选一个实验");
    snapshots.lab = lab;
    snapshots.viewingId = "";
    $("#snapLabel", snapshots.modal).value = "";
    $("#snapDetail", snapshots.modal).classList.add("hidden");
    openModal(snapshots.modal.id);
    await loadSnapshotList();
  }

  async function loadSnapshotList() {
    const result = await api(`/api/lab/${encodeURIComponent(snapshots.lab.id)}/snapshots`);
    if (!result.ok) return notify(result.error || "读取快照失败");
    snapshots.items = result.items || [];
    const box = $("#snapList", snapshots.modal);
    box.innerHTML = "";
    if (!snapshots.items.length) {
      box.appendChild(el("p", "studio-empty", "还没有快照。设备启动并配置后点「保存当前配置」。"));
      return;
    }
    snapshots.items.forEach((item) => {
      const row = el("div", "snapshot-row");
      const main = el("div", "snapshot-main");
      main.appendChild(el("b", null, item.label || "未命名快照"));
      main.appendChild(el("small", null,
        `${fmtTime(item.at)} · ${item.devices} 台设备${item.variant ? " · " + item.variant : ""}` +
        (item.compatible === false ? " · 拓扑已变化，不能恢复" : "")));
      const actions = el("div", "snapshot-actions");
      const view = el("button", "btn ghost", "查看");
      const restore = el("button", "btn", "恢复");
      const del = el("button", "btn ghost studio-danger", "删除");
      restore.disabled = item.compatible === false;
      restore.dataset.incompatible = item.compatible === false ? "1" : "";
      view.onclick = () => viewSnapshot(item.id);
      restore.onclick = () => restoreSnapshot(item);
      del.onclick = () => deleteSnapshot(item);
      actions.appendChild(view);
      actions.appendChild(restore);
      actions.appendChild(del);
      row.appendChild(main);
      row.appendChild(actions);
      box.appendChild(row);
    });
  }

  async function viewSnapshot(id) {
    const result = await api(`/api/lab/${encodeURIComponent(snapshots.lab.id)}/snapshots/${encodeURIComponent(id)}`);
    if (!result || result.ok === false || !result.devices) return notify(result.error || "读取快照失败");
    const text = Object.entries(result.devices).map(([name, info]) =>
      `===== ${name} =====\n${info.config || ""}`).join("\n\n");
    const detail = $("#snapDetail", snapshots.modal);
    detail.textContent = text;
    detail.classList.remove("hidden");
    snapshots.viewingId = id;
  }

  async function captureSnapshot() {
    if (snapshots.busy) return;
    setSnapshotBusy(true);
    const result = await api(`/api/lab/${encodeURIComponent(snapshots.lab.id)}/snapshots`,
      { label: ($("#snapLabel", snapshots.modal).value || "").trim() });
    setSnapshotBusy(false);
    if (!result.ok) return notify(result.error || "快照失败");
    $("#snapLabel", snapshots.modal).value = "";
    notify("配置快照已保存");
    await loadSnapshotList();
  }

  async function restoreSnapshot(item) {
    if (snapshots.busy) return;
    if (item.compatible === false) return notify("快照对应的拓扑或故障变体已经变化，不能恢复");
    if (!confirm(`恢复「${item.label}」？\n\n会逐台重放快照配置，并在恢复前自动保存当前状态。`)) return;
    setSnapshotBusy(true);
    const result = await api(`/api/lab/${encodeURIComponent(snapshots.lab.id)}/snapshots/${encodeURIComponent(item.id)}/restore`, { confirm: true });
    setSnapshotBusy(false);
    if (!result.ok) {
      const detail = (result.report || []).map((row) => `${row.dev}: ${row.message}`).join("；");
      return notify((result.error || "恢复失败") + (detail ? "；" + detail : ""));
    }
    const warnings = (result.report || []).reduce((total, row) => total + (row.warnings || []).length, 0);
    const skipped = (result.report || []).reduce((total, row) => total + (row.skippedCount || 0), 0);
    notify("快照已重放并回读验证" + (warnings ? `，${warnings} 条平台警告` : "") +
      (skipped ? `，${skipped} 条默认/管理配置已跳过` : ""));
    await loadSnapshotList();
  }

  async function deleteSnapshot(item) {
    if (snapshots.busy) return;
    if (!confirm(`删除快照「${item.label}」？`)) return;
    setSnapshotBusy(true);
    const result = await api(`/api/lab/${encodeURIComponent(snapshots.lab.id)}/snapshots/${encodeURIComponent(item.id)}/delete`, {});
    setSnapshotBusy(false);
    if (!result.ok) return notify(result.error || "删除失败");
    if (snapshots.viewingId === item.id) {
      snapshots.viewingId = "";
      $("#snapDetail", snapshots.modal).classList.add("hidden");
      $("#snapDetail", snapshots.modal).textContent = "";
    }
    await loadSnapshotList();
  }

  // ---------------------------------------------------------------------
  // Sandbox
  // ---------------------------------------------------------------------
  async function exportSandbox(lab) {
    if (!lab) return notify("先选一个实验");
    try {
      const response = await window.enspFetch(`/api/lab/${encodeURIComponent(lab.id)}/export-sandbox`);
      if (!response.ok) throw new Error("导出失败");
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${(lab.title || "sandbox").replace(/[\\/:*?"<>|]/g, "_")}.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      setTimeout(() => { URL.revokeObjectURL(url); anchor.remove(); }, 1000);
      notify("沙箱包已导出");
    } catch (err) {
      notify("导出失败：" + (err.message || err));
    }
  }

  function toBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    const chunks = [];
    for (let i = 0; i < bytes.length; i += 0x8000) {
      chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
    }
    return btoa(chunks.join(""));
  }

  function chooseSandboxImport() {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".zip,application/zip";
    input.onchange = async () => {
      const file = input.files && input.files[0];
      if (!file) return;
      if (file.size > 4 * 1024 * 1024) return notify("沙箱文件不能超过 4MB");
      try {
        const buffer = await file.arrayBuffer();
        const result = await api("/api/sandbox/import", { data: toBase64(buffer) });
        if (!result.ok) return notify(result.error || "导入失败");
        notify(`沙箱已导入${result.snapshots ? "，含 " + result.snapshots + " 个快照" : ""}`);
        announce(result.lab);
      } catch (err) {
        notify("导入失败：" + (err.message || err));
      }
    };
    input.click();
  }

  window.Studio = {
    openTopology,
    openTerminal,
    openSnapshots,
    exportSandbox,
    chooseSandboxImport
  };
})();
