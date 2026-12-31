// Workbench controls. A run owns its AbortController and all its results.
const singleTab = byId('single-mode');
const batchTab = byId('batch-mode');
const batchInput = byId('batch-urls');
const youtubeOnce = byId('youtube-once');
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
      byId('platform-guide').textContent = live ? '打开正在直播的房间，用分享菜单复制直播间链接，粘贴后点「解析直播」。'
        : item.id === 'wechat_channels' ? '打开视频号作品，从分享菜单复制公开链接。支持 weixin.qq.com/sph/ 短链和微信官方预览链接。部分作品只提供封面，可打开官方页面扫码观看。'
        : memberId && item.id === 'youtube' ? '请粘贴有权保存的公开作品链接。如果服务器遇到访问验证，可在核对作品后逐条选择是否尝试备用解析。'
        : '进入具体作品，从分享菜单复制链接或分享文案，粘贴后点「开始解析」。请使用公开作品页面，避免粘贴个人主页或搜索结果。';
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
  const videos = new Set();
  const separated = text.replace(/[,;](?=https?:\/\/)/gi, ' ');
  const matches = separated.match(/https?:\/\/[^\s<>"“”‘’【】《》，。！？；、（）\u200b]+/gi) || [];
  for (let raw of matches) {
    if (text.trim() !== raw) raw = raw.replace(/[.,;!\])'。]+$/, '');
    if (raw.length > 8192 || /[\\\x00-\x1f]/.test(raw)) continue;
    try {
      const url = new URL(raw);
      if (url.username || url.password || !url.hostname) continue;
      // The server issues one confirmation per member and video ID. A second
      // share URL for the same video would invalidate the first batch row.
      if (memberId && !live && batch) {
        const key = youtubeVideoId(url);
        if (key && videos.has(key)) continue;
        if (key) videos.add(key);
      }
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
// headers, share copy, credentials, signed queries or a previous consent choice.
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

const mtoNotice = '仅本次向第三方 MTO（v.mtotech.com）发送不带附加参数的公开短链，由腾讯元宝处理。服务可能记录链接和服务器 IP，不发送账号或 Cookie。';

function updateParseHint() {
  const live = parseMode === 'live';
  const input = currentInput();
  const urls = links();
  const count = urls.length;
  const source = urls[0];
  const channels = urls.some(isChannelsShare);
  const single = !live && !batch && count === 1;
  const ask = single && channels && wechatMode === 'ask';
  // After the official check, keep a single confirmation next to the matching work.
  const offered = ask && completed[0]?.source === source && confirmedWechatOffer(source, completed[0].reply);
  const youtube = single && memberId && youtubeVideoId(new URL(source));
  const hint = byId('parse-hint');
  form.classList.toggle('has-choice', Boolean((ask && !offered) || youtube));
  wechatOnce.hidden = !ask || Boolean(offered);
  youtubeOnce.hidden = !youtube;
  youtubeOnce.onclick = youtube ? () => submitParse({youtubeSource:source}) : null;
  // Only the separate button can authorize this exact link. Enter never opts in.
  wechatOnce.onclick = ask && !offered ? () => {
    const current = links();
    if (current.length === 1 && current[0] === source) submitParse({wechatSource:source});
  } : null;
  if (!parsing) {
    go.innerHTML = ask ? '仅用微信' : youtube ? '仅用本站' : (live ? '解析直播' : '开始解析') + icon('arrow');
    go.classList.toggle('primary', !ask && !youtube);
    go.classList.toggle('ghost', Boolean(ask || youtube));
    wechatOnce.textContent = '同意使用 MTO';
    youtubeOnce.textContent = '同意并解析';
  }
  byId('clear-input').hidden = !input.value;
  pasteButton.hidden = Boolean(input.value) || !canPaste;
  byId('headline').textContent = live ? '直播预览与录制' : '视频与图集解析';
  byId('subtitle').textContent = live ? '选择线路与画质，录制直播' : '选择清晰度，保存喜欢的作品';
  const status = byId('link-status');
  const platform = count === 1 && platforms.find(source);
  const invalid = input.value.trim() && (!count || count > (batch ? batchLimit : 1));
  status.dataset.state = invalid ? 'warn' : count ? 'ready' : 'idle';
  status.querySelector('use').setAttribute('href', invalid || !count ? '#i-info' : '#i-check');
  byId('identified').textContent = count ? '已识别 ' + count + ' 条链接' + (platform ? ' · ' + platform.label : '')
    : input.value.trim() ? '未识别到链接' : live ? (memberId ? '仅支持公开直播间' : '也可以粘贴直播分享文案')
    : batch ? '每批最多 10 条，自动去重' : '也可以粘贴整段分享文案';
  byId('shortcut').textContent = batch ? '按 Ctrl / ⌘ + Enter 解析' : ask ? '按 Enter 仅用微信' : youtube ? '按 Enter 仅用本站' : '按 Enter 键解析';
  const notes = [];
  if (youtube) notes.push('点「同意并解析」先查 YouTube。若未取得视频且已核对作品，仅本次将去参短链发给求原图（ynvan.com）解析、预览和下载，不发送账号或 Cookie。');
  if (live && (source || !memberId)) {
    notes.push(channels ? '这是视频号作品分享链接，请切换至「解析工作台」。'
      : platform ? '已识别' + platform.label + '链接，解析后可查看开播状态和可用线路。'
      : memberId ? '请使用下方支持平台的公开直播间链接。' : '支持 M3U8 或 FLV 直播流地址。');
  } else if (channels && !offered) {
    if (wechatMode === 'auto') notes.push('先从微信获取视频。未取得时，自动将公开短链发送给第三方求原图（ynvan.com），不含附加参数、账号或 Cookie。');
    else if (wechatMode === 'ask') notes.push(batch ? '批量解析只查微信。若微信未提供视频，可在结果中逐条同意使用 MTO。'
      : '先查微信。微信只提供作品信息时，点「同意使用 MTO」可继续解析。' + mtoNotice);
    else if (wechatMode === 'off') notes.push('本站仅使用微信官方预览，部分作品只有封面。' + (memberId ? '管理员可在服务器运行 x wechat ask 开启逐次确认。' : ''));
  }
  if (!live && urls.some(url => ['twitter', 'tiktok'].includes(platforms.find(url)?.id))) {
    notes.push('TikTok 和 X 的公开链接或作品编号可能交由第三方解析。');
  }
  if (!batch && count > 1) notes.push(live ? '直播间请一次粘贴一条链接。' : '已识别多条链接，请切换到「批量解析」。');
  if (batch && count > batchLimit) notes.push('每批最多 10 条，请减少链接后再解析。');
  hint.textContent = notes.join(' ');
  hint.hidden = !notes.length;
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
  } else {
    pasteNote.textContent = clean?.length > input.maxLength ? '分享文案过长，请只粘贴作品链接。'
      : '请在输入框里长按粘贴，或使用 Ctrl / ⌘ + V。';
    pasteNote.hidden = false;
  }
  input.focus();
};
for (const input of [urlEl, batchInput]) input.addEventListener('input', resetView);
urlEl.addEventListener('paste', event => {
  const text = event.clipboardData?.getData('text/plain');
  // A single-line field normally removes newlines, joining adjacent links.
  if (!text || !/[\r\n]/.test(text)) return;
  event.preventDefault();
  const clean = text.replace(/[\r\n]+/g, ' ');
  if (urlEl.value.length + clean.length - (urlEl.selectionEnd - urlEl.selectionStart) > urlEl.maxLength) {
    showError('分享文案过长', '请只粘贴需要解析的链接。');
    return;
  }
  urlEl.setRangeText(clean, urlEl.selectionStart, urlEl.selectionEnd, 'end');
  resetView();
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
      else render(reply.data, entry);
    } else if (reply.preview_url?.startsWith('https://channels.weixin.qq.com/finder-preview/pages/sph?id=') && isChannelsShare(source)) {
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
    const status = entry.reply.success ? '可预览' : entry.reply.can_retry_youtube || confirmedWechatOffer(entry.source, entry.reply) ? '待确认'
      : ['youtube_provider_restricted', 'youtube_provider_denied', 'youtube_provider_busy', 'wechat_restricted',
         'wechat_limited', 'wechat_mto_limited', 'wechat_mto_denied'].includes(entry.reply.error_code) ? '访问受限'
      : entry.reply.error_code === 'wechat_provider_cover_only' ? '仅封面' : '未成功';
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
  for (const control of [modeVideo, modeLive, singleTab, batchTab, go, wechatOnce, youtubeOnce, byId('history-open')]) control.disabled = true;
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
  for (const control of [modeVideo, modeLive, singleTab, batchTab, go, wechatOnce, youtubeOnce, byId('history-open')]) control.disabled = false;
  updateParseHint();
}
cancelParse.onclick = () => {
  endRun(true);
  if (batch && completed.length) showBatch(null, true);
  else { document.body.classList.remove('viewing'); welcome.hidden = false; }
  currentInput().focus({preventScroll:true});
};

async function requestParse(source, run, {refresh, wechatOffer, youtubeOffer}) {
  const live = parseMode === 'live';
  const choose = !live && isChannelsShare(source) && wechatMode !== 'auto';
  const payload = {url: source};
  if (refresh) payload.refresh = true;
  if (choose && wechatOffer) {
    payload.wechat_mto = true;
    payload.wechat_offer = wechatOffer;
  } else if (choose) payload.wechat_public = false;
  if (youtubeOffer) {
    payload.youtube_public = true;
    payload.youtube_offer = youtubeOffer;
  }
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

function confirmedOffer(source, reply) {
  if (!memberId || reply?.success !== false || reply.can_retry_youtube !== true ||
      !['youtube_verification','youtube_no_formats'].includes(reply.error_code) ||
      !/^[a-f0-9]{32}$/.test(reply.youtube_offer)) return null;
  const id = youtubeVideoId(new URL(source));
  return id && reply.preview_url === 'https://youtu.be/' + id && reply.data?.source === reply.preview_url
    ? reply.youtube_offer : null;
}

function confirmedWechatOffer(source, reply) {
  if (!memberId || wechatMode !== 'ask' || reply?.success !== false || reply.can_retry_mto !== true ||
      reply.error_code !== 'wechat_no_video' || reply.data?.wechat_resolver !== 'official' ||
      !/^[a-f0-9]{32}$/.test(reply.wechat_offer)) return null;
  const key = channelsShareId(source);
  return key && reply.preview_url === 'https://channels.weixin.qq.com/finder-preview/pages/sph?id=' + key &&
    reply.data.source === 'https://weixin.qq.com/sph/' + key ? reply.wechat_offer : null;
}

async function submitParse({wechatSource = null, retry = null, recheck = false, youtubeSource = null} = {}) {
  if (fileMode || parsing) return;
  cancelPaste();
  const current = links();
  if (retry && (!completed.includes(retry) || !current.includes(retry.source) ||
      (!batch && (current.length !== 1 || urlEl.value !== retry.source)))) return;
  const queue = retry ? [retry.source] : current;
  const live = parseMode === 'live';
  if ((youtubeSource || wechatSource) && (live || batch || retry || !memberId || current.length !== 1 ||
      (youtubeSource && wechatSource) || current[0] !== (youtubeSource || wechatSource))) return;
  if (youtubeSource && !youtubeVideoId(new URL(youtubeSource))) return;
  if (wechatSource && (wechatMode !== 'ask' || !isChannelsShare(wechatSource))) return;
  let youtubeOffer, wechatOffer;
  if (recheck && (!retry || live || !memberId || retry.reply.success ||
      !(isChannelsShare(retry.source) || (retry.reply.error_code?.startsWith('youtube_') &&
      retry.reply.preview_url?.startsWith('https://youtu.be/') && retry.reply.preview_url === publicPage(retry.source))))) return;
  if (retry && !recheck) {
    youtubeOffer = confirmedOffer(retry.source, retry.reply);
    wechatOffer = confirmedWechatOffer(retry.source, retry.reply);
    if (live || (!youtubeOffer && !wechatOffer)) return;
    // A cancelled retry may already have reached the server. Do not offer it twice.
    retry.reply = {...retry.reply, can_retry_youtube:false, youtube_offer:null, can_retry_mto:false, wechat_offer:null,
      error:'如需再次尝试，请先重新解析。'};
  }
  if (!queue.length || (!batch && queue.length !== 1) || queue.length > batchLimit) {
    showError(!queue.length ? '没有找到可用链接' : '链接数量过多', !queue.length ? '请粘贴包含 http:// 或 https:// 的公开链接。'
      : live ? '一次只能解析一个直播间。' : batch ? '一次最多解析 10 条，请分批提交。' : '请切换到「批量解析」再提交。');
    currentInput().focus();
    return;
  }
  if (!batch) urlEl.value = queue[0];
  const refresh = refreshNextParse || result.classList.contains('channels-video');
  if (!retry) completed = [];
  const run = startRun(youtubeSource ? youtubeOnce : wechatSource ? wechatOnce : go);
  const original = currentInput().value;
  for (const [index, source] of queue.entries()) {
    byId('pending-title').textContent = live ? '正在获取直播间信息' : youtubeOffer || wechatOffer ? '正在核对备用视频和画质' : '正在获取作品信息';
    byId('pending-detail').textContent = batch && !retry ? '第 ' + (index + 1) + ' / ' + queue.length + ' 条 · 已完成 ' + completed.length + ' 条' : '等待平台响应，稍后即可预览';
    let reply = await requestParse(source, run, {refresh:recheck || (refresh && !batch && !retry), wechatOffer, youtubeOffer});
    // Ignore a late response even if the transport ignored abort() and a new
    // submission of the same link has already finished.
    if (run !== activeRun) return;
    if (currentInput().value !== original) { resetView(); return; }
    // This consent lives only in this single click. A fresh request must
    // produce a matching, one-time offer before the second request is sent.
    const yt = youtubeSource === source && confirmedOffer(source, reply);
    const mto = wechatSource === source && confirmedWechatOffer(source, reply);
    if (yt || mto) {
      byId('pending-title').textContent = '正在核对备用视频和画质';
      byId('pending-detail').textContent = yt ? '已核对 YouTube 作品，正在联系求原图' : '微信未提供视频，正在联系 MTO';
      reply = await requestParse(source, run, {youtubeOffer:yt, wechatOffer:mto});
      if (run !== activeRun) return;
      if (currentInput().value !== original) { resetView(); return; }
    }
    const data = reply && typeof reply === 'object' ? reply : {success:false, error:'服务返回了无法识别的数据'};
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
