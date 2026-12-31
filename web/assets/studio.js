// Member-only tools. Every preview, upload, job and file request stays on this site.
if (memberId && !fileMode) window.studio = (() => {
  const get = name => byId('studio-' + name);
  const tools = get('tools'), dialog = get('dialog'), picker = get('picker');
  const fileInput = get('file'), mode = get('mode'), goButton = get('go'), stop = get('stop');
  const start = get('start'), end = get('end'), cover = get('cover'), settings = get('settings');
  const output = get('output'), preview = get('preview'), progress = get('progress'), state = get('state');
  const covers = ['applemusic', 'qqmusic', 'netease', 'huaweimusic'];
  const photo = ['apple', 'android', 'samsung'];
  const entries = new WeakMap();
  let selected = null, localFile = null, localURL = '', task = null, completedJob = null, catalogRequest;
  const size = bytes => bytes > 1048576 ? (bytes / 1048576).toFixed(1) + ' MiB' : Math.ceil(bytes / 1024) + ' KiB';
  const isVideo = item => item.kind === 'video' || ['mp4', 'mov', 'webm'].includes(item.ext);

  function node(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  function button(label, handler, cls = 'ghost') {
    const el = node('button', cls, label);
    el.type = 'button';
    el.onclick = handler;
    return el;
  }
  function copyButton(address, label = '复制直链') {
    const copy = button(label, async () => {
      const target = address();
      if (!target) return;
      reset();
      try {
        await navigator.clipboard.writeText(target);
        if (!copy.isConnected || target !== address()) return;
        copy.textContent = '已复制';
        timer = setTimeout(reset, 1800);
      } catch {
        if (!copy.isConnected || target !== address()) return;
        const field = node('input', 'material-link');
        field.readOnly = true;
        field.value = target;
        field.setAttribute('aria-label', label + '，已选中，请手动复制');
        copy.after(field);
        field.focus(); field.select();
        copy.textContent = '请手动复制';
      }
    }, 'ghost material-copy');
    copy.title = label + '，地址可能随时过期，请勿公开分享';
    let timer;
    function reset() {
      clearTimeout(timer);
      copy.textContent = label;
      if (copy.nextElementSibling?.classList.contains('material-link')) copy.nextElementSibling.remove();
    }
    return {copy, reset};
  }
  function image(url, alt = '') {
    const img = node('img');
    img.alt = alt;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.src = streamUrl(url, false);
    img.onerror = () => img.replaceWith(node('span', 'no-art', '预览不可用'));
    return img;
  }
  function guide(id) {
    if (covers.includes(id)) return '粘贴公开歌曲或专辑的分享链接。按来源实际提供的文件显示静态和动态封面，不下载歌曲。';
    return ({steam:'可粘贴 Steam 商店、点数商店物品、公开资料或社区作品链接。也可以直接在「游戏素材」里选择动态头像或头像框。',
      hoyoplay:'在「游戏素材」中选择游戏，查看当前启动器的公开壁纸和视频。',
      wutheringwaves:'在「游戏素材」中选择鸣潮，获取当前国际服启动器的背景。',
      wechat_mp:'请粘贴一篇公开微信公众号文章的完整链接。仅显示文章实际提供的图片和视频。',
      pinterest:'请使用公开的单条 Pin 或 pin.it 分享链接。暂不读取整个画板。',
      discord:'支持公开贴纸商店、贴纸编号和官方贴纸文件，不访问私人频道。',
      telegram:'请使用公开频道的单条帖子链接，不读取私密聊天。',
      redbook:'请从公开笔记重新复制完整分享链接，保留原平台提供的必要参数。',
      pixiv:'请输入单篇公开插画或漫画链接。需要登录的作品无法读取。',
      doubao:'请使用公开的单个视频作品链接，不会读取聊天记录。'
    })[id] || '打开一条公开作品，复制完整分享链接并粘贴到解析框。仅显示来源平台实际提供的文件。';
  }

  async function request(path, init = {}) {
    const response = await apiFetch('/api/studio' + path, init);
    const data = await readJsonResponse(response);
    if (!response.ok || data.success === false) throw new Error(data.error || '请求失败，请稍后重试。');
    return data;
  }
  const post = (path, data = {}, signal) => request(path, {method:'POST', signal,
    headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});

  function openSource(url) {
    if (parsing) return;
    picker.close();
    fillSingle(url);
    form.requestSubmit();
  }
  async function showCatalog(music) {
    const list = get('catalog');
    const run = catalogRequest = {};
    get('picker-title').textContent = music ? '提取音乐封面' : '游戏素材';
    get('picker-note').textContent = music ? '选择来源后粘贴歌曲或专辑链接。可保存静态原图、动态封面，不含歌曲音频。'
      : '选择公开目录或游戏，查看平台当前提供的素材。也可以直接粘贴 Steam 游戏、物品或公开个人资料链接。';
    list.replaceChildren();
    picker.showModal();
    if (music) {
      for (const id of covers) {
        const platform = platforms.works.find(p => p.id === id);
        const pick = button(platform.label, () => {
          picker.close();
          setParseMode('video');
          urlEl.placeholder = '粘贴 ' + platform.label + ' 歌曲或专辑分享链接';
          urlEl.focus(); urlEl.select();
        });
        pick.insertAdjacentHTML('afterbegin', platform.mark);
        list.append(pick);
      }
      return;
    }
    try {
      const data = await request('/catalog');
      if (run !== catalogRequest || !picker.open) return;
      for (const [name, items] of [['Steam 点数商店', data.steam], ['HoYoPlay 与鸣潮壁纸', data.wallpapers]]) {
        list.append(node('h3', '', name));
        for (const item of items) list.append(button(item.label, () => openSource(item.url)));
      }
    } catch (error) {
      if (run === catalogRequest) list.append(node('p', 'studio-note', error.message));
    }
  }

  function clearPlayer() {
    const video = preview.querySelector('video');
    if (video) { video.pause(); video.removeAttribute('src'); video.load(); }
    preview.hidden = true;
    preview.replaceChildren();
    if (localURL) URL.revokeObjectURL(localURL);
    localURL = '';
  }
  // Export an already decoded frame locally. No additional fetch, server job or original-file upload.
  async function snapshot(video, control) {
    if (video.readyState < 2 || video.seeking || !video.videoWidth) {
      state.textContent = '请先播放并暂停在要保存的画面。';
      return;
    }
    video.pause();
    const canvas = node('canvas');
    control.disabled = true;
    try {
      if (video.videoWidth * video.videoHeight > 16777216) throw new Error();
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext('2d').drawImage(video, 0, 0);
      const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      if (!blob) throw new Error();
      if (!video.isConnected || !dialog.open || task) return;
      const stem = (selected.title || localFile?.name || '截图').replace(/\.(mp4|mov|webm|m4v|mkv|avi)$/i, '')
        .replace(/[<>:"/\\|?*\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]+/g, '_').replace(/^[ .]+|[ .]+$/g, '');
      const link = node('a');
      link.download = Array.from(stem || '截图').slice(0, 55).join('') + '.png';
      const objectURL = link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(objectURL), 30000);
      state.classList.remove('bad');
      state.textContent = '已在浏览器截取 ' + canvas.width + ' × ' + canvas.height + ' 画面，不扣下载额度。';
    } catch {
      if (video.isConnected && !task) state.textContent = '此画面无法直接保存，请选择「PNG 截图」转换。';
    } finally {
      canvas.width = canvas.height = 0;
      control.disabled = false;
    }
  }
  function player(url, video) {
    clearPlayer();
    if (!url) return;
    const el = node(video ? 'video' : 'img');
    if (video) {
      el.controls = el.playsInline = true;
      el.preload = 'metadata';
      el.onloadedmetadata = () => {
        if (el.isConnected && Number.isFinite(el.duration) && el.duration > 0 && el.duration < +end.value) {
          end.value = Math.max(0.1, Math.floor(el.duration * 100) / 100);
        }
      };
      const marks = node('div', 'studio-marks');
      for (const [field, label] of [[start,'设为起点'], [end,'设为终点'], [cover,'设为封面']]) {
        const mark = button(label, () => {
          field.value = el.currentTime.toFixed(2);
          if (field === start && +cover.value < +start.value) cover.value = start.value;
        });
        if (field === end) mark.classList.add('end-mark');
        if (field === cover) { mark.classList.add('cover-mark'); mark.hidden = !photo.includes(mode.value); }
        marks.append(mark);
      }
      const snap = button('保存当前帧', event => snapshot(el, event.currentTarget));
      snap.classList.add('snapshot');
      snap.title = '保存预览中的当前画面为 PNG，不上传文件';
      marks.append(snap);
      preview.append(marks);
    } else el.alt = '所选图片';
    el.onerror = () => {
      if (el.isConnected) preview.replaceChildren(node('small', '', '浏览器无法预览此格式，仍可尝试转换。'));
    };
    if (typeof url !== 'string') url = localURL = URL.createObjectURL(url);
    el.src = url;
    preview.prepend(el);
    preview.hidden = false;
  }

  function setMode(reset = true) {
    const value = mode.value, png = value === 'png', gif = value === 'gif';
    const picture = photo.includes(value);
    const maxTime = gif ? 12 : value === 'mp4' ? 30 : 5;
    const hide = (field, hidden) => {
      field.disabled = hidden;
      field.parentElement.hidden = hidden;
    };
    [end, get('fps'), get('speed')].forEach(field => hide(field, png));
    hide(cover, !picture);
    hide(get('sound'), gif || png || covers.includes(selected?.platform));
    const mark = preview.querySelector('.cover-mark');
    if (mark) mark.hidden = !picture;
    const endMark = preview.querySelector('.end-mark');
    if (endMark) endMark.hidden = png;
    get('width').max = gif ? 800 : 1920;
    get('fps').max = gif ? 24 : 30;
    if (reset) {
      const duration = preview.querySelector('video')?.duration;
      const until = Number(start.value) + (gif ? 4 : value === 'mp4' ? 6 : 3);
      end.value = (Number.isFinite(duration) ? Math.min(until, duration) : until).toFixed(2);
      cover.value = start.value;
      get('width').value = gif ? 480 : 1080;
      get('fps').value = gif ? 12 : 24;
      get('speed').value = '1';
    }
    get('tips').textContent = png ? '从开始位置截取一帧。' : '片段与变速后的时长均不超过 ' + maxTime + ' 秒。' +
      (value === 'apple' ? '解压后将同名 JPG 和 MOV 同时导入 Mac「照片」。' :
        picture ? '输出一张内嵌视频的 JPG，动态效果取决于手机相册支持。' : '');
  }
  mode.onchange = () => setMode();
  for (const field of [start, end, cover]) field.onchange = () => {
    if (field === start && (+cover.value < +start.value || +cover.value >= +end.value)) cover.value = start.value;
    const el = preview.querySelector('video');
    if (el && Number.isFinite(el.duration)) el.currentTime = Math.min(+field.value, el.duration);
  };

  let historyRequest;
  async function updateHistory() {
    const run = historyRequest = {};
    const history = get('history'), recent = get('recent');
    history.hidden = true;
    recent.replaceChildren();
    try {
      const data = await request('/results');
      if (run !== historyRequest || !dialog.open) return;
      const jobs = data.results.filter(job => job.job_id !== completedJob?.job_id);
      for (const job of jobs) {
        const row = node('div', 'studio-previous');
        const link = node('a', '', job.filename);
        link.href = job.download_url; link.download = '';
        const minutes = Math.ceil(job.seconds_left / 60);
        const remove = button('删除', async () => {
          remove.disabled = true;
          try {
            await post('/' + job.job_id + '/cancel');
            row.remove();
            if (!recent.children.length) history.hidden = true;
          } catch { remove.textContent = '重试删除'; remove.disabled = false; }
        });
        remove.setAttribute('aria-label', '删除 ' + job.filename);
        row.append(link, node('small', '', '约 ' + minutes + ' 分钟'), remove);
        recent.append(row);
      }
      history.hidden = !jobs.length;
    } catch { /* Conversion remains available if the previous-files list is unavailable. */ }
  }
  function chooseFile(file) {
    if (task || !file || selected.url) return;
    localFile = null;
    clearPlayer();
    fileInput.value = '';
    if (completedJob) {
      completedJob = null;
      output.replaceChildren();
      output.hidden = stop.hidden = true;
      updateHistory();
    }
    goButton.textContent = selected.wallpaper ? '开始提取' : '开始转换';
    get('file-title').textContent = '选择文件或拖到这里';
    state.classList.add('bad');
    const wallpaper = /\.(pkg|tex)$/i.test(file.name);
    if (wallpaper !== selected.wallpaper) {
      state.textContent = wallpaper ? '请选择「壁纸提取」上传此文件。' : '请使用 PKG 或 TEX 壁纸文件。';
      return;
    }
    if (!wallpaper && !/\.(mp4|mov|webm|m4v|mkv|avi|gif|webp|apng|png|jpe?g)$/i.test(file.name)) {
      state.textContent = '暂不支持该格式，请重新选择视频、动图或图片。';
      return;
    }
    const limit = wallpaper ? 128 : /\.(gif|webp|apng|png|jpe?g)$/i.test(file.name) ? 48 : 300;
    if (!file.size || file.size > limit * 1048576) {
      state.textContent = '请选择不超过 ' + limit + ' MiB 的非空文件。';
      return;
    }
    localFile = file;
    state.classList.remove('bad');
    output.hidden = true;
    state.textContent = '';
    get('file-title').textContent = file.name + ' · ' + size(file.size);
    if (!selected.wallpaper) {
      start.value = '0';
      player(file, !/\.(gif|webp|apng|png|jpe?g)$/i.test(file.name));
      setMode();
    }
  }
  fileInput.onchange = () => chooseFile(fileInput.files[0]);
  const drop = get('drop');
  drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); chooseFile(e.dataTransfer.files[0]); };

  function restoreTask() { if (!dialog.open) dialog.showModal(); get('reopen').hidden = true; }
  function open(item = {}) {
    if (task) { restoreTask(); return; }
    clearPlayer();
    settings.disabled = false;
    get('form').reset();
    selected = {wallpaper:false, ...item};
    const {wallpaper, url, title, direct} = selected;
    const immediate = Boolean(direct);
    localFile = completedJob = null;
    state.textContent = '';
    state.classList.remove('bad');
    output.hidden = stop.hidden = progress.hidden = true;
    output.replaceChildren();
    goButton.hidden = false;
    get('title').textContent = wallpaper ? 'Wallpaper Engine 素材提取' : direct === 'pair' ? '配对原图与实况片段' : direct === 'original' ? '保存动态视频' : '视频与动图转换';
    drop.hidden = Boolean(url);
    get('file-title').textContent = '选择文件或拖到这里';
    fileInput.accept = wallpaper ? '.pkg,.tex' : '.mp4,.mov,.webm,.m4v,.mkv,.avi,.gif,.webp,.apng,.png,.jpg,.jpeg';
    get('accept').textContent = wallpaper ? 'PKG / TEX · 最大 128 MiB' : '视频 ≤ 300 MiB · 图片和动图 ≤ 48 MiB';
    get('fields').hidden = wallpaper || immediate;
    get('source').textContent = title || '';
    get('source').hidden = !title;
    get('private').textContent = (url ? '由本站从本次解析的来源读取。' : '仅在点击开始后上传到本站。') + '成功计 1 次下载，原文件处理后删除，结果最多保留 20 分钟。';
    goButton.textContent = wallpaper ? '开始提取' : immediate ? '生成下载文件' : '开始转换';
    if (wallpaper) get('tips').textContent = '可提取包内图片、MP4 和支持的 TEX 纹理，最多 100 个。不会运行或渲染壁纸场景。';
    else if (immediate) get('tips').textContent = direct === 'pair' ? '将照片和原视频轨配对为 JPG + MOV，解压后请同时导入 Mac「照片」。' : '将公开、未加密的视频片段合并为无声 MP4，保留来源画质。';
    else {
      if (url && item.kind !== 'playlist') player(streamUrl(url, false), isVideo(item));
      setMode();
    }
    get('history').open = false;
    restoreTask();
    updateHistory();
    dialog.scrollTop = 0;
  }
  dialog.addEventListener('close', () => {
    preview.querySelector('video')?.pause();
    get('reopen').hidden = !task && !completedJob;
    if (!task && !completedJob) { localFile = null; fileInput.value = ''; clearPlayer(); }
  });
  get('reopen').onclick = () => { restoreTask(); updateHistory(); };
  function payload() {
    const format = selected.wallpaper ? 'wallpaper' : selected.direct || mode.value;
    if (!selected.url && !localFile) throw new Error('请先选择文件。');
    const data = selected.url ? {url:selected.url, title:selected.title, paired:selected.paired || ''}
      : {size:localFile.size, name:localFile.name};
    data.mode = format;
    if (selected.wallpaper || selected.direct) return data;
    data.start = Number(start.value);
    data.width = Number(get('width').value);
    data.square = get('square').checked;
    if (format === 'png') return data;
    data.duration = Number((+end.value - data.start).toFixed(3));
    data.fps = +get('fps').value;
    data.speed = +get('speed').value;
    data.sound = !get('sound').disabled && get('sound').checked;
    const max = format === 'gif' ? 12 : format === 'mp4' ? 30 : 5;
    if (data.duration < .1 || data.duration > max || data.duration / data.speed > max)
      throw new Error('请检查起止时间，所选片段与变速后的时长均需在 0.1 至 ' + max + ' 秒内。');
    if (photo.includes(format)) {
      data.cover = Number((+cover.value - data.start).toFixed(3));
      if (data.cover < 0 || data.cover >= data.duration) throw new Error('封面位置应在所选片段内。');
    }
    return data;
  }
  function update(text, percent) {
    state.textContent = text;
    get('reopen').textContent = text;
    progress.hidden = percent == null;
    if (percent != null) progress.value = percent;
  }
  async function upload(active, file) {
    let offset = 0, chunk = 2 * 1048576;
    while (offset < file.size) {
      const until = Math.min(file.size, offset + chunk);
      const res = await apiFetch('/api/studio/' + active.id + '/chunk?offset=' + offset, {method:'POST',
        headers:{'Content-Type':'application/octet-stream'}, body:file.slice(offset, until), signal:active.signal});
      // Common external proxies allow 1 MiB, while managed sites created before v0.8.8 allow 32 KiB.
      if (res.status === 413 && chunk > 32768) {
        chunk = until - offset > 1048576 ? 1048576 : 32768;
        continue;
      }
      const data = await readJsonResponse(res);
      if (!res.ok || data.offset !== until) throw new Error(data.error || '上传中断，请重试。');
      offset = until;
      const percent = Math.round(100 * offset / file.size);
      update('正在上传 · ' + percent + '%', percent);
    }
    return post('/' + active.id + '/start', {}, active.signal);
  }
  function ready(job) {
    completedJob = job;
    updateHistory();
    const link = node('a', 'primary', '下载 ' + job.filename);
    link.href = job.download_url; link.download = '';
    output.replaceChildren(link);
    if (job.assets?.length) {
      output.append(node('p', 'studio-note', '已提取 ' + job.assets.length + ' 个素材' +
        (job.skipped ? '，跳过 ' + job.skipped + ' 个不支持的文件' : '') + '。可下载 ZIP 或选择单个文件。'));
      for (const asset of job.assets) {
        const a = node('a', 'wallpaper-file', asset.name + ' · ' + size(asset.size));
        a.href = asset.url; a.download = '';
        output.append(a);
      }
    }
    output.hidden = false;
    update('转换完成 · 可下载');
    stop.textContent = '删除结果';
    stop.hidden = false;
    goButton.textContent = selected.direct || selected.wallpaper ? '重新生成' : '重新转换';
    if (dialog.open) link.scrollIntoView({block:'center'});
  }
  function cancelJob(job) {
    if (job?.id || job?.job_id) return post('/' + (job.id || job.job_id) + '/cancel').catch(() => {});
    return Promise.resolve();
  }
  stop.onclick = async () => {
    if (task) { task.abort(); return; }
    if (completedJob) {
      const prior = completedJob;
      stop.disabled = true;
      update('正在删除结果…');
      try {
        await post('/' + prior.job_id + '/cancel');
        if (completedJob !== prior) return;
        completedJob = null;
        output.replaceChildren(); output.hidden = stop.hidden = true;
        update('结果已删除。'); get('reopen').hidden = true;
      } catch { if (completedJob === prior) update('删除失败，请重试。'); }
      finally { stop.disabled = false; }

    }
  };
  get('form').onsubmit = async event => {
    event.preventDefault();
    if (task) return;
    let data;
    try { data = payload(); }
    catch (e) { state.classList.add('bad'); update(e.message); return; }
    const active = task = new AbortController();
    completedJob = null;
    updateHistory();
    settings.disabled = goButton.hidden = output.hidden = true;
    state.classList.remove('bad');
    stop.textContent = '取消任务'; stop.hidden = false;
    preview.querySelector('video')?.pause();
    update('准备中…', 0);
    try {
      // Let the short creation request finish even if cancel is pressed, so we can delete its server job.
      let job = await post('', data);
      active.id = job.job_id;
      if (active.signal.aborted) throw new Error();
      if (job.status === 'uploading') job = await upload(active, localFile);
      while (!['ready','error'].includes(job.status)) {
        update(job.phase, job.percent);
        await new Promise(resolve => setTimeout(resolve, 650));
        job = await request('/' + active.id, {signal:active.signal});
      }
      if (job.status === 'error') throw new Error(job.error || '处理失败。');
      ready(job);
    } catch (error) {
      const aborted = active.signal.aborted;
      await cancelJob(active);
      state.classList.toggle('bad', !aborted);
      update(aborted ? '已取消任务。' : error.message || '处理失败，请稍后重试。');
      stop.hidden = true;
    } finally {
      task = null;
      settings.disabled = goButton.hidden = false;
      if (!dialog.open && !completedJob) get('reopen').textContent = '查看任务状态';
    }
  };

  // Keep a directory in its batch slot while opening a child or turning a page.
  async function navigate(entry, url) {
    if (parsing || !completed.includes(entry)) return;
    const run = startRun(go);
    byId('pending-title').textContent = '正在打开素材';
    byId('pending-detail').textContent = '等待来源平台响应';
    const reply = await requestParse(url, run, false);
    if (run !== activeRun) return;
    endRun();
    if (!reply.success || !reply.data?.material) {
      if (batch) showBatch(entry); else displayEntry(entry);
      showError('暂时无法打开素材', reply.error || '请返回原平台确认该素材是否仍可用。');
      return;
    }
    const stack = entries.get(entry) || [];
    stack.push(entry.reply);
    if (stack.length > 8) stack.shift();
    entries.set(entry, stack);
    entry.reply = reply;
    if (batch) showBatch(entry); else displayEntry(entry);
    result.scrollIntoView({block:'start'});
  }
  function renderMaterials(data, entry) {
    const {title, material, formats = [], assets = [], images = [], entries:items = []} = data;
    const platform = platforms.find(data.source, material);
    const stack = entries.get(entry);
    const head = node('div', 'material-heading');
    const meta = node('div', 'material-title');
    const label = node('span', 'platform-badge', platform?.label || '公开素材');
    if (platform) label.insertAdjacentHTML('afterbegin', platform.mark);
    meta.append(label, node('h2','', title));
    if (data.uploader && data.uploader !== title) meta.append(node('small','',data.uploader));
    head.append(meta);
    const note = node('p', 'studio-note', data.notice);
    note.setAttribute('role', 'status');
    if (stack?.length) head.prepend(button('返回上一级', () => {
      entry.reply = stack.pop();
      if (batch) showBatch(entry); else displayEntry(entry);
    }));
    const download = (text, href) => button(text, e => saveMemberFile(href, e.currentTarget, note));
    if (images.length > 1) head.append(download('打包 ' + images.length + ' 张图片', '/api/gallery-download?' + new URLSearchParams({source:data.source, title:title.slice(0,256)})));
    result.className = 'result material-result';
    result.hidden = false;
    result.replaceChildren(head, note);
    if (formats.length) {
      const panel = node('section', 'material-video');
      const video = node('video');
      video.id = 'preview-video'; video.controls = video.playsInline = true; video.preload = 'none';
      if (data.thumbnail) video.poster = streamUrl(data.thumbnail, false);
      const controls = node('div', 'material-vcontrols');
      const choices = node('div', 'quality-buttons');
      const detail = node('p','studio-note');
      const save = button('下载视频', () => {}, 'primary');
      const clip = button('转 GIF / 实况照片', () => {});
      const link = copyButton(() => formats[entry.qualityIndex]?.url);
      const multiple = ['hoyoplay','wutheringwaves','steam'].includes(material);
      const choose = n => {
        const f = formats[n];
        link.reset();
        entry.qualityIndex = n;
        [...choices.children].forEach((el,i) => setTab(el, i === n));
        detail.textContent = [f.width && f.height ? f.width + ' × ' + f.height : '',
          f.fps ? f.fps + ' fps' : '', f.vcodec, f.filesize ? size(f.filesize) : ''].filter(Boolean).join(' · ');
        video.pause(); video.src = streamUrl(f.url, false, f);
        video.onerror = () => { detail.textContent = '浏览器无法播放这条视频，可尝试下载原格式或转换 MP4。'; };
        const name = multiple && formats.length > 1 ? title + ' ' + (n+1) : title;
        save.textContent = '下载 ' + (f.ext || '视频').toUpperCase();
        save.onclick = () => saveMemberFile(streamUrl(f.url, true, f, name), save, detail);
        clip.onclick = () => open({url:f.url, title:name, kind:'video', platform:material});
      };
      formats.forEach((f,n) => {
        const text = f.quality || (f.width && f.height ? Math.min(f.width,f.height) + 'p' :
          (multiple ? '视频 ' : '版本 ') + (n+1));
        choices.append(button([text, f.vcodec].filter(Boolean).join(' · '), () => choose(n), 'quality-option'));
      });
      controls.append(node('h3', '', multiple ? '视频素材' : '视频清晰度'), choices, detail, save, clip, link.copy);
      if (data.thumbnail && !assets.some(asset => asset.url === data.thumbnail)) {
        controls.append(download('下载封面', streamUrl(data.thumbnail, true, null, title, 'jpg')));
      }
      panel.append(video, controls); result.append(panel);
      choose(formats[entry.qualityIndex] ? entry.qualityIndex : 0);
    }
    if (assets.length) {
      const grid = node('div', 'material-grid');
      for (const [index, asset] of assets.entries()) {
        const card = node('article', 'material-card');
        const area = node('div', 'material-art');
        const animation = isVideo(asset);
        if (asset.kind === 'playlist') {
          if (asset.poster || data.thumbnail) area.append(image(asset.poster || data.thumbnail));
          area.append(node('span','playlist-tag', 'HLS · 视频'));
        } else if (animation) {
          const player = node('video'); player.controls = player.playsInline = true; player.preload = 'none';
          if (asset.poster) player.poster = streamUrl(asset.poster, false);
          player.src = streamUrl(asset.url, false); area.append(player);
        } else area.append(image(asset.url, asset.label));
        const label = asset.label || '素材 ' + (index + 1);
        const name = assets.length === 1 || covers.includes(material) && assets.filter(a => a.ext === asset.ext).length === 1 ? title : title + ' - ' + label;
        const actions = node('div','material-actions');
        const item = {title:name, url:asset.url, kind:asset.kind, ext:asset.ext, platform:material};
        if (asset.kind === 'playlist') actions.append(button('合并为 MP4', () => open({...item, direct:'original'})));
        else actions.append(download('下载 ' + asset.ext.toUpperCase(), streamUrl(asset.url, true, null, name, asset.ext)));
        if (animation || asset.kind !== 'image' || ['webp','png','apng','gif'].includes(asset.ext))
          actions.append(button('转换', () => open(item)));
        if (asset.paired) actions.append(button('配对实况', () => open({direct:'pair', title:name, url:asset.paired, paired:asset.url, platform:material})));
        actions.append(copyButton(() => asset.url, asset.kind === 'playlist' ? '复制 HLS' : '复制直链').copy);
        card.append(area, node('strong','',label), actions); grid.append(card);
      }
      result.append(node('h3', 'material-group', (formats.length ? '图片与其他素材' : '可用素材') + ' · ' + assets.length), grid);
    }
    if (items.length) {
      const grid = node('div', 'material-grid directory-grid');
      for (const item of items) {
        const card = button('', () => navigate(entry, item.url), 'material-card');
        if (item.cover) { const art = node('div', 'material-art'); art.append(image(item.cover)); card.append(art); }
        card.append(node('strong', '', item.title));
        grid.append(card);
      }
      result.append(node('h3', 'material-group', '本页 ' + items.length + ' 项' + (data.entry_total > items.length ? ' · 共 ' + data.entry_total + ' 项' : '')), grid);
      if (data.next_page) result.append(button('下一页', () => navigate(entry, data.next_page), 'ghost material-next'));
    }
  }
  tools.hidden = false;
  for (const action of tools.querySelectorAll('button')) action.onclick = () => {
    const tool = action.dataset.tool;
    if (tool === 'music' || tool === 'game') showCatalog(tool === 'music');
    else open({wallpaper:tool === 'wallpaper'});
  };
  return {open, render:renderMaterials, guide};
})();
