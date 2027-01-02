// Workbench controls. A run owns its AbortController and all its results.
const singleTab = byId('single-mode');
const batchTab = byId('batch-mode');
const batchInput = byId('batch-urls');
const pending = byId('pending');
const cancelParse = byId('cancel-parse');
const welcome = byId('welcome');
const batchPanel = byId('batch-results');
const historyDialog = byId('history-dialog');
const historyKey = 'x-download:recent:' + (memberId ? memberId + ':' + account : 'local');
const batchLimit = 10;
let batch = false;
let videoDraft = '', liveDraft = '';
let activeRun = null;
let completed = [];
let recent = readHistory();

for (const button of document.querySelectorAll('[data-dismiss]')) {
  button.onclick = () => button.closest('dialog').close();
}
byId('help-open').onclick = () => byId('help-dialog').showModal();
byId('service-status').onclick = () => byId('service-dialog').showModal();
byId('check-status').onclick = async event => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = '检查中…';
  await loadHealth();
  button.disabled = false;
  button.textContent = '重新检查';
};
if (memberId) {
  const menu = byId('account-menu');
  const actions = byId('account-actions');
  function toggleMenu(open) {
    actions.hidden = !open;
    menu.setAttribute('aria-expanded', String(open));
  }
  menu.onclick = () => toggleMenu(actions.hidden);
  document.addEventListener('click', e => {
    if (!menu.contains(e.target)) toggleMenu(false);
  });
  document.addEventListener('focusin', e => {
    if (!e.target.closest('.userbar')) toggleMenu(false);
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !actions.hidden) { toggleMenu(false); menu.focus(); }
  });
  byId('password-dialog').addEventListener('close', () => menu.focus());
}

const platformToggle = byId('platform-toggle');
platformToggle.onclick = () => drawPlatforms(platformToggle.getAttribute('aria-expanded') !== 'true');
function drawPlatforms(expanded = false) {
  const items = parseMode === 'live' ? platforms.live : platforms.works;
  const visible = expanded ? items : items.slice(0, 9);
  byId('platform-count').textContent = items.length + ' 个';
  platformToggle.hidden = items.length <= 9;
  platformToggle.setAttribute('aria-expanded', String(expanded));
  platformToggle.querySelector('span').textContent = expanded ? '收起' : '查看全部';
  byId('platform-list').replaceChildren(...visible.map(item => {
    const tile = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('aria-haspopup', 'dialog');
    button.title = '查看' + item.label + '链接说明';
    button.innerHTML = '<span class="platform-mark">' + item.mark + '</span><span>' + item.label + '</span>';
    button.onclick = () => {
      const live = parseMode === 'live';
      byId('platform-title').innerHTML = item.mark + item.label;
      byId('platform-domains').textContent = item.hosts.join('、');
      byId('platform-guide').textContent = item.id === 'douyin' && live ? '支持直播间、App 分享链接，以及已打开直播间的抖音搜索结果。可复制各档 FLV、HLS 到 VLC、PotPlayer、IINA 或 OBS。'
        : live ? '打开正在直播的房间，用分享菜单复制直播间链接，粘贴后点「解析直播」。'
        : item.id === 'wechat_channels' ? '打开视频号作品，从分享菜单复制公开链接。支持 weixin.qq.com/sph/ 短链和微信官方预览链接。部分作品只提供封面，可打开官方页面扫码观看。'
        : item.material ? window.studio.guide(item.id)
        : memberId && item.id === 'youtube' ? '本站直接访问 YouTube。若来源要求登录或验证，本站会说明原因。'
        : '进入具体作品，从分享菜单复制公开链接，粘贴到单条解析框。请使用作品页面，避免粘贴个人主页或搜索结果。';
      byId('platform-dialog').showModal();
    };
    tile.append(button);
    return tile;
  }));
}
byId('focus-link').onclick = () => { byId('platform-dialog').close(); currentInput().focus(); };

// Check the original Channels path before normalization. Leave stream URLs intact.
function submittedLinks(text, live = false) {
  const found = new Set();
  const separated = text.replace(/[,;](?=https?:\/\/)/gi, ' ');
  const matches = separated.match(/https?:\/\/[^\s<>"“”‘’【】《》，。！？；、（）\u200b]+/gi) || [];
  for (let raw of matches) {
    if (text.trim() !== raw) raw = raw.replace(/[.,;!\])'。]+$/, '');
    if (raw.length > 8192 || /[\\\x00-\x1f]/.test(raw)) continue;
    try {
      const url = new URL(raw);
      if (url.username || url.password || !url.hostname) continue;
      found.add(live ? raw : normalizeSubmittedUrl(raw));
    } catch { /* Ignore malformed links in share text. */ }
  }
  return [...found];
}

function youtubeVideoId(u) {
  if (u.port || u.username || u.password) return '';
  const path = u.pathname.replace(/\/$/, '');
  const ids = u.searchParams.getAll('v');
  let id;
  if (u.hostname === 'youtu.be' && !ids.length) id = path.slice(1);
  else if (['www.youtube.com', 'youtube.com', 'm.youtube.com', 'music.youtube.com'].includes(u.hostname)) {
    if (path === '/watch' && ids.length === 1) id = ids[0];
    else if (!ids.length) id = path.match(/^\/(?:shorts|live|embed)\/([\w-]+)$/)?.[1];
  }
  return id && /^[\w-]{11}$/.test(id) ? id : '';
}

// Store only recognizable public page IDs. Never store media URLs, titles,
// headers, share copy, credentials or signed queries.
function publicPage(value) {
  if (typeof value !== 'string' || value.length > 8192) return '';
  const platform = platforms.find(value);
  if (!platform) return '';
  const u = new URL(value);
  if (!/^https?:$/.test(u.protocol) || u.username || u.password || u.port) return '';
  const path = u.pathname.replace(/\/+$/, '');
  if (isChannelsShare(value)) {
    return 'https://weixin.qq.com/sph/' + channelsShareId(value);
  }
  if (platform.id === 'youtube') {
    const id = u.hostname === 'youtu.be' ? path.slice(1) : path === '/watch' ? u.searchParams.get('v') :
      path.match(/^\/(?:shorts|live|embed)\/([\w-]+)$/)?.[1];
    return id && /^[\w-]{6,20}$/.test(id) ? 'https://youtu.be/' + id : '';
  }
  const paths = {
    douyin: /^\/(?:video\/\d+|note\/\d+|[\w-]{5,25})$/,
    bilibili: /^\/(?:video\/(?:BV\w+|av\d+)|[\w-]{5,20})$/,
    kuaishou: /^\/(?:short-video\/)?[\w-]{5,32}$/,
    twitter: /^\/\w+\/status\/\d+$/,
    tiktok: /^\/(?:@[\w.-]+\/(?:video|photo)\/\d+|(?:t\/)?[\w-]{5,25})$/,
    instagram: /^\/(?:p|reel|tv)\/[\w-]+$/,
    twitch: /^\/(?:videos\/\d+|\w+\/clip\/[\w-]+)$/,
    facebook: /^\/(?:reel|\w+\/videos)\/\d+$/,
    kick: /^\/[\w-]+\/videos\/[\w-]+$/,
    dailymotion: /^\/video\/\w+$/,
    chzzk: /^\/video\/\d+$/,
    twitcasting: /^\/[\w-]+\/movie\/\d+$/,
    soop: /^\/player\/\d+$/,
    douyu: /^\/show\/[\w-]+$/,
    huya: /^\/play\/\d+\.html$/,
  };
  if (!paths[platform.id]?.test(path)) return '';
  const page = platform.id === 'bilibili' ? u.searchParams.get('p') : null;
  return 'https://' + u.hostname + path + (page && /^\d+$/.test(page) ? '?p=' + page : '');
}

function readHistory() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(historyKey));
    if (Array.isArray(saved)) return saved.filter(url => url && publicPage(url) === url).slice(0, 20);
  } catch { /* A webview may not grant session storage. */ }
  return [];
}
function remember(url) {
  const clean = publicPage(url);
  if (!clean) return;
  recent = [clean, ...recent.filter(entry => entry !== clean)].slice(0, 20);
  updateHistoryCount();
  try { sessionStorage.setItem(historyKey, JSON.stringify(recent)); } catch {}
}
function clearHistory() {
  recent = [];
  updateHistoryCount();
  try { sessionStorage.removeItem(historyKey); } catch {}
}
function updateHistoryCount() {
  const count = byId('history-count');
  count.hidden = !recent.length;
  count.textContent = recent.length || '';
}
function showHistory() {
  const list = byId('history-list');
  list.textContent = recent.length ? '' : '暂无解析记录';
  byId('history-clear').hidden = !recent.length;
  for (const url of recent) {
    const p = platforms.find(url);
    const button = document.createElement('button');
    button.type = 'button';
    button.innerHTML = p.mark + '<span><strong>' + p.label + '</strong><small>' + escapeHtml(url) + '</small></span>' + icon('arrow');
    button.onclick = () => {
      historyDialog.close();
      fillSingle(url);
      urlEl.focus();
    };
    list.append(button);
  }
}
byId('history-open').onclick = () => { showHistory(); historyDialog.showModal(); };
byId('history-clear').onclick = () => { clearHistory(); showHistory(); historyDialog.querySelector('[data-dismiss]').focus(); };

function currentInput() { return batch ? batchInput : urlEl; }
function links() { return submittedLinks(currentInput().value, parseMode === 'live'); }

function updateParseHint() {
  const live = parseMode === 'live';
  const input = currentInput();
  const urls = links();
  const count = urls.length;
  const source = urls[0];
  const channels = urls.some(isChannelsShare);
  const hint = byId('parse-hint');
  if (!parsing) go.innerHTML = (live ? '解析直播' : '开始解析') + icon('arrow');
  byId('clear-input').hidden = !input.value;
  pasteButton.hidden = Boolean(input.value) || !canPaste;
  byId('headline').textContent = live ? '直播预览与录制' : '视频与图集解析';
  byId('subtitle').textContent = live ? '复制 FLV / HLS 地址，预览或录制直播' : '选择清晰度，保存喜欢的作品';
  const status = byId('link-status');
  const platform = count === 1 && platforms.find(source);
  const unknown = memberId && !live && !batch && count === 1 && !platforms.works.includes(platform);
  const invalidShare = memberId && !live && !batch && platform?.id === 'wechat_channels' && !channels;
  const invalid = input.value.trim() && (!count || count > (batch ? batchLimit : 1) || unknown || invalidShare);
  status.dataset.state = invalid ? 'warn' : count ? 'ready' : 'idle';
  status.querySelector('use').setAttribute('href', invalid || !count ? '#i-info' : '#i-check');
  byId('identified').textContent = unknown ? '暂不支持这个平台' : invalidShare ? '未识别到视频号作品'
    : count ? '已识别 ' + count + ' 条链接' + (platform ? ' · ' + platform.label : '')
    : input.value.trim() ? '未识别到链接' : live ? (memberId ? '仅支持公开直播间' : '也可以粘贴直播分享文案')
    : batch ? '每批最多 10 条，自动去重' : memberId ? '粘贴单条公开链接后自动解析' : '也可以粘贴整段分享文案';
  byId('shortcut').textContent = batch ? '按 Ctrl / ⌘ + Enter 解析' : '按 Enter 键解析';
  const notes = [];
  if (live && (source || !memberId)) {
    notes.push(channels ? '这是视频号作品分享链接，请切换至「解析工作台」。'
      : platform ? '已识别' + platform.label + '链接，解析后可查看开播状态和可用线路。'
      : memberId ? '请使用下方支持平台的公开直播间链接。' : '支持 M3U8 或 FLV 直播流地址。');
  } else if (invalidShare) {
    notes.push('请在视频号作品里重新复制完整分享链接，通常包含 /sph/。');
  } else if (unknown) {
    notes.push('请使用下方支持平台的公开作品链接。');
  } else if (channels) {
    notes.push('视频号仅直连微信。若微信只提供封面，会显示作品信息和原因。');
  } else if (!live && memberId && count) {
    notes.push('由本站直接访问来源平台，不转交第三方解析网站。');
  }
  if (!batch && count > 1) notes.push(live ? '直播间请一次粘贴一条链接。' : '已识别多条链接，请切换到「批量解析」。');
  if (batch && count > batchLimit) notes.push('每批最多 10 条，请减少链接后再解析。');
  hint.textContent = notes.join(' ');
  hint.hidden = !notes.length || (!live && completed.length > 0);
}

function setTab(button, active) {
  button.classList.toggle('active', active);
  button.setAttribute('aria-pressed', String(active));
}
function resetView() {
  document.body.classList.remove('viewing');
  cancelPaste();
  if (activeRun) endRun(true);
  completed = [];
  byId('batch-list').replaceChildren();
  batchPanel.hidden = true;
  msg.replaceChildren();
  clearPreview();
  welcome.hidden = fileMode;
  updateParseHint();
}
function setParseMode(mode, multi = false) {
  if (parsing) return;
  if (mode === parseMode && multi === batch) {
    if (document.body.classList.contains('viewing')) resetView();
    return;
  }
  if (multi && !batchInput.value && parseMode === 'video') batchInput.value = urlEl.value;
  const live = mode === 'live';
  if (mode !== parseMode) {
    if (live) { videoDraft = urlEl.value; urlEl.value = liveDraft; }
    else { liveDraft = urlEl.value; urlEl.value = videoDraft; }
  }
  document.body.classList.toggle('live', live);
  batch = !live && multi;
  parseMode = mode;
  setTab(modeVideo, !live);
  setTab(modeLive, live);
  setTab(singleTab, !batch);
  setTab(batchTab, batch);
  singleTab.parentElement.hidden = live;
  workspaceTitle.hidden = !live;
  urlEl.hidden = batch;
  batchInput.hidden = !batch;
  form.classList.toggle('batch', batch);
  urlEl.placeholder = !live ? workPlaceholder : memberId ? '粘贴直播间链接或分享文案' : '粘贴直播间链接或直播流地址';
  urlEl.setAttribute('aria-label', live ? '直播间链接' : '作品链接');
  drawPlatforms();
  resetView();
}
function fillSingle(value) {
  setParseMode('video');
  urlEl.value = value;
  resetView();
}
modeVideo.onclick = singleTab.onclick = () => setParseMode('video');
modeLive.onclick = () => setParseMode('live');
batchTab.onclick = () => setParseMode('video', true);
byId('clear-input').onclick = () => { currentInput().value = ''; resetView(); currentInput().focus(); };
// Reading the clipboard is always user-initiated. A delayed permission prompt
// must not replace a newer edit, submit a link or carry over to another mode.
const pasteButton = byId('paste-input');
const pasteNote = byId('paste-note');
let canPaste = false;
try { canPaste = typeof navigator.clipboard?.readText === 'function'; } catch { /* Unsupported webview. */ }
let pendingPaste = null;
function cancelPaste() {
  pendingPaste = null;
  pasteButton.disabled = false;
  pasteNote.hidden = true;
  pasteNote.textContent = '';
}
pasteButton.onclick = async () => {
  const input = currentInput();
  if (input.value || parsing || pendingPaste) return;
  const request = pendingPaste = {};
  pasteButton.disabled = true;
  let text;
  try { text = await navigator.clipboard.readText(); } catch { /* Use the system paste command below. */ }
  if (request !== pendingPaste) return;
  cancelPaste();
  if (input !== currentInput() || input.value || parsing || document.querySelector('dialog[open]')) return;
  const clean = batch ? text : text?.replace(/[\r\n]+/g, ' ');
  if (clean?.trim() && clean.length <= input.maxLength) {
    input.value = clean;
    resetView();
    parseSinglePaste(input);
  } else {
    pasteNote.textContent = clean?.length > input.maxLength ? '分享文案过长，请只粘贴作品链接。'
      : '请在输入框里长按粘贴，或使用 Ctrl / ⌘ + V。';
    pasteNote.hidden = false;
  }
  input.focus();
};
for (const input of [urlEl, batchInput]) input.addEventListener('input', resetView);
function parseSinglePaste(input) {
  if (!memberId || input !== urlEl || batch || parsing) return;
  const urls = links();
  if (urls.length !== 1) return;
  const platform = platforms.find(urls[0]);
  if (parseMode === 'live') {
    if (platforms.live.includes(platform)) form.requestSubmit();
    return;
  }
  if (!platforms.works.includes(platform) || (platform.id === 'wechat_channels' && !isChannelsShare(urls[0]))) return;
  form.requestSubmit();
}
urlEl.addEventListener('paste', event => {
  const text = event.clipboardData?.getData('text/plain');
  // Only auto-submit an intentional whole-field paste, never a partial edit.
  const whole = urlEl.selectionStart === 0 && urlEl.selectionEnd === urlEl.value.length;
  const auto = whole && memberId && !batch;
  if (!text || (!auto && !/[\r\n]/.test(text))) return;
  event.preventDefault();
  const clean = text.replace(/[\r\n]+/g, ' ');
  if (urlEl.value.length + clean.length - (urlEl.selectionEnd - urlEl.selectionStart) > urlEl.maxLength) {
    showError('分享文案过长', '请只粘贴需要解析的链接。');
    return;
  }
  urlEl.setRangeText(clean, urlEl.selectionStart, urlEl.selectionEnd, 'end');
  resetView();
  if (auto) parseSinglePaste(urlEl);
});
batchInput.onkeydown = event => {
  if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault();
    form.requestSubmit();
  }
};
form.onsubmit = event => { event.preventDefault(); submitParse(); };

function showError(title, detail) {
  msg.innerHTML = '<div class="notice error"><strong>' + escapeHtml(title) + '</strong>' + escapeHtml(detail) + '</div>';
}

function displayEntry(entry) {
  msg.replaceChildren();
  clearPreview();
  welcome.hidden = true;
  if (batch) {
    for (const [i, button] of [...byId('batch-list').children].entries()) setTab(button, completed[i] === entry);
  }
  const {reply, source} = entry;
  try {
    if (reply.success) {
      if (parseMode === 'live') renderLive(reply.data);
      else if (memberId && reply.data.material) window.studio.render(reply.data, entry);
      else render(reply.data, entry);
    } else if (isChannelsShare(source) && reply.preview_url === 'https://channels.weixin.qq.com/finder-preview/pages/sph?id=' + channelsShareId(source)) {
      showPublicPreview(entry, 'wechat');
    } else if (memberId && parseMode === 'video' && reply.error_code?.startsWith('youtube_') &&
               /^https:\/\/youtu\.be\/[\w-]{11}$/.test(reply.preview_url) && reply.preview_url === publicPage(source)) {
      showPublicPreview(entry, 'youtube');
    } else {
      const liveErrors = {offline:'当前未开播', replay:'正在轮播', vod:'这是点播或回放', busy:'访问频率受限', restricted:'观看受限', network:'直播间连接失败', unsupported:'未识别直播间'};
      showError((parseMode === 'live' && liveErrors[reply.code]) || '暂时无法完成解析', reply.error || '请检查链接或稍后重试。');
    }
  } catch (err) {
    clearPreview();
    showError('无法显示作品', err.message || '请重新解析。');
  }
}

function setExpanded(expanded) {
  const toggle = byId('batch-toggle');
  toggle.hidden = completed.length <= 4;
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.textContent = expanded ? '收起列表' : '展开全部 ' + completed.length + ' 条';
  const buttons = [...byId('batch-list').children];
  const selected = buttons.findIndex(button => button.classList.contains('active'));
  buttons.forEach((button, i) => {
    button.hidden = !expanded && i >= (selected >= 4 ? 3 : 4) && i !== selected;
  });
}
byId('batch-toggle').onclick = event => setExpanded(event.currentTarget.getAttribute('aria-expanded') !== 'true');

function showBatch(focusEntry, cancelled) {
  batchPanel.hidden = false;
  const succeeded = completed.filter(entry => entry.reply.success).length;
  byId('batch-summary').textContent = (cancelled ? '已取消 · ' : '') + succeeded + ' / ' + completed.length + ' 条成功';
  byId('batch-list').replaceChildren(...completed.map((entry, index) => {
    const button = document.createElement('button');
    const item = entry.reply.data;
    const platform = platforms.find(entry.source);
    button.type = 'button';
    button.className = 'batch-item';
    const label = item?.title || item?.desc || entry.source;
    const status = entry.reply.success ? '可预览'
      : ['youtube_verification', 'wechat_restricted', 'wechat_limited'].includes(entry.reply.error_code) ? '访问受限'
      : entry.reply.error_code === 'wechat_no_video' && item?.thumbnail ? '仅封面'
      : ['wechat_no_video', 'youtube_no_formats'].includes(entry.reply.error_code) ? '无视频' : '未成功';
    button.innerHTML = '<span>' + (index + 1) + '</span>' + (platform?.mark || icon('link')) +
      '<span class="item-title">' + escapeHtml(label) + '</span><small>' + status + '</small>';
    button.onclick = () => displayEntry(entry);
    return button;
  }));
  displayEntry(focusEntry || completed.find(entry => entry.reply.success) || completed[0]);
  setExpanded(false);
}

function startRun(busy) {
  clearPreview();
  msg.replaceChildren();
  welcome.hidden = batchPanel.hidden = true;
  document.body.classList.add('viewing');
  pending.hidden = false;
  parsing = true;
  form.setAttribute('aria-busy', 'true');
  for (const control of [modeVideo, modeLive, singleTab, batchTab, go, byId('history-open')]) control.disabled = true;
  busy.innerHTML = '<span class="spinner" aria-hidden="true"></span>解析中';
  activeRun = new AbortController();
  return activeRun;
}
function endRun(aborted = false) {
  if (aborted) activeRun?.abort();
  activeRun = null;
  parsing = false;
  form.removeAttribute('aria-busy');
  pending.hidden = true;
  for (const control of [modeVideo, modeLive, singleTab, batchTab, go, byId('history-open')]) control.disabled = false;
  updateParseHint();
}
cancelParse.onclick = () => {
  endRun(true);
  if (batch && completed.length) showBatch(null, true);
  else { document.body.classList.remove('viewing'); welcome.hidden = false; }
  currentInput().focus({preventScroll:true});
};

async function requestParse(source, run, refresh) {
  const live = parseMode === 'live';
  const payload = {url: source};
  if (refresh) payload.refresh = true;
  let response;
  try {
    response = await apiFetch(live ? '/api/live/parse' : '/api/parse', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload), signal: run.signal,
    });
    return await readJsonResponse(response);
  } catch (error) {
    if (!response && activeRun === run) showConnectionHelp();
    return {success:false, error:response ? error.message : '无法连接解析服务，请检查网络后重试。'};
  }
}

function douyinLivePage(source) {
  if (platforms.find(source)?.id !== 'douyin') return false;
  const {hostname, pathname, searchParams} = new URL(source);
  if (hostname === 'live.douyin.com') return /^\/[\w.-]+\/?$/.test(pathname);
  if (['douyin.com', 'www.douyin.com'].includes(hostname) && pathname.startsWith('/search/')) {
    return !searchParams.has('modal_id') && !searchParams.has('aweme_id') &&
      searchParams.getAll('live_web_rid').length === 1 && /^[\w.-]+$/.test(searchParams.get('live_web_rid'));
  }
  return /\/(?:webcast\/reflow|share\/live)\/\d+\/?$/.test(pathname) || /\/live\/[\w.-]+\/?$/.test(pathname);
}

async function submitParse({retry = null} = {}) {
  if (fileMode || parsing) return;
  cancelPaste();
  const current = links();
  if (retry && (!completed.includes(retry) || !current.includes(retry.source) ||
      (!batch && (current.length !== 1 || urlEl.value !== retry.source)))) return;
  if (memberId && !retry && !batch && parseMode === 'video' && current.length === 1 && douyinLivePage(current[0])) {
    urlEl.value = '';
    setParseMode('live');
    urlEl.value = current[0];
  }
  const queue = retry ? [retry.source] : current;
  const live = parseMode === 'live';
  if (retry && (live || retry.reply.success)) return;
  if (!queue.length || (!batch && queue.length !== 1) || queue.length > batchLimit) {
    showError(!queue.length ? '没有找到可用链接' : '链接数量过多', !queue.length ? '请粘贴包含 http:// 或 https:// 的公开链接。'
      : live ? '一次只能解析一个直播间。' : batch ? '一次最多解析 10 条，请分批提交。' : '请切换到「批量解析」再提交。');
    currentInput().focus();
    return;
  }
  if (!batch) urlEl.value = queue[0];
  // A previous failure must not cover the next work's controls on a phone.
  // Keep active or disconnected transfers available for reconnection.
  if (activeDownloadState === 'error') progressPanel.hidden = true;
  const refresh = refreshNextParse || result.classList.contains('channels-video');
  if (!retry) completed = [];
  const run = startRun(go);
  const original = currentInput().value;
  for (const [index, source] of queue.entries()) {
    byId('pending-title').textContent = live ? '正在获取直播间信息' : '正在获取作品信息';
    byId('pending-detail').textContent = batch && !retry ? '第 ' + (index + 1) + ' / ' + queue.length + ' 条 · 已完成 ' + completed.length + ' 条' : '等待平台响应，稍后即可预览';
    const reply = await requestParse(source, run, Boolean(retry) || (refresh && !batch));
    // Ignore a late response even if the transport ignored abort() and a new
    // submission of the same link has already finished.
    if (run !== activeRun) return;
    if (currentInput().value !== original) { resetView(); return; }
    const data = reply && typeof reply === 'object' ? reply : {success:false, error:'服务返回了无法识别的数据'};
    if (memberId && !live && !batch && data.error_code === 'douyin_live_share' &&
        typeof data.live_source === 'string' && douyinLivePage(data.live_source)) {
      endRun();
      urlEl.value = '';
      setParseMode('live');
      urlEl.value = data.live_source;
      return submitParse();
    }
    if (retry) retry.reply = data;
    else completed.push({source, reply:data});
    if (!live && data.success) remember(source);
    if (data.success && !connection.hidden) loadHealth();
  }
  const refocus = document.activeElement === cancelParse;
  endRun();
  if (batch) showBatch(retry);
  else displayEntry(completed[0]);
  if (refocus) go.focus({preventScroll:true});
}

drawPlatforms();
updateHistoryCount();
updateParseHint();
loadHealth();

// Copy the address actually returned for this quality. Changing preview lines is independent.
function renderStreamLinks(groups, container) {
  const list = document.createElement('section');
  list.className = 'stream-links';
  list.innerHTML = '<h3>直播流地址</h3><p>复制到 VLC、PotPlayer、IINA 或 OBS。链接过期后请重新解析。</p>';
  for (const group of groups) {
    const lines = group.lines.filter(f => ['flv', 'hls'].includes(f.protocol) && /^https?:\/\//.test(f.url));
    if (!lines.length) continue;
    const first = lines[0];
    const row = document.createElement('div');
    row.className = 'stream-row';
    const summary = [first.width && first.height && first.width + '×' + first.height,
      first.fps && first.fps + ' fps', first.bitrate && (first.bitrate / 1e6).toFixed(1) + ' Mbps', first.line].filter(Boolean);
    row.innerHTML = '<div><strong>' + escapeHtml(group.label) + '</strong><small>' + escapeHtml(summary.join(' · ')) + '</small></div>';
    for (const proto of ['flv', 'hls']) {
      const items = lines.filter(item => item.protocol === proto);
      for (const [index, item] of items.entries()) {
        const button = document.createElement('button');
        const label = proto.toUpperCase() + (items.length > 1 ? ' ' + (index + 1) : '');
        button.type = 'button';
        button.className = 'ghost';
        button.title = [item.line, '复制' + group.label + ' ' + label].filter(Boolean).join(' · ');
        button.setAttribute('aria-label', button.title);
        button.dataset.copyStream = proto;
        const initial = icon('copy') + label;
        button.innerHTML = initial;
        let timer;
        button.onclick = async () => {
          try {
            await navigator.clipboard.writeText(item.url);
            button.textContent = '已复制';
            clearTimeout(timer);
            timer = setTimeout(() => { button.innerHTML = initial; }, 1800);
          } catch {
            const field = list.querySelector('input') || document.createElement('input');
            field.readOnly = true;
            field.value = item.url;
            field.setAttribute('aria-label', '选中后手动复制' + label + '直播流地址');
            row.after(field);
            field.focus();
            field.select();
          }
        };
        row.append(button);
      }
    }
    list.append(row);
  }
  if (list.querySelector('button')) container.append(list);
}
