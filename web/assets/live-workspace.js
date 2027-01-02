/* Durable live workspace. All mutations and media addresses come from the local API. */
(() => {
  'use strict';
  if (window.liveWorkspaceAdd) return;
  const base = '/api/live/';
  const state = {
    data: null, tab: 'rooms', loading: false, refreshAgain: false, auto: true,
    timer: null, busy: new Set(), obs: new Map(), uploads: new Map(), parsed: null, updated: null,
  };
  const secrets = new Set();
  let root, panels, nav, notice, health, summary, sync, parsedBox, refreshButton;
  let dialog = null, disposeDialog = null, serial = 0, active = false, playerScript, uploadView;
  const statuses = {
    waiting: '等待开播', connecting: '连接中', live: '直播中', offline: '未开播',
    error: '发生错误', stopped: '已停止', starting: '启动中', running: '运行中',
    recording: '录制中', not_recording: '未录制', waiting_monitor: '已暂停，等待监控',
    archiving: '归档中', ready: '可用', completed: '已完成',
    finished: '已结束', stopping: '停止中', queued: '等待处理', reconnecting: '正在重连', interrupted: '已中断',
    uploading: '上传中', validating: '媒体校验中', upload_error: '媒体校验失败',
  };
  const arr = value => Array.isArray(value) ? value : [];
  const str = value => value == null ? '' : String(value);
  const running = value => ['starting', 'running', 'live', 'connecting', 'recording', 'waiting', 'reconnecting'].includes(value);
  const isRecording = room => Boolean(room.monitor_enabled && room.record_enabled && room.status === 'live' && room.capture?.status === 'running');
  const isDesktop = () => typeof state.data?.health?.desktop === 'boolean' ? state.data.health.desktop : document.body.classList.contains('desktop');
  const routeId = value => encodeURIComponent(str(value));
  const roomPath = room => base + 'rooms/' + routeId(room.id);
  const remember = value => { if (value) secrets.add(str(value)); return value; };

  function clean(value) {
    let text = str(value);
    for (const secret of secrets) if (secret.length >= 4) text = text.split(secret).join('••••');
    return text.replace(/rtmps?:\/\/[^\s<>"']+/gi, 'RTMP 地址（密钥已隐藏）')
      .replace(/(\b(?:password|stream_key|token|secret|authorization)\s*[=:]\s*)[^\s&,;]+/gi, '$1••••')
      .replace(/(\w+:\/\/)[^\s/@]+:[^\s/@]+@/g, '$1••••@');
  }
  function node(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = str(text);
    return el;
  }
  function button(text, action, primary = false) {
    const el = node('button', primary ? 'primary' : 'ghost', text);
    el.type = 'button';
    if (action) el.addEventListener('click', action);
    return el;
  }
  function paragraph(text, cls = 'lw-muted') { return node('p', cls, text); }
  function status(value) {
    const badge = node('span', 'lw-status', statuses[value] || (value ? clean(value) : '尚未确认'));
    badge.dataset.status = str(value);
    return badge;
  }
  function duration(value) {
    if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
    const seconds = Math.max(0, Math.floor(Number(value)));
    return [Math.floor(seconds / 3600), Math.floor(seconds % 3600 / 60), seconds % 60]
      .map(n => String(n).padStart(2, '0')).join(':');
  }
  function bytes(value) {
    if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
    let size = Math.max(0, Number(value)), unit = 0;
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit++; }
    return (unit ? size.toFixed(1) : size.toFixed(0)) + ' ' + units[unit];
  }
  function date(value) {
    if (!value) return '时间未提供';
    const parsed = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
    return Number.isNaN(parsed.getTime()) ? clean(value) : parsed.toLocaleString('zh-CN');
  }
  function mediaURL(value) {
    if (!value || typeof value !== 'string') throw new Error('服务尚未提供可用的播放地址。');
    const url = new URL(value, location.href);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password)
      throw new Error('服务返回的媒体地址无效。');
    if (location.protocol === 'https:' && url.protocol === 'http:')
      throw new Error('当前 HTTPS 页面无法播放 HTTP 地址，请在服务端配置 HTTPS。');
    return url.href;
  }
  function report(text, error = false) {
    notice.textContent = clean(text);
    notice.classList.toggle('lw-error', error);
    notice.setAttribute('role', error ? 'alert' : 'status');
    notice.hidden = !text;
  }
  async function request(path, payload, timeoutMs = 25000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const fetcher = typeof apiFetch === 'function' ? apiFetch : window.fetch.bind(window);
      const binary = payload instanceof Blob;
      const response = await fetcher(path, {
        method: payload === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: payload === undefined ? {Accept: 'application/json'} : {'Content-Type': binary ? 'application/octet-stream' : 'application/json', Accept: 'application/json'},
        ...(payload === undefined ? {} : {body: binary ? payload : JSON.stringify(payload)}), signal: controller.signal,
      });
      let reply;
      try {
        reply = typeof readJsonResponse === 'function' ? await readJsonResponse(response) : await response.json();
      } catch { throw new Error('服务返回了无法识别的数据（HTTP ' + response.status + '）。'); }
      if (!response.ok || reply?.success !== true)
        throw new Error(reply?.error || '请求未完成（HTTP ' + response.status + '）。');
      return reply.data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('请求超时，操作结果尚未确认。请刷新状态后重试。');
      throw new Error(clean(error.message || '无法连接直播服务，请检查网络后重试。'));
    } finally { clearTimeout(timer); }
  }
  function schedule() {
    clearTimeout(state.timer);
    if (active && state.auto && !document.hidden) state.timer = setTimeout(() => refresh(), 5000);
  }
  async function refresh(manual = false) {
    if (!active) return;
    if (state.loading) { if (manual) state.refreshAgain = true; return; }
    state.loading = true;
    refreshButton.disabled = true;
    sync.textContent = '正在同步服务状态…';
    try {
      const data = await request(base + 'workspace');
      if (!data || !['rooms', 'replays', 'pushes', 'obs_profiles'].every(key => Array.isArray(data[key])))
        throw new Error('服务返回的工作台数据不完整，未覆盖已有列表。');
      const changed = JSON.stringify(data) !== JSON.stringify(state.data);
      state.data = data;
      state.updated = new Date();
      sync.textContent = '最近同步 ' + state.updated.toLocaleTimeString('zh-CN');
      sync.classList.remove('lw-error');
      if (changed) render();
    } catch (error) {
      sync.textContent = '同步失败：' + clean(error.message) + (state.data ? ' 当前显示上次确认的数据。' : '');
      sync.classList.add('lw-error');
      if (!state.data) render();
    } finally {
      state.loading = false;
      refreshButton.disabled = false;
      if (state.refreshAgain) { state.refreshAgain = false; refresh(); }
      else schedule();
    }
  }
  async function mutate(path, payload, message) {
    const result = await request(path, payload);
    if (message) report(message);
    await refresh(true);
    return result;
  }
  function actionButton(text, key, action, primary = false) {
    const el = button(text, async () => {
      if (state.busy.has(key)) return;
      state.busy.add(key);
      el.disabled = true;
      el.setAttribute('aria-busy', 'true');
      try { await action(); }
      catch (error) { report(error.message, true); }
      finally {
        state.busy.delete(key);
        el.disabled = false;
        el.removeAttribute('aria-busy');
        render();
      }
    }, primary);
    el.dataset.focus = key;
    el.disabled = state.busy.has(key);
    return el;
  }
  function empty(title, text, action) {
    const el = node('div', 'lw-empty');
    el.append(node('span', 'lw-empty-mark', '◉'), node('h3', '', title), paragraph(text));
    if (action) el.append(action);
    return el;
  }
  function selectTab(key, focus = false) {
    state.tab = key;
    for (const tab of nav.children) {
      const selected = tab.dataset.tab === key;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      if (selected && focus) tab.focus();
    }
    for (const [name, panel] of Object.entries(panels)) panel.hidden = name !== key;
  }
  function renderHealth() {
    health.replaceChildren();
    if (!state.data) { health.append(paragraph('等待服务确认 FFmpeg、接入服务与存储状态。')); return; }
    const info = state.data.health || {};
    const available = value => value === true || value?.available === true || value?.configured === true;
    for (const [label, value] of [['FFmpeg', info.ffmpeg], ['OBS 接入服务', info.mediamtx]]) {
      const item = node('span', 'lw-health-item');
      const stopped = value && typeof value === 'object' && value.running === false;
      item.dataset.state = available(value) && !stopped ? 'ready' : value === false || value?.available === false || stopped ? 'error' : 'unknown';
      item.textContent = label + '：' + (stopped && available(value) ? '已安装，未运行' : item.dataset.state === 'ready' ? '可用' : item.dataset.state === 'error' ? '未就绪' : '未确认');
      health.append(item);
    }
    if (info.mediamtx?.error) health.append(paragraph(clean(info.mediamtx.error), 'lw-error lw-wide'));
    health.append(node('span', 'lw-health-item', '剩余空间 ' + bytes(info.disk_free)));
    if (info.storage_dir) {
      const storage = node('details', 'lw-storage');
      storage.append(node('summary', '', '存储位置'), paragraph(clean(info.storage_dir)));
      health.append(storage);
    }
    for (const error of arr(info.errors)) health.append(paragraph(clean(error?.message || error), 'lw-error lw-wide'));
  }
  function render() {
    if (!root) return;
    const focused = root.contains(document.activeElement) && document.activeElement.dataset.focus;
    renderHealth();
    summary.replaceChildren();
    const data = state.data || {rooms: [], replays: [], pushes: [], obs_profiles: []};
    const relayCount = data.rooms.reduce((sum, room) => sum + arr(room.relays).filter(row => row.status === 'running').length, 0);
    for (const [label, value] of [
      ['直播间', data.rooms.length], ['监控已开启', data.rooms.filter(row => row.monitor_enabled).length],
      ['录制中', data.rooms.filter(isRecording).length],
      ['运行中转推', relayCount + data.pushes.filter(row => row.status === 'running').length],
    ]) {
      const item = node('div', 'lw-stat');
      item.append(node('strong', '', state.data ? value : '—'), node('span', '', label));
      summary.append(item);
    }
    for (const tab of nav.children) {
      const collection = tab.dataset.tab === 'obs' ? 'obs_profiles' : tab.dataset.tab;
      tab.querySelector('.lw-count').textContent = str(data[collection].length);
    }
    renderRooms(data.rooms);
    renderReplays(data.replays);
    renderPushes(data.pushes);
    renderObs(data.obs_profiles);
    selectTab(state.tab);
    if (focused && !dialog) {
      const next = Array.from(root.querySelectorAll('[data-focus]')).find(el => el.dataset.focus === focused);
      if (next && !next.disabled) next.focus({preventScroll: true});
    }
  }
  function titleRow(title, description, actions = []) {
    const el = node('div', 'lw-panel-head');
    const text = node('div');
    text.append(node('h3', '', title), paragraph(description));
    const controls = node('div', 'lw-actions');
    controls.append(...actions);
    el.append(text, controls);
    return el;
  }
  function metrics(snapshot) {
    const el = node('div', 'lw-metrics');
    for (const [label, value] of [
      ['已运行', snapshot?.seconds ?? snapshot?.elapsed], ['已写入', snapshot?.bytes_written ?? snapshot?.bytes],
      ['速度', snapshot?.speed],
    ]) {
      if (value == null || value === '') continue;
      el.append(node('span', '', label + ' ' + (label === '已运行' ? duration(value) : label === '已写入' ? bytes(value) : clean(value))));
    }
    return el;
  }
  function renderRooms(rooms) {
    const panel = panels.rooms;
    panel.replaceChildren(titleRow('直播间', '开启监控后持续检查直播状态；开启自动录制会同时开启监控。', [button('添加直播间', () => openRoom(), true)]));
    if (!rooms.length) { panel.append(empty('添加第一个直播间', '粘贴平台分享文字，或建立 OBS 接入房间。可以持续录制并分别管理每个转推目标。')); return; }
    const list = node('div', 'lw-room-grid');
    for (const room of rooms) {
      const card = node('article', 'lw-card lw-room');
      card.dataset.roomId = str(room.id);
      const head = node('div', 'lw-card-head'), info = node('div', 'lw-card-info');
      info.append(node('h3', '', room.name || room.detail?.title || '未命名直播间'), paragraph(
        [room.source_kind === 'obs' ? 'OBS 接入' : room.detail?.platform || '平台直播', room.detail?.uploader].filter(Boolean).join(' · ')));
      head.append(info, status(room.status));
      card.append(head);
      if (room.detail?.title && room.detail.title !== room.name) card.append(paragraph(room.detail.title, 'lw-room-title'));
      if (room.source_kind !== 'obs' && room.source) card.append(paragraph(clean(room.source), 'lw-source'));
      card.append(paragraph([
        '画质 ' + (room.quality || 'best'), Number(room.segment_seconds) > 0 ? '每 ' + room.segment_seconds + ' 秒分段' : '连续录制',
        Number(room.retention_days) > 0 ? '保留 ' + room.retention_days + ' 天' : '回放长期保留',
        room.transcode ? '启用转码' : null,
      ].filter(Boolean).join(' · '), 'lw-settings-note'));
      const switches = node('div', 'lw-switches');
      for (const [key, label] of [['monitor', '监控'], ['record', '自动录制']]) {
        const enabled = Boolean(room[key + '_enabled']);
        const control = actionButton((enabled ? (key === 'record' ? '关闭' : '停止') : '开启') + label, str(room.id) + ':' + key,
          () => mutate(roomPath(room) + '/' + key, {enabled: !enabled}, label + '操作已提交，请以房间状态为准。'));
        control.dataset.action = key;
        control.setAttribute('role', 'switch');
        control.setAttribute('aria-checked', String(enabled));
        control.setAttribute('aria-label', label + '：' + (room.name || '直播间'));
        switches.append(control);
      }
      card.append(switches);
      if (room.error) card.append(paragraph(clean(room.error), 'lw-error'));
      const capture = node('div', 'lw-capture');
      capture.append(node('span', '', '录制：'), status(isRecording(room) ? 'recording' : 'not_recording'));
      if (room.capture && Object.keys(room.capture).length) {
        capture.append(node('span', '', room.monitor_enabled ? '采集：' : '上次采集：'), status(room.capture.status), metrics(room.capture));
        if (room.capture.error && room.capture.error !== room.error) capture.append(paragraph(clean(room.capture.error), 'lw-error'));
      }
      card.append(capture);
      const targets = node('div', 'lw-targets');
      const targetHead = node('div', 'lw-target-head');
      targetHead.append(node('h4', '', '独立转推目标 · ' + arr(room.targets).length), button('管理目标', () => openTargets(room)));
      targets.append(targetHead);
      if (!arr(room.targets).length) targets.append(paragraph('尚未添加推流地址。转推可独立于录制运行。'));
      for (const target of arr(room.targets)) {
        const relay = arr(room.relays).find(row => str(row.target_id) === str(target.id));
        const on = typeof target.enabled === 'boolean' ? target.enabled : running(relay?.status);
        const row = node('div', 'lw-target-row');
        row.dataset.targetId = str(target.id);
        const text = node('div', 'lw-target-info');
        text.append(node('strong', '', target.name || '未命名目标'), paragraph(target.masked_url || (target.configured ? '推流地址已保存' : '尚未配置地址')));
        if (relay) text.append(metrics(relay));
        if (relay?.error) text.append(paragraph(clean(relay.error), 'lw-error'));
        const toggle = actionButton(on ? '停止转推' : '启动转推', str(room.id) + ':relay:' + str(target.id),
          () => mutate(roomPath(room) + '/relay', {enabled: !on, target_id: str(target.id)}, '目标转推操作已提交。'));
        toggle.dataset.action = 'target-relay';
        toggle.disabled = !target.configured || toggle.disabled;
        row.append(text, status(on && !room.monitor_enabled ? 'waiting_monitor' : relay?.status || (on ? 'waiting' : 'stopped')), toggle);
        targets.append(row);
      }
      if (arr(room.targets).length) {
        const all = actionButton(room.relay_enabled ? '停止全部转推' : '启动全部转推', str(room.id) + ':relay-all',
          () => mutate(roomPath(room) + '/relay', {enabled: !room.relay_enabled}, '全部目标转推操作已提交。'));
        all.dataset.action = 'all-relay';
        targets.append(all);
      }
      card.append(targets);
      const actions = node('div', 'lw-actions lw-card-footer');
      actions.append(button('预览', () => openPreview(room)), button('访问与复制', () => openAccess(room)),
        button('编辑', () => openRoom(room)), actionButton('刷新来源', str(room.id) + ':refresh',
          () => mutate(roomPath(room) + '/refresh', {}, '已重新请求解析来源，请查看房间状态。')),
        button('移除', () => confirmDelete('移除直播间', '将停止该房间的监控、录制和转推；已归档的回放会继续保留。',
          () => mutate(roomPath(room) + '/delete', {}, '直播间已移除，已有回放继续保留。'))));
      card.append(actions);
      list.append(card);
    }
    panel.append(list);
  }

  function openDialog(title, description) {
    closeDialog();
    const opener = document.activeElement;
    const el = node('dialog', 'lw-dialog');
    el.id = 'lw-dialog';
    const heading = node('h2', '', title);
    heading.id = 'lw-dialog-title';
    el.setAttribute('aria-labelledby', heading.id);
    const header = node('div', 'lw-dialog-head');
    const close = button('关闭', () => closeDialog());
    close.setAttribute('aria-label', '关闭对话框');
    header.append(heading, close);
    el.append(header);
    if (description) {
      const note = paragraph(description);
      note.id = 'lw-dialog-description';
      el.setAttribute('aria-describedby', note.id);
      el.append(note);
    }
    el.addEventListener('cancel', event => {
      event.preventDefault();
      if (el.getAttribute('aria-busy') !== 'true') closeDialog();
    });
    el.addEventListener('close', () => {
      if (dialog === el) {
        if (disposeDialog) { disposeDialog(); disposeDialog = null; }
        dialog = null;
      }
      el.remove();
      if (!dialog && opener?.isConnected && active) opener.focus({preventScroll: true});
    }, {once: true});
    root.append(el);
    dialog = el;
    el.showModal();
    return el;
  }
  function closeDialog() {
    if (!dialog) return;
    const current = dialog;
    if (disposeDialog) { disposeDialog(); disposeDialog = null; }
    dialog = null;
    current.close();
    current.remove();
  }
  function field(label, options = {}) {
    const wrap = node('div', 'lw-field' + (options.wide ? ' lw-wide' : ''));
    const input = node(options.tag || 'input', options.tag === 'select' ? '' : 'field');
    input.id = 'lw-field-' + (++serial);
    const caption = node('label', '', label);
    caption.htmlFor = input.id;
    wrap.append(caption);
    if (!options.tag || options.tag === 'input') input.type = options.type || 'text';
    for (const [key, value] of Object.entries(options)) {
      if (['tag', 'wide', 'hint'].includes(key)) continue;
      if (key in input) input[key] = value;
    }
    wrap.append(input);
    if (options.hint) {
      const hint = node('small', 'lw-muted', options.hint);
      hint.id = input.id + '-hint';
      input.setAttribute('aria-describedby', hint.id);
      wrap.append(hint);
    }
    return {wrap, input};
  }
  function check(label, checked = false, hint) {
    const wrap = node('label', 'lw-check');
    const input = node('input');
    input.type = 'checkbox';
    input.checked = Boolean(checked);
    const text = node('span');
    text.append(node('strong', '', label));
    if (hint) text.append(node('small', 'lw-muted', hint));
    wrap.append(input, text);
    return {wrap, input};
  }
  function formIn(el, label, onSubmit) {
    const form = node('form', 'lw-form');
    const fields = node('fieldset', 'lw-fields');
    const error = paragraph('', 'lw-error');
    error.setAttribute('role', 'alert');
    error.hidden = true;
    const actions = node('div', 'lw-actions lw-form-footer');
    const submit = button(label, null, true);
    submit.type = 'submit';
    const cancel = button('取消', () => closeDialog());
    actions.append(cancel, submit);
    form.append(fields, error, actions);
    el.append(form);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (el.getAttribute('aria-busy') === 'true' || !form.reportValidity()) return;
      error.hidden = true;
      const labelBefore = submit.textContent;
      fields.disabled = submit.disabled = cancel.disabled = true;
      el.querySelector('.lw-dialog-head button').disabled = true;
      el.setAttribute('aria-busy', 'true');
      submit.textContent = '正在提交…';
      try {
        await onSubmit();
        if (dialog === el) closeDialog();
      } catch (issue) {
        error.textContent = clean(issue.message || '操作未完成，请重试。');
        error.hidden = false;
        error.tabIndex = -1;
        error.focus();
      } finally {
        fields.disabled = submit.disabled = cancel.disabled = false;
        el.querySelector('.lw-dialog-head button').disabled = false;
        el.removeAttribute('aria-busy');
        submit.textContent = labelBefore;
      }
    });
    return fields;
  }
  function confirmDelete(title, text, action) {
    const el = openDialog(title, text);
    el.classList.add('lw-dialog-small');
    formIn(el, '确认' + title, action);
    el.querySelector('button[type=submit]').classList.add('lw-danger');
    el.querySelector('.lw-form-footer button').focus();
  }
  function targetEditor(initial = [], reorder = true) {
    const editor = node('section', 'lw-target-editor lw-wide');
    const header = node('div', 'lw-target-head');
    const list = node('div', 'lw-target-list');
    const rows = [];
    const renumber = () => {
      rows.forEach((row, index) => {
        row.legend.textContent = '目标 ' + (index + 1);
        if (reorder) {
          row.up.disabled = index === 0;
          row.down.disabled = index === rows.length - 1;
        }
      });
      hint.hidden = rows.length > 0;
    };
    const hint = paragraph('可以按需添加目标；每个目标可单独启动和停止。');
    function add(value = {}) {
      const row = {original: value};
      row.el = node('fieldset', 'lw-target-edit');
      row.legend = node('legend');
      const name = field('目标名称', {value: value.name || '', placeholder: '例如：我的直播频道'});
      const url = field('推流地址（RTMP / RTMPS）', {type: 'password', value: '', autoComplete: 'new-password',
        placeholder: value.masked_url || 'rtmps://服务器/app/推流密钥',
        hint: value.id && value.configured ? '留空保留已保存的地址与密钥。' : '填写完整推流地址，包含平台提供的密钥。'});
      row.name = name.input;
      row.url = url.input;
      const controls = node('div', 'lw-actions');
      const show = button('显示地址', () => {
        url.input.type = url.input.type === 'password' ? 'text' : 'password';
        show.textContent = url.input.type === 'password' ? '显示地址' : '隐藏地址';
        show.setAttribute('aria-pressed', String(url.input.type === 'text'));
      });
      show.setAttribute('aria-pressed', 'false');
      const move = delta => {
        const index = rows.indexOf(row), next = index + delta;
        if (next < 0 || next >= rows.length) return;
        [rows[index], rows[next]] = [rows[next], rows[index]];
        list.replaceChildren(...rows.map(item => item.el));
        renumber();
        (delta < 0 ? row.up : row.down).focus();
      };
      row.up = button('上移', () => move(-1));
      row.down = button('下移', () => move(1));
      controls.append(show);
      if (reorder) controls.append(row.up, row.down);
      controls.append(button('删除目标', () => {
        const index = rows.indexOf(row);
        rows.splice(index, 1);
        row.el.remove();
        renumber();
        (rows[Math.min(index, rows.length - 1)]?.name || addButton).focus();
      }));
      row.note = paragraph('', 'lw-muted');
      row.note.setAttribute('role', 'status');
      row.note.hidden = true;
      for (const input of [row.name, row.url]) input.addEventListener('input', () => { row.note.hidden = true; });
      row.el.append(row.legend, name.wrap, url.wrap, row.note, controls);
      rows.push(row);
      list.append(row.el);
      renumber();
      return row;
    }
    const addButton = button('添加目标', () => add().name.focus());
    header.append(node('h3', '', '推流目标'), addButton);
    editor.append(header, hint, list);
    initial.forEach(add);
    renumber();
    return {el: editor, entries(required = false) {
      if (required && !rows.length) throw new Error('请至少添加一个推流目标。');
      return rows.map((row, index) => {
        const original = row.original;
        const entered = row.url.value.trim();
        if (!entered && !(original.id && original.configured)) throw new Error('请填写目标 ' + (index + 1) + ' 的推流地址。');
        if (entered) {
          let parsed;
          try { parsed = new URL(entered); } catch { /* Show a useful validation message below. */ }
          if (!parsed || !['rtmp:', 'rtmps:'].includes(parsed.protocol) || !parsed.hostname)
            throw new Error('目标 ' + (index + 1) + ' 需要有效的 RTMP 或 RTMPS 地址。');
          remember(entered);
        }
        return {row, value: {...(original.id == null ? {} : {id: original.id}), name: row.name.value.trim(),
          ...(entered ? {url: entered} : {})}};
      });
    }, accept(row, saved) {
      row.original = saved;
      row.name.value = saved.name || '';
      row.url.value = '';
      row.url.placeholder = saved.masked_url || '推流地址已保存';
      row.url.parentElement.querySelector('small').textContent = '留空保留已保存的地址与密钥。';
      row.note.textContent = '已保存，转推仍由独立开关控制。';
      row.note.hidden = false;
    }, submitted(row) {
      row.submitted = true;
      row.el.disabled = true;
      row.note.textContent = '推流任务已创建，重试时不会重复提交。';
      row.note.hidden = false;
    }};
  }
  function targetSaveState(room) {
    return {room, known: new Map(arr(room?.targets).map(target => [str(target.id), target])), saved: 0, deleted: 0};
  }
  function targetSaveSummary(context) {
    return '目标已保存 ' + context.saved + ' 项更改，已删除 ' + context.deleted + ' 个。';
  }
  async function saveTargetChanges(context, editor, entries, feedback) {
    let operation = '保存目标';
    const update = () => { feedback.hidden = false; feedback.textContent = targetSaveSummary(context); };
    try {
      for (const {row, value} of entries) {
        operation = '保存目标「' + (value.name || '未命名目标') + '」';
        if (row.unconfirmed) throw new Error('服务已接受此目标，但未返回唯一编号。请关闭后刷新确认，避免重复添加。');
        const original = context.known.get(str(value.id));
        if (original && value.name === str(original.name) && !value.url) continue;
        const before = new Set(arr(context.room.targets).map(target => str(target.id)));
        const result = await request(roomPath(context.room) + '/targets/upsert', value);
        row.unconfirmed = true;
        const candidates = arr(result?.targets).filter(target => value.id != null ? str(target.id) === str(value.id) : !before.has(str(target.id)));
        const named = candidates.filter(target => target.name === value.name);
        const saved = named.length === 1 ? named[0] : candidates.length === 1 ? candidates[0] : null;
        if (str(result?.id) !== str(context.room.id) || !saved?.id)
          throw new Error('服务未返回已保存目标的唯一编号，请刷新核对。');
        context.room = result;
        context.known.set(str(saved.id), saved);
        editor.accept(row, saved);
        row.unconfirmed = false;
        context.saved++;
        update();
      }
      const keep = new Set(entries.map(entry => str(entry.row.original.id)));
      for (const [id, target] of context.known) {
        if (keep.has(id)) continue;
        operation = '删除目标「' + (target.name || '未命名目标') + '」';
        context.room = await request(roomPath(context.room) + '/targets/' + routeId(id) + '/delete', {});
        context.known.delete(id);
        context.deleted++;
        update();
      }
      update();
    } catch (error) {
      update();
      throw new Error(operation + '未完成：' + error.message + ' ' + targetSaveSummary(context) + ' 已确认保存的部分会保留，再次提交仅处理未完成的更改。');
    }
  }
  function nonnegative(input, label, integer = false) {
    const value = Number(input.value);
    if (input.value.trim() === '' || !Number.isFinite(value) || value < 0 || (integer && !Number.isInteger(value)))
      throw new Error(label + '须为大于或等于 0 的' + (integer ? '整数。' : '数字。'));
    return value;
  }
  function openRoom(room, parsed = state.parsed) {
    const editing = room?.id != null;
    const seed = editing ? room : parsed || {};
    const el = openDialog(editing ? '编辑直播间' : '添加直播间', '保存后由运行本服务的电脑或服务器处理直播。分段设为 0 时连续录制；保留天数设为 0 时长期保留。');
    const kind = field('来源类型', {tag: 'select'});
    for (const [value, label] of [['platform', '平台直播'], ['obs', 'OBS 推入']]) {
      const option = node('option', '', label); option.value = value; kind.input.append(option);
    }
    kind.input.value = seed.source_kind === 'obs' ? 'obs' : 'platform';
    kind.input.disabled = editing;
    const name = field('直播间名称', {value: seed.name || seed.title || '', placeholder: '为直播间取一个便于识别的名字'});
    const source = field('直播链接或完整分享文字', {tag: 'textarea', rows: 3, wide: true,
      value: seed.source || seed.webpage_url || seed.url || '', placeholder: '粘贴平台直播间链接或完整分享文案'});
    const obsNote = paragraph('保存后在「访问与复制」中获取 OBS 推流服务器和密钥。接入服务需由运行本服务的机器配置。', 'lw-muted lw-wide');
    const quality = field('画质', {value: seed.quality || 'best', placeholder: 'best（自动选择）', hint: 'best 为自动选择；候选项来自本次实际解析结果。'});
    const choices = node('datalist'); choices.id = 'lw-qualities-' + (++serial); quality.input.setAttribute('list', choices.id);
    const values = new Set(['best']);
    for (const format of arr(seed.detail?.formats || seed.formats)) {
      const value = format.stream_name || format.quality || format.format_id || format.name;
      if (value) values.add(str(value));
    }
    for (const value of values) { const option = node('option'); option.value = value; choices.append(option); }
    quality.wrap.append(choices);
    const segment = field('录制分段（秒）', {type: 'number', min: '0', step: 'any', value: seed.segment_seconds ?? 0});
    const retention = field('回放保留（天）', {type: 'number', min: '0', step: 'any', value: seed.retention_days ?? 0});
    const monitor = check('开启监控', seed.monitor_enabled ?? true, '检查开播状态并保持可用的直播来源。');
    const record = check('开启自动录制', seed.record_enabled, '同时开启监控；直播且采集运行时录制，关闭自动录制不会关闭独立转推。');
    const transcode = check('转码兼容模式', seed.transcode, '兼容性较好，但会增加本机 CPU 占用。');
    record.input.addEventListener('change', () => { if (record.input.checked) monitor.input.checked = true; });
    monitor.input.addEventListener('change', () => { if (record.input.checked) monitor.input.checked = true; });
    const targets = targetEditor(arr(seed.targets), false);
    const context = targetSaveState(editing ? room : null);
    let savedBase = null, roomUnconfirmed = false;
    const feedback = paragraph('', 'lw-muted lw-wide');
    feedback.setAttribute('role', 'status');
    feedback.hidden = true;
    const fields = formIn(el, editing ? '保存修改' : '添加直播间', async () => {
      const entries = targets.entries();
      if (roomUnconfirmed) throw new Error('创建请求已被接受，但服务未返回房间编号。请关闭后刷新确认，避免重复创建。');
      const sourceKind = context.room?.source_kind || kind.input.value;
      if (sourceKind !== 'obs' && !source.input.value.trim()) throw new Error('请填写直播链接或分享文字。');
      const payload = {name: name.input.value.trim(), source: sourceKind === 'obs' ? '' : source.input.value.trim(),
        quality: quality.input.value.trim() || 'best', segment_seconds: nonnegative(segment.input, '分段秒数'),
        retention_days: nonnegative(retention.input, '保留天数'),
        monitor_enabled: monitor.input.checked || record.input.checked, record_enabled: record.input.checked,
        transcode: transcode.input.checked};
      const fingerprint = JSON.stringify(payload);
      if (fingerprint !== savedBase) {
        const saved = await request(context.room ? roomPath(context.room) + '/update' : base + 'rooms',
          context.room ? payload : {...payload, source_kind: sourceKind});
        roomUnconfirmed = !context.room;
        if (!saved?.id) throw new Error('服务未返回已保存的直播间编号，请刷新核对。');
        context.room = saved;
        savedBase = fingerprint;
        roomUnconfirmed = false;
        kind.input.disabled = true;
      }
      try {
        await saveTargetChanges(context, targets, entries, feedback);
        report((editing ? '直播间设置已保存。' : '直播间已添加。') + targetSaveSummary(context) + ' 新目标不会自动启动转推。');
        selectTab('rooms');
      } catch (error) {
        report('直播间基础设置已保存。' + targetSaveSummary(context) + ' 部分目标更改尚未完成。', true);
        throw new Error('直播间基础设置已保存。' + error.message);
      } finally { await refresh(true); }
    });
    fields.classList.add('lw-form-grid');
    fields.append(kind.wrap, name.wrap, source.wrap, obsNote, quality.wrap, segment.wrap, retention.wrap,
      monitor.wrap, record.wrap, transcode.wrap, targets.el, feedback);
    const toggleKind = () => { source.wrap.hidden = kind.input.value === 'obs'; obsNote.hidden = kind.input.value !== 'obs'; };
    kind.input.addEventListener('change', toggleKind);
    toggleKind();
    (source.wrap.hidden ? name.input : source.input).focus();
  }
  function openTargets(room) {
    const el = openDialog('管理转推目标', '地址留空会按目标 ID 保留原密钥。按当前服务顺序显示，可逐项添加、修改或删除；新目标保存后不会自动启动转推。');
    const targets = targetEditor(arr(room.targets), false);
    const context = targetSaveState(room);
    const feedback = paragraph('', 'lw-muted');
    feedback.setAttribute('role', 'status');
    feedback.hidden = true;
    formIn(el, '保存目标', async () => {
      const entries = targets.entries();
      try {
        await saveTargetChanges(context, targets, entries, feedback);
        report('转推目标已保存。' + targetSaveSummary(context) + ' 新目标不会自动启动转推。');
      } catch (error) {
        report(targetSaveSummary(context) + ' 部分目标更改尚未完成。', true);
        throw error;
      } finally { await refresh(true); }
    }).append(targets.el, feedback);
  }

  function loadHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (playerScript) return playerScript;
    playerScript = new Promise((resolve, reject) => {
      const script = node('script');
      script.src = new URL('assets/players/hls.min.js', document.baseURI).href;
      script.async = true;
      const timeout = setTimeout(() => fail(), 15000);
      const fail = () => {
        clearTimeout(timeout);
        script.remove();
        playerScript = null;
        reject(new Error('本地 HLS 播放组件加载失败，请重试或复制访问地址到播放器。'));
      };
      script.addEventListener('load', () => {
        clearTimeout(timeout);
        if (window.Hls) resolve(window.Hls);
        else fail();
      }, {once: true});
      script.addEventListener('error', fail, {once: true});
      document.head.append(script);
    });
    return playerScript;
  }
  function playerIn(el, live) {
    const frame = node('div', 'lw-player');
    const video = node('video');
    video.controls = true;
    video.playsInline = true;
    video.preload = 'metadata';
    video.setAttribute('aria-label', live ? '直播预览播放器' : '回放播放器');
    const note = paragraph(live ? '正在获取私有播放地址…' : '点击播放；可播放格式取决于浏览器支持。', 'lw-player-note');
    note.setAttribute('role', 'status');
    frame.append(video);
    el.append(frame, note);
    let disposed = false, hls;
    const destroyHls = () => {
      const current = hls;
      hls = null;
      if (current) current.destroy();
    };
    const cleanup = () => {
      if (disposed) return;
      disposed = true;
      destroyHls();
      video.pause();
      video.removeAttribute('src');
      video.load();
    };
    disposeDialog = cleanup;
    const fail = text => { if (!disposed) { note.textContent = text; note.classList.add('lw-error'); } };
    video.addEventListener('error', () => fail(live
      ? '预览未能播放。请检查房间是否正在采集，或复制 HLS 地址到支持的播放器；这不代表录制已停止。'
      : '浏览器无法播放此回放格式或文件暂不可读。可下载原始文件后用本机播放器打开。'));
    video.addEventListener('playing', () => {
      if (disposed) return;
      note.classList.remove('lw-error');
      note.textContent = live ? '正在播放直播预览。' : '正在播放已保存的回放。';
    });
    return {video, fail, async source(value) {
      const url = mediaURL(value);
      if (disposed) return;
      remember(url);
      note.textContent = live ? '播放地址已获取。点击播放；来源尚未开播时暂时无法预览。' : '点击播放。回放文件由本服务持续保存。';
      if (!live) { video.src = url; return; }
      const nativeSupported = Boolean(video.canPlayType('application/vnd.apple.mpegurl'));
      let hlsError;
      try {
        const Hls = await loadHls();
        if (disposed) return;
        if (Hls.isSupported()) {
          hls = new Hls({enableWorker: false});
          hls.on(Hls.Events.ERROR, (_event, data) => {
            if (data?.fatal) fail('HLS 预览中断。请检查来源状态和服务连接，或关闭后重新预览。');
          });
          hls.attachMedia(video);
          hls.loadSource(url);
          return;
        }
      } catch (error) {
        destroyHls();
        hlsError = error;
      }
      if (disposed) return;
      if (nativeSupported) { video.src = url; return; }
      throw hlsError || new Error('当前浏览器不支持 HLS 预览，请复制访问地址到支持的播放器。');
    }};
  }
  async function openPreview(room) {
    const el = openDialog('直播预览 · ' + (room.name || '直播间'), '预览使用本服务的私有 HLS 访问地址。停止预览不会改变监控、录制或转推状态。');
    const player = playerIn(el, true);
    try {
      const access = await request(roomPath(room) + '/access', {});
      if (dialog !== el) return;
      await player.source(access?.hls_url);
      if (dialog === el) el.append(button('访问与复制', () => openAccess(room)));
    } catch (error) { if (dialog === el) player.fail(clean(error.message)); }
  }
  function copyField(label, value) {
    const item = field(label, {value: str(value), readOnly: true, wide: true});
    item.wrap.classList.add('lw-copy-field');
    item.input.spellcheck = false;
    const feedback = node('span', 'lw-copy-feedback');
    feedback.setAttribute('role', 'status');
    const copy = button('复制', async () => {
      try {
        await navigator.clipboard.writeText(str(value));
        feedback.textContent = '已复制';
      } catch {
        item.input.focus(); item.input.select();
        feedback.textContent = '已选中，请手动复制';
      }
    });
    copy.setAttribute('aria-label', '复制' + label);
    item.wrap.append(copy, feedback);
    return item.wrap;
  }
  async function openAccess(room) {
    const el = openDialog('访问与复制 · ' + (room.name || '直播间'), '以下地址包含私有访问凭据，只交给你自己的播放器或 OBS。更改录制与监控请返回直播间操作。');
    const content = node('div', 'lw-access');
    content.append(paragraph('正在获取访问配置…'));
    el.append(content);
    const load = async () => {
      content.replaceChildren(paragraph('正在获取访问配置…'));
      try {
        const access = await request(roomPath(room) + '/access', {});
        if (dialog !== el) return;
        content.replaceChildren();
        if (access?.hls_url) content.append(copyField('HLS 播放地址', mediaURL(access.hls_url)));
        else content.append(paragraph('服务尚未提供 HLS 播放地址。', 'lw-error'));
        if (room.source_kind === 'obs') {
          for (const [key, label] of [['rtmp_server', 'OBS 推流服务器'], ['stream_key', 'OBS 推流密钥'], ['rtmp_publish_url', '完整推流地址']]) {
            if (access?.[key]) content.append(copyField(label, access[key]));
          }
          if (!access?.rtmp_server && !access?.rtmp_publish_url)
            content.append(paragraph('OBS 接入尚未配置。请在运行本服务的机器上配置自有 MediaMTX 接入服务。', 'lw-error'));
        }
      } catch (error) {
        if (dialog !== el) return;
        content.replaceChildren(paragraph(clean(error.message), 'lw-error'), button('重新获取', load));
      }
    };
    await load();
  }
  function replayFile(replay, download = false) {
    return mediaURL(download ? replay.download_url || base + 'replays/' + routeId(replay.id) + '/file?download=1'
      : replay.play_url || base + 'replays/' + routeId(replay.id) + '/file');
  }
  function uploadedReplay(replay) {
    return replay.room_id === 'uploaded' || replay.source_kind === 'upload' || replay.source_type === 'upload' ||
      Array.from(state.uploads.values()).some(task => task.replay?.id === replay.id);
  }
  function renderReplays(replays) {
    const panel = panels.replays;
    panel.replaceChildren(titleRow('录制回放', '归档完成的回放可反复播放、下载或重新推流。移除直播间不会移除已有回放。'));
    if (!replays.length) { panel.append(empty('还没有归档回放', '开启直播间录制后，已关闭的录制分段会在这里显示。连续录制可在停止后归档。')); return; }
    const list = node('div', 'lw-list');
    for (const replay of replays) {
      const card = node('article', 'lw-card lw-replay');
      card.dataset.replayId = str(replay.id);
      const head = node('div', 'lw-card-head'), text = node('div', 'lw-card-info');
      text.append(node('h3', '', replay.title || replay.filename || '录制回放'),
        paragraph(uploadedReplay(replay) ? '本机上传' : replay.room_name || '来源直播间已移除'));
      head.append(text, status(replay.status));
      card.append(head, paragraph(date(replay.created_at) + ' · ' + duration(replay.duration) + ' · ' + bytes(replay.bytes)));
      if (replay.filename) card.append(paragraph(replay.filename, 'lw-source'));
      if (replay.error) card.append(paragraph(clean(replay.error), 'lw-error'));
      const actions = node('div', 'lw-actions lw-card-footer');
      if (replay.status === 'ready') {
        actions.append(button('播放回放', () => {
          const el = openDialog('播放回放 · ' + (replay.title || replay.filename || '回放'), '播放已归档的原始文件。浏览器不支持的封装格式可下载后在本机打开。');
          const player = playerIn(el, false);
          Promise.resolve().then(() => player.source(replayFile(replay))).catch(error => player.fail(clean(error.message)));
        }));
        try {
          const link = node('a', 'ghost', '下载原文件');
          link.href = replayFile(replay, true);
          link.download = replay.filename || '';
          actions.append(link);
        } catch (error) { card.append(paragraph(error.message, 'lw-error')); }
        actions.append(button('重新推流', () => openPush(replay)));
      } else if (replay.status === 'archiving') card.append(paragraph('正在归档，完成后可播放、下载或重新推流。'));
      if (replay.status === 'error') actions.append(actionButton('重试归档', str(replay.id) + ':archive-retry',
        () => mutate(base + 'replays/' + routeId(replay.id) + '/retry', {}, '已提交归档重试，请等待归档结果。')));
      if (replay.status === 'upload_error') actions.append(actionButton('重试校验', str(replay.id) + ':upload-validate', async () => {
        await request(base + 'uploads/' + routeId(replay.id) + '/complete', {}, 65000);
        report('媒体校验已完成。'); await refresh(true);
      }));
      if (replay.status === 'uploading') card.append(paragraph('文件尚未上传完成，可在文件推流页继续。本页刷新后需重新选择文件；不需要的未完成文件可删除。'));
      const remove = button('删除回放', () => confirmDelete('删除回放', '将永久删除此回放文件，无法恢复。请先确认已保存需要的文件。',
        () => mutate(base + 'replays/' + routeId(replay.id) + '/delete', {}, '回放已删除。')));
      remove.disabled = ['archiving', 'validating'].includes(replay.status) ||
        Array.from(state.uploads.values()).some(task => str(task.session?.id) === str(replay.id) && task.busy);
      if (remove.disabled) remove.title = '文件处理期间暂不可删除';
      actions.append(remove);
      card.append(actions);
      list.append(card);
    }
    panel.append(list);
  }
  function renderPushes(pushes) {
    const panel = panels.pushes;
    const file = button('本机文件推流', () => openPush(null, 'file'), true);
    file.disabled = !isDesktop();
    panel.replaceChildren(titleRow('文件与回放推流', '任务显示服务确认的运行时长和输出流量；直播与循环推流没有固定完成百分比。',
      [button('上传本机文件', () => openUpload(), true), button('选择回放推流', () => openPush()), file]));
    if (!isDesktop()) panel.append(paragraph('可从电脑选择媒体文件上传到本服务，再单独设置推流目标。直接读取本机文件路径仅在桌面端提供。', 'lw-inline-note'));
    const uploads = node('section', 'lw-upload-tasks'); uploads.id = 'lw-upload-tasks'; panel.append(uploads);
    renderUploadTasks();
    if (!pushes.length) { panel.append(empty('暂无文件推流任务', '上传本机媒体文件或选择已归档回放，再添加推流目标。桌面端也可直接填写本机文件路径。')); return; }
    const list = node('div', 'lw-list');
    for (const push of pushes) {
      const card = node('article', 'lw-card');
      card.dataset.pushId = str(push.id);
      const head = node('div', 'lw-card-head'), text = node('div', 'lw-card-info');
      text.append(node('h3', '', push.name || '推流任务'), paragraph(push.source_name || '来源未提供'));
      head.append(text, status(push.status));
      card.append(head, paragraph(push.masked_url || '推流地址已隐藏', 'lw-source'), metrics(push));
      if (push.loop) card.append(paragraph('循环推流已开启，将持续运行直至手动停止。'));
      if (push.error) card.append(paragraph(clean(push.error), 'lw-error'));
      if (running(push.status)) card.append(actionButton('停止推流', str(push.id) + ':push-stop',
        () => mutate(base + 'pushes/' + routeId(push.id) + '/stop', {}, '停止推流操作已提交。')));
      list.append(card);
    }
    panel.append(list);
  }
  function uploadURL(value) {
    if (!value || typeof value !== 'string') throw new Error('服务未返回完整的上传地址。');
    const url = new URL(value, location.href);
    if (url.origin !== location.origin || !['http:', 'https:'].includes(url.protocol) || url.username || url.password)
      throw new Error('上传地址必须属于当前服务，未发送文件。');
    return url.href;
  }
  function uploadOffset(value, task) {
    const offset = Number(value);
    if (value == null || !Number.isSafeInteger(offset) || offset < 0 || offset > task.file.size)
      throw new Error('服务返回的上传进度无效，请重试。');
    return offset;
  }
  function uploadStatus(task) {
    return ({creating:'正在创建上传',uploading:'正在上传',pausing:'等待当前分块确认后暂停',paused:'已暂停',
      completing:'文件传输完成，正在加入回放库',ready:'上传完成，已加入回放库',error:'上传遇到错误，可重试'})[task.phase] || '等待上传';
  }
  function uploadProgress(task) {
    const box = node('div', 'lw-upload-progress');
    const progress = node('progress');
    progress.max = task.file.size || 1;
    progress.value = task.offset;
    progress.setAttribute('aria-label', task.file.name + ' 已确认上传进度');
    const percent = task.file.size ? Math.floor(task.offset / task.file.size * 1000) / 10 : 0;
    const phase = paragraph(uploadStatus(task), task.phase === 'error' ? 'lw-error' : 'lw-muted');
    phase.setAttribute('role', 'status');
    box.append(progress, paragraph('服务已确认 ' + bytes(task.offset) + ' / ' + bytes(task.file.size) + ' · ' + percent + '%'), phase);
    if (task.error) { const error = paragraph(clean(task.error), 'lw-error'); error.setAttribute('role', 'alert'); box.append(error); }
    return box;
  }
  function uploadActions(task) {
    const controls = node('div', 'lw-actions');
    if (task.busy && ['creating', 'uploading', 'pausing'].includes(task.phase)) {
      const pause = button(task.pause ? '正在暂停…' : '暂停上传', () => {
        task.pause = true; task.phase = 'pausing'; uploadChanged();
      });
      pause.disabled = task.pause;
      controls.append(pause);
    } else if (!task.busy && task.phase !== 'ready') controls.append(button(task.phase === 'error' ? '重试上传' : '继续上传', () => runUpload(task), true));
    if (task.phase === 'ready' && task.replay) {
      controls.append(button('查看回放', () => { closeDialog(); selectTab('replays'); refresh(true); }),
        button('设置推流目标', () => openPush(task.replay), true));
    }
    return controls;
  }
  function renderUploadTasks() {
    const list = document.getElementById('lw-upload-tasks');
    if (!list) return;
    list.replaceChildren();
    list.hidden = !state.uploads.size;
    if (!state.uploads.size) return;
    list.append(node('h3', '', '本机文件上传 · ' + state.uploads.size));
    for (const task of state.uploads.values()) {
      const card = node('article', 'lw-card lw-upload-task');
      card.dataset.uploadTask = task.key;
      const head = node('div', 'lw-card-head');
      head.append(node('h4', '', task.file.name), button('查看上传', () => openUpload(task)));
      card.append(head, uploadProgress(task), uploadActions(task));
      list.append(card);
    }
  }
  function uploadChanged() { renderUploadTasks(); if (uploadView) uploadView(); }
  async function runUpload(task) {
    if (task.busy || task.phase === 'ready') return;
    task.busy = true; task.pause = false; task.error = '';
    task.phase = task.session ? 'uploading' : 'creating';
    uploadChanged();
    try {
      if (!task.session) {
        const created = await request(base + 'uploads', {name: task.file.name, size: task.file.size});
        if (!created?.upload_id) throw new Error('服务未返回上传任务编号。');
        task.session = {id: created.upload_id, chunk: uploadURL(created.chunk_url), complete: uploadURL(created.complete_url),
          status: base + 'uploads/' + routeId(created.upload_id)};
        task.offset = uploadOffset(created.offset, task);
      } else {
        let confirmed = await request(task.session.status);
        while (confirmed?.status === 'validating') {
          task.phase = 'completing'; uploadChanged();
          await new Promise(resolve => setTimeout(resolve, 1500));
          confirmed = await request(task.session.status);
        }
        if (str(confirmed?.upload_id) !== str(task.session.id)) throw new Error('服务返回的上传编号不一致，未继续传输。');
        task.offset = uploadOffset(confirmed.offset, task);
      }
      const chunkSize = 4 * 1024 * 1024;
      while (task.offset < task.file.size && !task.pause) {
        task.phase = 'uploading'; uploadChanged();
        const offset = task.offset;
        const url = new URL(task.session.chunk);
        url.searchParams.set('offset', str(offset));
        const reply = await request(url.href, task.file.slice(offset, Math.min(task.file.size, offset + chunkSize)));
        if (str(reply?.upload_id) !== str(task.session.id)) throw new Error('服务返回的上传编号不一致，已暂停传输。');
        const acknowledged = uploadOffset(reply.offset, task);
        if (acknowledged <= offset) throw new Error('服务未确认分块进度，请重试。');
        task.offset = acknowledged;
        uploadChanged();
      }
      if (task.pause) { task.phase = 'paused'; return; }
      task.phase = 'completing'; uploadChanged();
      const replay = await request(task.session.complete, {}, 65000);
      if (!replay?.id || replay.status !== 'ready') throw new Error('文件已传输，服务尚未确认入库完成。请重试完成上传。');
      task.replay = replay; task.phase = 'ready';
      report(task.file.name + ' 上传完成，已加入回放库。可另行设置推流目标。');
      await refresh(true);
    } catch (error) { task.phase = 'error'; task.error = clean(error.message); }
    finally { task.busy = false; uploadChanged(); }
  }
  function openUpload(existing = null) {
    const el = openDialog('上传本机媒体文件', '文件仅上传到当前服务。选好后点击「开始上传」才会传输；不设固定总大小上限，以服务端可用磁盘为准。上传完成后需另行设置推流目标。');
    const picker = field('选择本机媒体文件', {type: 'file', accept: 'video/*,audio/*,.mkv,.ts,.flv,.m4v,.avi,.mov,.webm'});
    const form = node('form', 'lw-form'), details = node('div', 'lw-upload-view');
    const error = paragraph('', 'lw-error'); error.setAttribute('role', 'alert'); error.hidden = true;
    const start = button('开始上传', null, true); start.type = 'submit';
    const description = paragraph('关闭此面板后上传仍可继续，可在文件推流页查看或暂停。刷新或关闭网页会丢失本页续传状态，未完成的文件需重新选择并上传；已入库文件仍保留在回放库。', 'lw-inline-note');
    let task = existing;
    form.append(picker.wrap, error, details, start);
    el.append(description, form);
    const update = () => {
      if (dialog !== el) return;
      picker.wrap.hidden = Boolean(task);
      start.hidden = Boolean(task);
      details.replaceChildren();
      if (task) details.append(node('h3', '', task.file.name), uploadProgress(task), uploadActions(task));
      else if (picker.input.files[0]) details.append(paragraph(picker.input.files[0].name + ' · ' + bytes(picker.input.files[0].size)));
    };
    uploadView = update;
    disposeDialog = () => { if (uploadView === update) uploadView = null; };
    picker.input.addEventListener('change', () => { error.hidden = true; update(); });
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (task) return;
      const file = picker.input.files[0];
      if (!file || file.size === 0 || !Number.isSafeInteger(file.size)) {
        error.textContent = file?.size === 0 ? '所选文件为空，请选择含有媒体内容的文件。' : '请先选择本机媒体文件。';
        error.hidden = false; return;
      }
      task = {key: 'upload-' + (++serial), file, offset: 0, phase: 'creating', session: null, busy: false};
      state.uploads.set(task.key, task);
      runUpload(task);
    });
    update();
  }
  function openPush(replay = null, initial = 'replay') {
    const el = openDialog(replay ? '重新推流 · ' + (replay.title || replay.filename || '回放') : '新建文件推流', '推流直接发往你填写的目标地址。循环推流会持续运行，可在任务列表中停止。');
    const desktop = isDesktop();
    const sourceKind = field('文件来源', {tag: 'select'});
    const replayOption = node('option', '', '已保存的回放'); replayOption.value = 'replay'; sourceKind.input.append(replayOption);
    if (desktop && !replay) { const option = node('option', '', '本机文件路径'); option.value = 'file'; sourceKind.input.append(option); }
    sourceKind.input.value = desktop && !replay ? initial : 'replay';
    const replaySelect = field('选择回放', {tag: 'select', wide: true});
    const ready = replay ? [replay] : arr(state.data?.replays).filter(row => row.status === 'ready');
    for (const item of ready) {
      const option = node('option', '', item.title || item.filename || '录制回放');
      option.value = str(item.id); replaySelect.input.append(option);
    }
    const noReplays = paragraph('暂无可用回放，请等待录制归档完成。', 'lw-inline-note lw-wide');
    const local = field('本机媒体文件完整路径', {wide: true, placeholder: '例如：/Users/你的名字/Movies/video.mp4',
      hint: '由运行桌面应用的本机读取，不会通过浏览器上传文件。'});
    const targets = targetEditor();
    const loop = check('循环推流', false, '源文件结束后重新播放，直至手动停止。');
    const transcode = check('转码兼容模式', false, '增加本机 CPU 占用，可改善源格式兼容性。');
    let lockedSource = null, created = 0;
    const feedback = paragraph('', 'lw-muted lw-wide');
    feedback.setAttribute('role', 'status');
    feedback.hidden = true;
    const fields = formIn(el, '开始推流', async () => {
      const entries = targets.entries(true);
      let payload = {loop: loop.input.checked, transcode: transcode.input.checked};
      if (sourceKind.input.value === 'file') {
        if (!isDesktop()) throw new Error('本机文件路径推流仅在桌面端可用。');
        if (!local.input.value.trim()) throw new Error('请填写本机媒体文件的完整路径。');
        payload.local_path = local.input.value.trim();
      } else {
        if (!ready.length || !replaySelect.input.value) throw new Error('请先选择已归档完成的回放。');
        payload.replay_id = replay ? str(replay.id) : replaySelect.input.value;
      }
      if (lockedSource) payload = lockedSource;
      let current;
      const update = () => {
        feedback.hidden = false;
        feedback.textContent = '已创建 ' + created + ' / ' + entries.length + ' 个目标的推流任务；已创建部分不会重复提交。';
      };
      try {
        for (const entry of entries) {
          if (entry.row.submitted) continue;
          current = entry.value;
          await request(base + 'pushes', {...payload, targets: [current]});
          lockedSource = payload;
          for (const input of [sourceKind.input, replaySelect.input, local.input, loop.input, transcode.input]) input.disabled = true;
          targets.submitted(entry.row);
          created++;
          update();
          selectTab('pushes');
        }
        report('已创建 ' + created + ' 个目标的推流任务，请查看运行状态。');
      } catch (error) {
        update();
        report('已创建 ' + created + ' 个目标的推流任务，部分目标尚未完成。', true);
        throw new Error('目标「' + (current?.name || '未命名目标') + '」推流请求未完成：' + error.message +
          ' 已创建 ' + created + ' / ' + entries.length + ' 个目标的任务。已创建任务会保留，可在任务列表查看状态；再次点击仅提交尚未确认成功的目标。');
      } finally { await refresh(true); }
    });
    fields.classList.add('lw-form-grid');
    if (!replay) fields.append(sourceKind.wrap);
    fields.append(replaySelect.wrap, noReplays, local.wrap, loop.wrap, transcode.wrap, targets.el, feedback);
    const toggle = () => {
      const file = sourceKind.input.value === 'file';
      replaySelect.wrap.hidden = file;
      noReplays.hidden = file || ready.length > 0;
      local.wrap.hidden = !file;
    };
    sourceKind.input.addEventListener('change', toggle);
    toggle();
  }

  function obsSummary(data) {
    const view = node('div', 'lw-obs-status');
    if (!data) { view.append(paragraph('尚未查询 OBS 状态。保存配置不代表已连接。')); return view; }
    if (typeof data.connected === 'boolean') view.append(paragraph(data.connected ? 'OBS 已连接' : 'OBS 未连接', data.connected ? 'lw-good' : 'lw-error'));
    const output = value => {
      if (typeof value === 'boolean') return value;
      for (const key of ['outputActive', 'output_active', 'active']) if (typeof value?.[key] === 'boolean') return value[key];
      return null;
    };
    for (const [label, value] of [['直播输出', data.stream ?? data.stream_status ?? data.streaming], ['OBS 录制', data.record ?? data.record_status ?? data.recording]]) {
      const enabled = output(value);
      if (enabled !== null) view.append(paragraph(label + '：' + (enabled ? '运行中' : '已停止')));
      if (value && typeof value === 'object') view.append(metrics({seconds: value.outputDuration == null ? value.seconds : value.outputDuration / 1000,
        bytes_written: value.outputBytes ?? value.bytes_written}));
    }
    if (data.error) view.append(paragraph(clean(data.error), 'lw-error'));
    const detail = node('details', 'lw-obs-detail');
    const sanitized = JSON.stringify(data, (key, value) => /password|token|secret|stream_key/i.test(key) ? '••••' : typeof value === 'string' ? clean(value) : value, 2);
    detail.append(node('summary', '', '服务返回的输出状态'), node('pre', '', sanitized));
    view.append(detail);
    return view;
  }
  function renderObs(profiles) {
    const panel = panels.obs;
    panel.replaceChildren(titleRow('OBS 远程控制', '通过 obs-websocket 控制你配置的 OBS。「localhost」指运行本服务的机器，服务器部署时并非浏览器所在电脑。',
      [button('添加 OBS 配置', () => openObs(), true)]));
    panel.append(paragraph('先在 OBS 中启用 WebSocket 服务器并配置连接地址。OBS 接收直播推入的服务器与密钥，请在 OBS 类型直播间的「访问与复制」中获取。', 'lw-inline-note'));
    if (!profiles.length) { panel.append(empty('尚未配置 OBS', '添加连接地址与密码，再查询真实状态或执行直播、录制和源设置操作。')); return; }
    const list = node('div', 'lw-list');
    for (const profile of profiles) {
      const card = node('article', 'lw-card');
      card.dataset.obsId = str(profile.id);
      card.append(titleRow(profile.name || 'OBS 配置', clean(profile.url || '连接地址未提供')),
        paragraph(profile.configured ? '连接密码已保存；连接状态以查询结果为准。' : '未设置连接密码；连接状态以查询结果为准。'), obsSummary(state.obs.get(str(profile.id))));
      const controls = node('div', 'lw-actions');
      const path = base + 'obs/profiles/' + routeId(profile.id);
      controls.append(actionButton('查询状态', str(profile.id) + ':obs-status', async () => {
        const data = await request(path + '/status', {});
        state.obs.set(str(profile.id), data);
        report('OBS 状态已获取。');
      }));
      for (const [action, text] of [['start_stream', '开始 OBS 直播'], ['stop_stream', '停止 OBS 直播'],
        ['start_record', '开始 OBS 录制'], ['stop_record', '停止 OBS 录制']]) {
        controls.append(actionButton(text, str(profile.id) + ':' + action, async () => {
          const result = await request(path + '/action', {action});
          state.obs.delete(str(profile.id));
          report(text + '操作已提交，正在重新查询状态。');
          try { state.obs.set(str(profile.id), await request(path + '/status', {})); }
          catch (error) { report('OBS 操作已提交；状态查询失败：' + error.message, true); }
          return result;
        }));
      }
      controls.append(button('设置直播源', () => openObsSource(profile)), button('编辑配置', () => openObs(profile)),
        button('删除配置', () => confirmDelete('删除 OBS 配置', '将删除已保存的 OBS 连接配置。此操作不会向 OBS 发送停止直播或停止录制命令。',
          async () => { await mutate(path + '/delete', {}, 'OBS 配置已删除。'); state.obs.delete(str(profile.id)); })));
      card.append(controls);
      list.append(card);
    }
    panel.append(list);
  }
  function openObs(profile) {
    const el = openDialog(profile ? '编辑 OBS 配置' : '添加 OBS 配置', '连接由运行本服务的电脑或服务器发起。远程部署时，请填写该服务器可访问的 OBS 地址。密码只用于服务端连接，不会显示在配置列表。');
    const name = field('配置名称', {value: profile?.name || '', placeholder: '例如：我的电脑 OBS'});
    const url = field('obs-websocket 地址', {value: profile?.url || 'ws://127.0.0.1:4455', required: true,
      placeholder: 'ws://127.0.0.1:4455'});
    const password = field('WebSocket 密码', {type: 'password', autoComplete: 'new-password',
      hint: profile ? '留空保留已有密码；密码不会从服务端返回。' : '填写 OBS WebSocket 服务器中设置的密码；未设密码可留空。'});
    const fields = formIn(el, '保存 OBS 配置', async () => {
      let parsed;
      try { parsed = new URL(url.input.value.trim()); } catch { /* Validate below. */ }
      if (!parsed || !['ws:', 'wss:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password)
        throw new Error('请填写有效的 ws:// 或 wss:// 地址，密码请单独填写。');
      const payload = {name: name.input.value.trim(), url: url.input.value.trim()};
      if (profile) payload.id = profile.id;
      if (password.input.value) payload.password = remember(password.input.value);
      await mutate(base + 'obs/profiles', payload, 'OBS 配置已保存，可查询连接状态。');
      if (profile) {
        state.obs.delete(str(profile.id));
        renderObs(arr(state.data?.obs_profiles));
      }
      selectTab('obs');
    });
    fields.append(name.wrap, url.wrap, password.wrap);
  }
  function openObsSource(profile) {
    const el = openDialog('设置 OBS 直播源', '填写 OBS 中要设置的输入源名称。服务将使用所选直播间的私有访问地址。');
    const rooms = arr(state.data?.rooms);
    const room = field('直播间', {tag: 'select'});
    for (const item of rooms) { const option = node('option', '', item.name || item.source || '直播间'); option.value = str(item.id); room.input.append(option); }
    const input = field('OBS 输入源名称', {required: true, placeholder: '填写 OBS 中的输入源名称'});
    const fields = formIn(el, '设置直播源', async () => {
      if (!rooms.length || !room.input.value) throw new Error('请先添加直播间。');
      await request(base + 'obs/profiles/' + routeId(profile.id) + '/action', {
        action: 'set_source', room_id: room.input.value, input_name: input.input.value.trim(),
      });
      report('已提交 OBS 直播源设置。');
    });
    fields.append(room.wrap, input.wrap);
    if (!rooms.length) fields.append(paragraph('暂无直播间，请先添加平台直播间或 OBS 接入房间。', 'lw-inline-note'));
  }
  function renderParsed() {
    parsedBox.replaceChildren();
    parsedBox.hidden = !state.parsed;
    if (!state.parsed) return;
    const text = node('div');
    text.append(node('strong', '', '已解析 · ' + (state.parsed.title || state.parsed.name || '直播间')),
      paragraph('可将本次来源加入工作台，持续监控或录制。'));
    parsedBox.append(text, button('添加到直播间', () => openRoom(null, state.parsed), true),
      button('忽略', () => { state.parsed = null; renderParsed(); }));
  }
  function updateVisibility() {
    const wasActive = active;
    active = document.body.classList.contains('live');
    root.hidden = !active;
    if (!active) { clearTimeout(state.timer); closeDialog(); }
    else if (!wasActive) refresh();
    else if (state.data) renderPushes(state.data.pushes);
  }
  function boot() {
    if (root) return;
    const workbench = document.querySelector('.workbench');
    if (!workbench) return;
    root = node('section', 'lw-workspace');
    root.id = 'live-workspace';
    root.hidden = true;
    root.setAttribute('aria-labelledby', 'lw-title');
    const header = node('header', 'lw-header');
    const heading = node('div');
    heading.append(node('span', 'lw-eyebrow', 'LIVE WORKSPACE'));
    const title = node('h2', '', '直播工作台'); title.id = 'lw-title';
    heading.append(title, paragraph('直播监控、录制、独立转推与回放，统一管理。'));
    const controls = node('div', 'lw-refresh');
    refreshButton = button('刷新状态', () => refresh(true));
    const auto = check('自动刷新', true);
    auto.input.addEventListener('change', () => { state.auto = auto.input.checked; schedule(); });
    sync = paragraph('尚未同步服务状态', 'lw-sync');
    sync.setAttribute('role', 'status');
    controls.append(refreshButton, auto.wrap, sync);
    header.append(heading, controls);
    notice = node('div', 'lw-notice'); notice.hidden = true;
    notice.setAttribute('aria-live', 'polite');
    parsedBox = node('div', 'lw-parsed'); parsedBox.hidden = true;
    health = node('div', 'lw-health');
    summary = node('div', 'lw-summary');
    nav = node('div', 'lw-tabs');
    nav.setAttribute('role', 'tablist');
    nav.setAttribute('aria-label', '直播工作台栏目');
    panels = {};
    const shell = node('div', 'lw-shell');
    for (const [key, text] of [['rooms', '直播间'], ['replays', '录制回放'], ['pushes', '文件推流'], ['obs', 'OBS 控制']]) {
      const tab = button('', () => selectTab(key));
      tab.id = 'lw-tab-' + key; tab.dataset.tab = key;
      tab.setAttribute('role', 'tab'); tab.setAttribute('aria-controls', 'lw-panel-' + key);
      tab.append(node('span', '', text), node('span', 'lw-count', '0'));
      nav.append(tab);
      const panel = node('section', 'lw-panel'); panel.id = 'lw-panel-' + key;
      panel.setAttribute('role', 'tabpanel'); panel.setAttribute('aria-labelledby', tab.id);
      panel.tabIndex = 0;
      panels[key] = panel; shell.append(panel);
    }
    nav.addEventListener('keydown', event => {
      const tabs = Array.from(nav.children), index = tabs.indexOf(document.activeElement);
      if (index < 0) return;
      const delta = {ArrowRight: 1, ArrowLeft: -1}[event.key];
      if (delta || ['Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + delta + tabs.length) % tabs.length;
        selectTab(tabs[next].dataset.tab, true);
      }
    });
    root.append(header, parsedBox, notice, health, summary, nav, shell);
    workbench.append(root);
    render(); renderParsed();
    new MutationObserver(updateVisibility).observe(document.body, {attributes: true, attributeFilter: ['class']});
    document.addEventListener('visibilitychange', () => { if (!document.hidden && active) refresh(); else clearTimeout(state.timer); });
    window.addEventListener('focus', () => { if (active && state.auto) refresh(); });
    updateVisibility();
  }
  window.addEventListener('xdownload:live-result', event => {
    state.parsed = event.detail?.success ? event.detail.data : event.detail;
    if (root) renderParsed();
  });
  window.liveWorkspaceAdd = detail => {
    if (!root) boot();
    if (!root) return;
    if (!document.body.classList.contains('live')) {
      const mode = document.getElementById('mode-live');
      if (mode) mode.click();
      else document.body.classList.add('live');
    }
    updateVisibility();
    openRoom(null, detail?.success ? detail.data : detail || state.parsed);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, {once: true});
  else boot();
})();
