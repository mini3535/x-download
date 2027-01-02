// Browser contract tests. API responses, clipboard and HLS playback are MOCKED.
// No platform connections, real streams, OBS sessions or third-party requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
let chromium;
try { ({chromium} = require('playwright')); }
catch { ({chromium} = require('../../browser-node/node_modules/playwright')); }
const web = path.resolve(__dirname, '../web');
const source = '分享文字 一起来看 https://live.example.invalid/123 ，打开直播间';
const unsafeTitle = '<img src=x onerror="window.injected=true"> 海边直播';
const secretTarget = 'rtmps://my-server.invalid/live/fixture-private-key';
const copy = value => JSON.parse(JSON.stringify(value));

async function fixture(options = {}) {
  let next = 0;
  const calls = [], failures = [], failNext = new Map();
  const uploads = new Map();
  let chunkBarrier, hlsBarrier;
  const rawTargets = new Map([['target-one', secretTarget]]);
  const data = {
    rooms: [{id:'room-main',name:unsafeTitle,source,source_kind:'platform',quality:'hd',segment_seconds:0,
      retention_days:0,record_enabled:false,monitor_enabled:false,transcode:false,status:'stopped',error:'',
      relay_enabled:false,targets:[{id:'target-one',name:'我的频道',masked_url:'rtmps://my-server.invalid/***',configured:true,enabled:false}],
      relays:[],capture:{},detail:{platform:'测试平台',uploader:'测试主播',title:unsafeTitle,
        formats:[{stream_name:'hd',quality:'实际高清',url:'https://never-fetch.invalid/stream.m3u8'}]}},
      {id:'room-obs',name:'OBS 接入房间',source_kind:'obs',source:'',quality:'best',segment_seconds:0,retention_days:0,
        monitor_enabled:true,record_enabled:false,transcode:false,status:'waiting',targets:[],relays:[],relay_enabled:false,detail:{}}],
    replays: [
      {id:'replay-ready',room_id:'room-main',room_name:'持久回放来源',title:'已归档回放',session_id:'session-one',
        filename:'recording.mp4',created_at:1800000000,duration:3723,bytes:8388608,status:'ready',error:'',
        play_url:'/api/live/replays/replay-ready/file',download_url:'/api/live/replays/replay-ready/file?download=1'},
      {id:'replay-pending',room_id:'removed-room',room_name:'已移除房间',title:'正在归档',status:'archiving'},
      {id:'replay-error',room_id:'removed-room',room_name:'已移除房间',title:'需要重试',status:'error',error:'磁盘暂时不可写'},
    ],
    pushes:[{id:'push-running',name:'文件转推',source_name:'fixture.mp4',status:'running',loop:true,
      seconds:90123,bytes_written:12582912,speed:'1.0x',masked_url:'rtmps://my-server.invalid/***'}],
    obs_profiles:[{id:'obs-one',name:'我的 OBS',url:'ws://127.0.0.1:4455',configured:true}],
    health:{ffmpeg:true,mediamtx:{available:true,running:true,error:''},disk_free:5000000000,
      storage_dir:'/private/live-library',errors:[],desktop:Boolean(options.desktop)},
  };
  if (options.empty) for (const key of ['rooms','replays','pushes','obs_profiles']) data[key] = [];
  let streamActive = false, recordActive = false;
  function target(item, previous) {
    const id = item.id || 'target-new-' + (++next);
    if (item.url) rawTargets.set(id, item.url);
    assert.ok(rawTargets.has(id), 'an omitted URL preserves the existing server-side secret');
    return {id,name:item.name || previous?.name || '目标',masked_url:'rtmps://my-server.invalid/***',configured:true,
      enabled:previous?.enabled || false};
  }
  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url, 'http://localhost'), p = url.pathname;
      const send = (body, status = 200, type = 'application/json') => {
        res.writeHead(status, {'Content-Type':type,'Cache-Control':'no-store'});
        res.end(type === 'application/json' ? JSON.stringify(body) : body);
      };
      const ok = body => send({success:true,data:copy(body)});
      if (p === '/') {
        res.setHeader('Content-Security-Policy', "default-src 'none'; script-src 'self'" + (options.entry ? " 'nonce-live-fixture'" : '') + "; style-src 'self'" + (options.entry ? " 'unsafe-inline'" : '') + "; connect-src 'self'; media-src 'self' blob:; img-src 'self' data:; base-uri 'self'; object-src 'none'");
        if (options.entry) return send(fs.readFileSync(path.join(web,'index.html'),'utf8')
          .replace('<script>','<script nonce="live-fixture">')
          .replace('<script src="./assets/live-workspace.js">','<script src="/fixture.js"></script><script src="./assets/live-workspace.js">'),200,'text/html; charset=utf-8');
        return send('<!doctype html><html lang="zh-CN"><head><meta name="viewport" content="width=device-width, initial-scale=1">' +
          '<link rel="stylesheet" href="/assets/theme.css"><link rel="stylesheet" href="/assets/workbench.css">' +
          '<link rel="stylesheet" href="/assets/live-workspace.css"></head><body><main>' +
          '<header class="topbar"><div class="topbar-inner"><button id="mode-video">作品解析</button><button id="mode-live">直播管理</button></div></header>' +
          '<div class="panorama"></div><div class="workbench"></div></main>' +
          '<script src="/fixture.js"></script><script src="/assets/live-workspace.js"></script></body></html>', 200, 'text/html; charset=utf-8');
      }
      if (p === '/fixture.js') return send(
        "window.violations=[];window.hlsSources=[];window.hlsInstances=[];window.hlsDestroyed=0;window.hlsScriptLoads=0;window.apiCalls=0;" +
        "document.addEventListener('securitypolicyviolation',e=>window.violations.push(e.violatedDirective));" +
        "document.getElementById('mode-live').addEventListener('click',()=>document.body.classList.add('live'));" +
        "document.getElementById('mode-video').addEventListener('click',()=>document.body.classList.remove('live'));" +
        "Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{if(window.copyFail)throw Error('denied');window.copied=text;}}});" +
        (options.forceHls || options.nativeHls !== undefined ? "const originalCanPlay=HTMLMediaElement.prototype.canPlayType;HTMLMediaElement.prototype.canPlayType=function(type){return type==='application/vnd.apple.mpegurl'?" + JSON.stringify(options.forceHls ? '' : options.nativeHls) + ":originalCanPlay.call(this,type)};" : '') +
        (options.fallback || options.entry ? '' : "const apiFetch=(...args)=>{window.apiCalls++;return fetch(...args)};const readJsonResponse=r=>r.json();"), 200, 'application/javascript');
      if (p === '/assets/players/hls.min.js') {
        if (hlsBarrier) { const barrier = hlsBarrier; hlsBarrier = null; barrier.hit(); await barrier.wait; }
        if (options.hlsUnavailable) return send('',503,'application/javascript');
        return send(
          "window.hlsScriptLoads++;window.Hls=class {static Events={ERROR:'error'};static isSupported(){return " + JSON.stringify(options.hlsSupported !== false) + "}" +
          "constructor(){window.hlsInstances.push(this)}on(event,handler){this.onError=handler}attachMedia(v){this.video=v;" +
          (options.hlsAttachFailure ? "throw Error('模拟 HLS 初始化失败');" : '') + "}" +
          "loadSource(url){window.hlsSources.push(url)}destroy(){window.hlsDestroyed++;this.destroyed=true;this.video=null;this.onError=null}};",200,'application/javascript');
      }
      if (p.startsWith('/assets/')) {
        const allowed = new Set(['theme.css','workbench.css','live-workspace.css','live-workspace.js','coast.svg','harbor.svg',
          ...(options.entry ? ['workbench.js','studio.js','studio.css','platforms.js','x-download-mark.svg','conductor.svg'] : [])]);
        const name = p.slice('/assets/'.length);
        assert.ok(allowed.has(name), 'unapproved asset ' + name);
        return send(fs.readFileSync(path.join(web,'assets',name)),200,name.endsWith('.css') ? 'text/css' : name.endsWith('.js') ? 'application/javascript' : 'image/svg+xml');
      }
      if (p === '/favicon.ico') return send('',204,'image/x-icon');
      if (p.startsWith('/api/live/play/')) return send('',204,'application/vnd.apple.mpegurl');
      if (p === '/api/health') return send({ok:true,desktop:Boolean(options.desktop),yt_dlp:true,streamlink:true,ffmpeg:true,
        douk_downloader:false,wechat_mode:'official',resolver_mode:'local',version:'fixture'});
      let payload, binary, bodyBytes = 0;
      if (req.method === 'POST') {
        const chunks = []; for await (const chunk of req) chunks.push(chunk);
        const body = Buffer.concat(chunks);
        bodyBytes = body.length;
        if (req.headers['content-type'] === 'application/octet-stream') {
          binary = body; payload = {bytes:body.length,offset:Number(url.searchParams.get('offset'))};
        } else {
          assert.match(req.headers['content-type'], /application\/json/);
          payload = JSON.parse(body.toString('utf8'));
        }
      }
      calls.push({method:req.method,path:p,payload,bodyBytes});
      if (!binary && bodyBytes > 32 * 1024) return send({success:false,error:'模拟共享站 32KiB 请求上限'},413);
      if (failNext.has(p)) {
        const failure = failNext.get(p);
        if (!failure.when || failure.when(payload)) {
          failNext.delete(p);
          return send(failure.body ?? {success:false,error:failure.error}, failure.status || 503, failure.type || 'application/json');
        }
      }
      if (p === '/api/live/workspace') return ok(data);
      if (p === '/api/live/parse') return ok({source:payload.url,title:'集成测试直播',platform:'哔哩哔哩',is_live:true,
        formats:[{stream_name:'entry-quality',quality:'实际档位',recordable:true,protocol:'flv',url:''}]});
      if (p === '/api/live/uploads') {
        const id = 'upload-' + (++next);
        const record = {id,room_id:'uploaded',room_name:'本机上传',title:payload.name,filename:payload.name,
          bytes:0,status:'uploading',duration:0};
        data.replays.push(record); uploads.set(id,{name:payload.name,size:payload.size,offset:0,record,completeAttempts:0});
        return ok({upload_id:id,offset:0,chunk_url:'/api/live/uploads/' + id + '/chunk',complete_url:'/api/live/uploads/' + id + '/complete'});
      }
      let uploadMatch = p.match(/^\/api\/live\/uploads\/([^/]+)(?:\/(chunk|complete))?$/);
      if (uploadMatch) {
        const task = uploads.get(uploadMatch[1]); assert.ok(task);
        if (!uploadMatch[2]) return ok({upload_id:uploadMatch[1],offset:task.offset,bytes:task.offset,status:task.record.status});
        if (uploadMatch[2] === 'chunk') {
          assert.ok(binary && binary.length > 0 && binary.length <= 4 * 1024 * 1024,'bounded binary chunks');
          assert.equal(payload.offset,task.offset,'client resumes at server-confirmed offset');
          assert.equal(binary[0],0x71,'the selected file contents are sent');
          task.offset += binary.length; task.record.bytes = task.offset;
          if (chunkBarrier) { const barrier = chunkBarrier; chunkBarrier = null; barrier.hit(); await barrier.wait; }
          if (options.uploadLostAck && !task.lostAck && payload.offset === 4 * 1024 * 1024) {
            task.lostAck = true; return send({success:false,error:'模拟分块响应丢失，服务已接收分块'},503);
          }
          return ok({upload_id:uploadMatch[1],offset:task.offset,bytes:task.offset});
        }
        task.completeAttempts++;
        assert.equal(task.offset,task.size);
        if (options.failCompleteOnce && task.completeAttempts === 1) return send({success:false,error:'模拟入库中断，请重试'},503);
        Object.assign(task.record,{status:'ready',play_url:'/api/live/replays/' + uploadMatch[1] + '/file',
          download_url:'/api/live/replays/' + uploadMatch[1] + '/file?download=1'});
        return ok(task.record);
      }
      if (p === '/api/live/rooms' && req.method === 'POST') {
        assert.equal('targets' in payload,false,'room creation excludes targets');
        const room = {...payload,id:'room-new-' + (++next),status:'waiting',targets:[],relays:[],detail:{},relay_enabled:false};
        data.rooms.push(room); return ok(room);
      }
      let match = p.match(/^\/api\/live\/rooms\/([^/]+)\/targets\/upsert$/);
      if (match) {
        const room = data.rooms.find(room=>room.id === match[1]); assert.ok(room);
        assert.equal('targets' in payload,false,'upsert receives one target');
        const index = room.targets.findIndex(item=>item.id === payload.id);
        const saved = target(payload,room.targets[index]);
        if (index < 0) room.targets.push(saved); else room.targets[index] = saved;
        return ok(room);
      }
      match = p.match(/^\/api\/live\/rooms\/([^/]+)\/targets\/([^/]+)\/delete$/);
      if (match) {
        const room = data.rooms.find(room=>room.id === match[1]); assert.ok(room);
        assert.deepEqual(payload,{});
        room.targets = room.targets.filter(item=>item.id !== match[2]);
        room.relay_enabled = room.targets.some(item=>item.enabled);
        return ok(room);
      }
      match = p.match(/^\/api\/live\/rooms\/([^/]+)\/([^/]+)$/);
      if (match) {
        const room = data.rooms.find(room => room.id === match[1]); assert.ok(room);
        const action = match[2];
        if (action === 'access') return ok({hls_url:options.badMedia ? 'javascript:window.injected=true' : '/api/live/play/' + room.id + '/private-token/index.m3u8',
          ...(room.source_kind === 'obs' ? {rtmp_server:'rtmp://127.0.0.1/live',stream_key:'private-publish-key',rtmp_publish_url:'rtmp://127.0.0.1/live/private-publish-key'} : {})});
        if (action === 'monitor') room.monitor_enabled = payload.enabled;
        if (action === 'record') { room.record_enabled = payload.enabled; if (payload.enabled) room.monitor_enabled = true; }
        assert.notEqual(action,'targets','full target-list writes are forbidden');
        if (action === 'update') {
          assert.equal('targets' in payload,false,'room updates exclude targets');
          Object.assign(room,payload);
        }
        if (action === 'relay') {
          for (const target of room.targets) if (!payload.target_id || payload.target_id === target.id) target.enabled = payload.enabled;
          room.relay_enabled = room.targets.some(target => target.enabled);
          // Desired enabled state may exist while the source is offline; no fake worker snapshot.
          room.relays = [];
        }
        if (action === 'delete') data.rooms = data.rooms.filter(item => item !== room);
        return ok(room);
      }
      match = p.match(/^\/api\/live\/replays\/([^/]+)\/(file|delete|retry)$/);
      if (match) {
        const replay = data.replays.find(item => item.id === match[1]); assert.ok(replay);
        if (match[2] === 'file') {
          if (url.searchParams.has('download')) res.setHeader('Content-Disposition','attachment; filename="recording.mp4"');
          return send(url.searchParams.has('download') ? 'synthetic non-media fixture' : '',url.searchParams.has('download') ? 200 : 204,'video/mp4');
        }
        if (match[2] === 'delete') { data.replays = data.replays.filter(item=>item !== replay); return ok({deleted:true}); }
        if (match[2] === 'retry') { replay.status = 'archiving'; replay.error = ''; return ok(replay); }
      }
      if (p === '/api/live/pushes') {
        assert.equal(payload.targets.length,1,'each push request contains exactly one target');
        const replay = payload.replay_id ? data.replays.find(item=>item.id === payload.replay_id) : null;
        if (payload.replay_id) assert.equal(replay?.status,'ready');
        else assert.ok(data.health.desktop && payload.local_path,'local paths remain desktop only');
        const pushes = payload.targets.map(target=>({id:'push-' + (++next),name:target.name,source_name:replay?.title || payload.local_path,status:'starting',loop:payload.loop}));
        data.pushes.push(...pushes); return ok(pushes);
      }
      match = p.match(/^\/api\/live\/pushes\/([^/]+)\/stop$/);
      if (match) { const push = data.pushes.find(item=>item.id === match[1]); push.status = 'stopped'; return ok(push); }
      if (p === '/api/live/obs/profiles') {
        let profile = data.obs_profiles.find(item => item.id === payload.id);
        if (!profile) { profile = {id:'obs-' + (++next)}; data.obs_profiles.push(profile); }
        Object.assign(profile,{name:payload.name,url:payload.url,configured:profile.configured || Boolean(payload.password)});
        return ok(profile);
      }
      match = p.match(/^\/api\/live\/obs\/profiles\/([^/]+)\/(delete|action|status)$/);
      if (match) {
        if (match[2] === 'delete') { data.obs_profiles = data.obs_profiles.filter(item=>item.id !== match[1]); return ok({deleted:true}); }
        if (match[2] === 'status') return ok({version:{obsVersion:'fixture'},stream:{outputActive:streamActive,outputDuration:15000,outputBytes:4096},record:{outputActive:recordActive}});
        if (payload.action === 'start_stream') streamActive = true;
        if (payload.action === 'stop_stream') streamActive = false;
        if (payload.action === 'start_record') recordActive = true;
        if (payload.action === 'stop_record') recordActive = false;
        return ok({});
      }
      failures.push('Unexpected request ' + req.method + ' ' + p); return send({success:false,error:'unhandled'},404);
    } catch (error) { failures.push(error.stack); res.writeHead(500).end(); }
  });
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  return {server,origin:'http://127.0.0.1:' + server.address().port,data,calls,failures,failNext,rawTargets,uploads,
    holdHls() {
      let release, hit;
      const wait = new Promise(resolve=>{release=resolve;});
      const entered = new Promise(resolve=>{hit=resolve;});
      hlsBarrier = {wait,hit};
      return {entered,release};
    },
    holdChunk() {
      let release, hit;
      const wait = new Promise(resolve=>{release=resolve;});
      const entered = new Promise(resolve=>{hit=resolve;});
      chunkBarrier = {wait,hit,release};
      return {entered,release};
    }};
}
async function withPage(browser, options, run) {
  const env = await fixture(options);
  const page = await browser.newPage({viewport:{width:options.width || 1440,height:900},reducedMotion:'reduce',acceptDownloads:true});
  const errors = [];
  page.setDefaultTimeout(6500);
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',route => {
    if (new URL(route.request().url()).origin !== env.origin) { errors.push('external request'); return route.abort(); }
    return route.continue();
  });
  try {
    await page.goto(env.origin);
    await page.waitForFunction(()=>typeof window.liveWorkspaceAdd === 'function');
    assert.equal(await page.locator('#live-workspace').isVisible(),false);
    assert.equal(env.calls.length,0,'do not poll outside live mode');
    await page.locator('#mode-live').click();
    await page.locator('#lw-panel-rooms .lw-card, #lw-panel-rooms .lw-empty').first().waitFor();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.startsWith('最近同步'));
    await page.getByLabel('自动刷新').uncheck();
    await run(page,env);
    assert.deepEqual(errors,[],'no unhandled browser errors');
    assert.deepEqual(await page.evaluate(()=>window.violations),[],'compatible with strict CSP');
    assert.deepEqual(env.failures,[],'all requests use declared local APIs');
    assert.equal(await page.evaluate(()=>Boolean(window.injected)),false,'untrusted titles are text');
    assert.equal(await page.locator('#live-workspace [onclick], #live-workspace [onerror], #live-workspace [style]').count(),0);
    const stored = await page.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}));
    if (options.entry) assert.ok(!/fixture-private-key|private-publish-key/.test(stored),'no credentials in entry history');
    else assert.equal(stored, '{}','no credential persistence in browser storage');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true,'page fits viewport');
  } finally { await page.close(); await new Promise(resolve=>env.server.close(resolve)); }
}
const dialog = page => page.getByRole('dialog');
const room = page => page.locator('[data-room-id="room-main"]');
const tab = (page,name) => page.locator('#lw-tab-' + name).click();
const submit = (page,label) => dialog(page).getByRole('button',{name:label,exact:true}).click();
const closed = page => page.locator('#lw-dialog').waitFor({state:'detached'});
const postCalls = env => env.calls.filter(call=>call.method === 'POST');
const recordingCount = page => page.locator('.lw-stat').filter({has:page.getByText('录制中',{exact:true})}).locator('strong');
async function addTarget(page,name = '新频道',url = secretTarget) {
  await dialog(page).getByRole('button',{name:'添加目标',exact:true}).click();
  const row = dialog(page).locator('.lw-target-edit').last();
  await row.getByLabel('目标名称',{exact:true}).fill(name);
  await row.getByLabel(/^推流地址/).fill(url);
}
async function layout(page) {
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true,'responsive page');
  assert.equal(await page.locator('#live-workspace').evaluate(el=>el.scrollWidth <= el.clientWidth + 1),true,'responsive workspace');
  if (await dialog(page).count()) assert.equal(await dialog(page).evaluate(el=>el.scrollWidth <= el.clientWidth + 1),true,'responsive dialog');
}
async function playerSelection(browser) {
  await withPage(browser,{width:390,nativeHls:'maybe'},async(page,env)=>{
    assert.equal(await page.evaluate(()=>document.createElement('video').canPlayType('application/vnd.apple.mpegurl')),'maybe');
    assert.equal(await page.evaluate(()=>typeof MediaSource === 'function'),true,'Chrome exposes MSE');
    await tab(page,'replays');
    await page.locator('[data-replay-id=replay-ready]').getByRole('button',{name:'播放回放'}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-player video')?.getAttribute('src'));
    assert.equal(await dialog(page).locator('video').getAttribute('src'),env.origin + '/api/live/replays/replay-ready/file');
    assert.equal(await page.evaluate(()=>window.hlsScriptLoads),0,'ordinary replays do not load Hls.js');
    await page.keyboard.press('Escape'); await closed(page);
    await tab(page,'rooms');
    await room(page).getByRole('button',{name:'预览',exact:true}).click();
    await page.waitForFunction(()=>window.hlsSources.length === 1);
    assert.equal(await page.evaluate(()=>Hls.isSupported()),true);
    assert.equal(await dialog(page).locator('video').getAttribute('src'),null,'native maybe must not select native HLS when MSE is supported');
    assert.equal(await page.evaluate(()=>window.hlsSources[0]),env.origin + '/api/live/play/room-main/private-token/index.m3u8');
    await dialog(page).locator('video').evaluate(video=>{
      window.closedVideo = video; window.cleanupCalls = {pause:0,load:0};
      const pause = video.pause.bind(video), load = video.load.bind(video);
      video.pause = () => { window.cleanupCalls.pause++; pause(); };
      video.load = () => { window.cleanupCalls.load++; load(); };
    });
    await page.keyboard.press('Escape'); await closed(page);
    assert.deepEqual(await page.evaluate(()=>window.cleanupCalls),{pause:1,load:1});
    assert.deepEqual(await page.evaluate(()=>({destroyed:window.hlsDestroyed,detached:window.hlsInstances[0].video === null,
      connected:window.closedVideo.isConnected,src:window.closedVideo.getAttribute('src'),paused:window.closedVideo.paused})),
      {destroyed:1,detached:true,connected:false,src:null,paused:true});
    await room(page).getByRole('button',{name:'预览',exact:true}).click();
    await page.waitForFunction(()=>window.hlsSources.length === 2);
    await dialog(page).locator('video').evaluate(video=>{ window.closedVideo = video; });
    await page.evaluate(()=>document.body.classList.remove('live')); await closed(page);
    assert.equal(await page.evaluate(()=>window.hlsDestroyed),2,'leaving live mode destroys the second instance once');
    assert.equal(await page.evaluate(()=>window.hlsScriptLoads),1,'the local Hls.js asset is reused');
    assert.equal(await page.evaluate(()=>window.hlsInstances.every(instance=>instance.destroyed && instance.video === null && instance.onError === null)),true);
    assert.equal(await page.evaluate(()=>window.closedVideo.getAttribute('src')),null);
  });
  for (const options of [
    {nativeHls:'maybe',hlsSupported:false,native:true},
    {nativeHls:'maybe',hlsUnavailable:true,native:true},
    {nativeHls:'maybe',hlsAttachFailure:true,native:true},
    {nativeHls:'',hlsSupported:false,native:false},
    {nativeHls:'',hlsUnavailable:true,native:false},
  ]) {
    await withPage(browser,{width:390,...options},async(page,env)=>{
      await room(page).getByRole('button',{name:'预览',exact:true}).click();
      if (options.native) {
        await page.waitForFunction(()=>document.querySelector('.lw-player video')?.getAttribute('src'));
        assert.equal(await dialog(page).locator('video').getAttribute('src'),env.origin + '/api/live/play/room-main/private-token/index.m3u8');
      } else {
        await dialog(page).locator('.lw-player-note.lw-error').waitFor();
        assert.equal(await dialog(page).locator('video').getAttribute('src'),null,'no native fallback without native support');
        assert.match(await dialog(page).locator('.lw-player-note').innerText(),/组件加载失败|不支持 HLS/);
      }
      assert.equal(await page.evaluate(()=>window.hlsSources.length),0);
      const destroyed = options.hlsAttachFailure ? 1 : 0;
      assert.equal(await page.evaluate(()=>window.hlsDestroyed),destroyed,'a partial Hls.js instance is destroyed before fallback');
      await dialog(page).locator('video').evaluate(video=>{ window.closedVideo = video; });
      await layout(page); await page.keyboard.press('Escape'); await closed(page);
      assert.equal(await page.evaluate(()=>window.hlsDestroyed),destroyed,'closing does not destroy a failed instance twice');
      assert.equal(await page.evaluate(()=>window.closedVideo.getAttribute('src')),null);
      assert.equal(await page.evaluate(()=>window.closedVideo.paused),true);
    });
  }
  await withPage(browser,{width:390,nativeHls:'maybe'},async(page,env)=>{
    const barrier = env.holdHls();
    try {
      await room(page).getByRole('button',{name:'预览',exact:true}).click();
      await barrier.entered;
      await dialog(page).locator('video').evaluate(video=>{ window.closedVideo = video; });
      await page.keyboard.press('Escape'); await closed(page);
      barrier.release();
      await page.waitForFunction(()=>window.hlsScriptLoads === 1);
      assert.equal(await page.evaluate(()=>window.hlsInstances.length),0,'late script completion never creates a disposed player');
      assert.equal(await page.evaluate(()=>window.closedVideo.getAttribute('src')),null);
      assert.equal(await page.evaluate(()=>window.closedVideo.isConnected),false);
      await room(page).getByRole('button',{name:'预览',exact:true}).click();
      await page.waitForFunction(()=>window.hlsSources.length === 1);
      await page.keyboard.press('Escape'); await closed(page);
      assert.equal(await page.evaluate(()=>window.hlsDestroyed),1);
    } finally { barrier.release(); }
  });
  console.log('MOCKED player selection: native maybe + MSE prefers local Hls.js; guarded native fallback, direct replay src, exact cleanup, failed initialization and close during script loading passed');
}
async function desktop(browser) {
  await withPage(browser,{desktop:true},async(page,env)=>{
    assert.ok(await page.evaluate(()=>window.apiCalls > 0),'uses global lexical apiFetch');
    assert.equal(await room(page).locator('h3').innerText(),unsafeTitle);
    const start = postCalls(env).length;
    await room(page).locator('[data-action=record]').click();
    await page.waitForFunction(()=>document.querySelector('[data-room-id="room-main"] [data-action=record]').getAttribute('aria-checked') === 'true');
    assert.deepEqual(postCalls(env).slice(start).map(call=>[call.path,call.payload]),[['/api/live/rooms/room-main/record',{enabled:true}]]);
    assert.equal(env.data.rooms[0].monitor_enabled,true);
    assert.equal(await room(page).locator('[data-action=record]').innerText(),'关闭自动录制');
    assert.equal(await recordingCount(page).innerText(),'0','enabling the policy alone does not start a capture');
    assert.equal(await room(page).locator('.lw-capture').getByText('未录制',{exact:true}).count(),1);
    await room(page).locator('[data-action=record]').click();
    await page.waitForFunction(()=>document.querySelector('[data-room-id="room-main"] [data-action=record]').getAttribute('aria-checked') === 'false');
    assert.equal(env.data.rooms[0].monitor_enabled,true,'stopping recording does not stop monitor');
    await room(page).locator('[data-action=monitor]').click();
    await page.waitForFunction(()=>document.querySelector('[data-room-id="room-main"] [data-action=monitor]').getAttribute('aria-checked') === 'false');
    await room(page).locator('[data-action=target-relay]').click();
    await room(page).getByRole('button',{name:'停止转推',exact:true}).waitFor();
    assert.deepEqual(postCalls(env).at(-1).payload,{enabled:true,target_id:'target-one'});
    assert.equal(env.data.rooms[0].record_enabled,false,'relay does not enable recording');
    await room(page).locator('[data-action=target-relay]').click();
    await room(page).getByRole('button',{name:'启动转推',exact:true}).waitFor();
    assert.deepEqual(postCalls(env).at(-1).payload,{enabled:false,target_id:'target-one'},'can stop a target waiting for an offline source');
    await room(page).locator('[data-action=all-relay]').click();
    await room(page).getByRole('button',{name:'停止全部转推'}).waitFor();
    assert.deepEqual(postCalls(env).at(-1).payload,{enabled:true});

    // Existing masked target edits retain the ID and server-side secret.
    await room(page).getByRole('button',{name:'管理目标'}).click();
    let editor = dialog(page).locator('.lw-target-edit').first();
    assert.equal(await editor.getByLabel(/^推流地址/).inputValue(),'');
    assert.match(await editor.getByLabel(/^推流地址/).getAttribute('placeholder'),/\/\*\*\*$/);
    await editor.getByLabel('目标名称',{exact:true}).fill('改名频道');
    await addTarget(page,'可删除的目标');
    await dialog(page).locator('.lw-target-edit').last().getByRole('button',{name:'删除目标'}).click();
    await submit(page,'保存目标'); await closed(page);
    assert.equal(postCalls(env).at(-1).path,'/api/live/rooms/room-main/targets/upsert');
    assert.deepEqual(postCalls(env).at(-1).payload,{id:'target-one',name:'改名频道'});
    assert.equal(env.rawTargets.get('target-one'),secretTarget);

    // The entry point used by the old recording button preserves all supplied defaults.
    await page.evaluate(({source,title})=>window.liveWorkspaceAdd({source,title,quality:'hd',monitor_enabled:true,record_enabled:true,
      formats:[{stream_name:'hd',quality:'实际高清'}]}),{source,title:unsafeTitle});
    assert.equal(await dialog(page).getByLabel('画质',{exact:false}).inputValue(),'hd');
    assert.ok(await dialog(page).getByLabel(/^开启自动录制/).isChecked());
    assert.ok(await dialog(page).getByLabel(/^开启监控/).isChecked());
    assert.equal(await dialog(page).getByLabel('直播链接或完整分享文字',{exact:true}).inputValue(),source);
    for (let index=0;index<13;index++) await addTarget(page,'频道 ' + index,'rtmps://my-server.invalid/live/key-' + index + 'x'.repeat(3000));
    assert.equal(await dialog(page).locator('.lw-target-edit').count(),13,'no arbitrary target limit');
    await layout(page);
    await submit(page,'添加直播间'); await closed(page);
    const created = postCalls(env).findLast(call=>call.path === '/api/live/rooms').payload;
    assert.equal('targets' in created,false); assert.equal(created.source,source);
    const createdRoom = env.data.rooms.find(item=>item.name === unsafeTitle && item.id !== 'room-main');
    assert.equal(createdRoom.targets.length,13);
    const targetWrites = postCalls(env).filter(call=>call.path === '/api/live/rooms/' + createdRoom.id + '/targets/upsert');
    assert.equal(targetWrites.length,13);
    assert.ok(targetWrites.reduce((sum,call)=>sum + call.bodyBytes,0) > 32 * 1024,'aggregate targets exceed the shared request limit');
    assert.ok(targetWrites.every(call=>call.bodyBytes < 32 * 1024),'each target stays within the request limit');
    assert.ok(createdRoom.targets.every(item=>!item.enabled),'saving new targets never starts relays');
    assert.equal(created.quality,'hd'); assert.equal(created.record_enabled,true);
    assert.equal(created.segment_seconds,0); assert.equal(created.retention_days,0);

    // Mutation failures stay in the dialog, preserve input and redact target keys.
    await room(page).getByRole('button',{name:'编辑',exact:true}).click();
    assert.equal(await dialog(page).getByLabel('来源类型',{exact:true}).isDisabled(),true);
    await dialog(page).getByLabel('录制分段（秒）',{exact:true}).fill('123456789.5');
    await dialog(page).getByLabel('回放保留（天）',{exact:true}).fill('0.5');
    env.failNext.set('/api/live/rooms/room-main/update',{error:'无法写入 ' + secretTarget});
    await submit(page,'保存修改');
    await dialog(page).getByRole('alert').waitFor();
    assert.ok(!(await dialog(page).innerText()).includes('fixture-private-key'));
    assert.equal(await dialog(page).getByLabel('录制分段（秒）',{exact:true}).inputValue(),'123456789.5');
    await submit(page,'保存修改'); await closed(page);
    assert.equal(postCalls(env).at(-1).payload.segment_seconds,123456789.5,'no duration business cap');
    assert.equal(postCalls(env).at(-1).payload.retention_days,0.5);
    assert.equal('source_kind' in postCalls(env).at(-1).payload,false);

    // Preview uses only the access endpoint, never raw platform format URLs.
    await room(page).getByRole('button',{name:'预览',exact:true}).click();
    await page.waitForFunction(()=>window.hlsSources.length > 0 || document.querySelector('.lw-player video')?.getAttribute('src'));
    const used = await page.evaluate(()=>window.hlsSources.at(-1) || document.querySelector('.lw-player video').src);
    assert.equal(new URL(used).pathname,'/api/live/play/room-main/private-token/index.m3u8');
    await page.keyboard.press('Escape'); await closed(page);
    if (await page.evaluate(()=>window.hlsSources.length)) assert.equal(await page.evaluate(()=>window.hlsDestroyed),1);
    await page.locator('[data-room-id="room-obs"]').getByRole('button',{name:'访问与复制'}).click();
    await dialog(page).getByLabel('OBS 推流密钥',{exact:true}).waitFor();
    await dialog(page).getByRole('button',{name:'复制OBS 推流密钥',exact:true}).click();
    assert.equal(await page.evaluate(()=>window.copied),'private-publish-key');
    await page.evaluate(()=>{window.copyFail=true;});
    await dialog(page).getByRole('button',{name:'复制HLS 播放地址',exact:true}).click();
    assert.match(await dialog(page).innerText(),/已选中，请手动复制/);
    await page.keyboard.press('Escape'); await closed(page);
    assert.ok(!(await room(page).innerText()).includes('private-publish-key'));

    await tab(page,'replays');
    const ready = page.locator('[data-replay-id="replay-ready"]');
    assert.equal(await ready.getByRole('link',{name:'下载原文件'}).getAttribute('href'),env.origin + '/api/live/replays/replay-ready/file?download=1');
    const download = page.waitForEvent('download'); await ready.getByRole('link',{name:'下载原文件'}).click();
    assert.equal((await download).suggestedFilename(),'recording.mp4');
    await ready.getByRole('button',{name:'播放回放'}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-player video')?.getAttribute('src'));
    assert.equal(await dialog(page).locator('video').getAttribute('src'),env.origin + '/api/live/replays/replay-ready/file');
    await page.keyboard.press('Escape'); await closed(page);
    assert.equal(await page.locator('[data-replay-id="replay-pending"]').getByRole('button',{name:'删除回放'}).isDisabled(),true);
    await page.locator('[data-replay-id="replay-error"]').getByRole('button',{name:'重试归档'}).click();
    await page.locator('[data-replay-id="replay-error"] [data-status=archiving]').waitFor();
    assert.equal(postCalls(env).at(-1).path,'/api/live/replays/replay-error/retry');
    await ready.getByRole('button',{name:'重新推流'}).click();
    await addTarget(page,'回放频道 A'); await addTarget(page,'回放频道 B','rtmp://my-server.invalid/live/other-key');
    await dialog(page).getByLabel(/^循环推流/).check();
    await dialog(page).getByLabel(/^转码兼容模式/).check();
    await submit(page,'开始推流'); await closed(page);
    const pushed = postCalls(env).filter(call=>call.path === '/api/live/pushes');
    assert.equal(pushed.length,2);
    assert.deepEqual(pushed.map(call=>call.payload.targets.map(item=>item.name)),[['回放频道 A'],['回放频道 B']]);
    assert.ok(pushed.every(call=>call.payload.loop && call.payload.transcode && call.payload.replay_id === 'replay-ready'));
    assert.equal(await page.locator('#lw-panel-pushes').getAttribute('hidden'),null);
    assert.equal(await page.locator('#live-workspace [role=progressbar], #live-workspace progress').count(),0);
    await page.locator('[data-push-id="push-running"]').getByRole('button',{name:'停止推流'}).click();
    await page.locator('[data-push-id="push-running"] [data-status=stopped]').waitFor();
    await page.getByRole('button',{name:'本机文件推流',exact:true}).click();
    await dialog(page).getByLabel(/^本机媒体文件完整路径/).fill('/Users/test/Movies/fixture.mp4');
    await addTarget(page,'本机文件频道');
    await submit(page,'开始推流'); await closed(page);
    assert.equal(postCalls(env).at(-1).payload.local_path,'/Users/test/Movies/fixture.mp4');

    await tab(page,'obs');
    const obs = page.locator('[data-obs-id="obs-one"]');
    assert.match(await page.locator('#lw-panel-obs').innerText(),/服务器部署时并非浏览器所在电脑/);
    await obs.getByRole('button',{name:'查询状态'}).click();
    await obs.getByText('直播输出：已停止',{exact:true}).waitFor();
    for (const [label,action] of [['开始 OBS 直播','start_stream'],['停止 OBS 直播','stop_stream'],['开始 OBS 录制','start_record'],['停止 OBS 录制','stop_record']]) {
      await obs.getByRole('button',{name:label,exact:true}).click();
      await page.waitForFunction(()=>!document.querySelector('[data-obs-id="obs-one"] [aria-busy]'));
      assert.deepEqual(postCalls(env).findLast(call=>call.path.endsWith('/action')).payload,{action});
    }
    await obs.getByRole('button',{name:'设置直播源'}).click();
    await dialog(page).getByLabel('直播间',{exact:true}).selectOption('room-main');
    await dialog(page).getByLabel('OBS 输入源名称',{exact:true}).fill('我的媒体源');
    await submit(page,'设置直播源'); await closed(page);
    assert.deepEqual(postCalls(env).at(-1).payload,{action:'set_source',room_id:'room-main',input_name:'我的媒体源'});
    await obs.getByRole('button',{name:'编辑配置'}).click();
    assert.equal(await dialog(page).getByLabel(/^WebSocket 密码/).inputValue(),'');
    await dialog(page).getByLabel('配置名称',{exact:true}).fill('修改后的 OBS');
    await submit(page,'保存 OBS 配置'); await closed(page);
    assert.equal('password' in postCalls(env).at(-1).payload,false,'blank OBS password preserves existing credentials');
    await page.getByRole('button',{name:'添加 OBS 配置',exact:true}).click();
    await dialog(page).getByLabel('配置名称',{exact:true}).fill('新 OBS');
    await dialog(page).getByLabel(/^WebSocket 密码/).fill('fixture-obs-secret');
    await submit(page,'保存 OBS 配置'); await closed(page);
    assert.equal(postCalls(env).at(-1).payload.password,'fixture-obs-secret');
    assert.ok(!(await page.locator('#lw-panel-obs').innerText()).includes('fixture-obs-secret'));

    // Server failure retains confirmed data; a later refresh recovers.
    env.failNext.set('/api/live/workspace',{error:'服务暂时离线'});
    await page.getByRole('button',{name:'刷新状态',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.includes('当前显示上次确认的数据'));
    await tab(page,'rooms'); assert.ok(await room(page).isVisible());
    await page.getByRole('button',{name:'刷新状态',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.startsWith('最近同步'));

    // Delete dialogs default to cancel; room removal preserves durable replays across reload.
    await room(page).getByRole('button',{name:'移除',exact:true}).click();
    assert.match(await dialog(page).innerText(),/已有回放|已归档/);
    assert.equal(await page.evaluate(()=>document.activeElement.textContent),'取消');
    await page.keyboard.press('Escape'); await closed(page); assert.ok(await room(page).isVisible());
    await room(page).getByRole('button',{name:'移除',exact:true}).click();
    await submit(page,'确认移除直播间'); await closed(page);
    assert.equal(await room(page).count(),0);
    await page.reload(); await page.locator('#mode-live').click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.startsWith('最近同步'));
    await tab(page,'replays'); await page.locator('[data-replay-id="replay-ready"]').waitFor();
    await page.locator('[data-replay-id="replay-ready"]').getByRole('button',{name:'删除回放'}).click();
    await submit(page,'确认删除回放'); await closed(page);
    assert.equal(env.data.replays.some(item=>item.id === 'replay-ready'),false);
    assert.ok(postCalls(env).every(call=>call.payload && typeof call.payload === 'object'));
    await layout(page);
  });
  console.log('MOCKED 1440px: independent switches/relays, 13 editable targets, recording defaults, credential preservation, HLS access, OBS, durable replay/download/retry/delete, file/replay push, failures and CSP passed');
}
async function targetChanges(browser) {
  await withPage(browser,{width:390,empty:true},async(page,env)=>{
    await page.getByRole('button',{name:'添加直播间',exact:true}).click();
    await dialog(page).getByLabel('直播间名称',{exact:true}).fill('分步创建的房间');
    await dialog(page).getByLabel('直播链接或完整分享文字',{exact:true}).fill(source);
    await dialog(page).getByLabel(/^开启监控/).uncheck();
    for (const name of ['新房 A','新房 B','新房 C']) await addTarget(page,name);
    const upsert = '/api/live/rooms/room-new-1/targets/upsert';
    env.failNext.set(upsert,{when:value=>value.name === '新房 B',error:'模拟第二个目标保存失败'});
    await submit(page,'添加直播间');
    await dialog(page).getByRole('alert').filter({hasText:'模拟第二个目标保存失败'}).waitFor();
    assert.match(await dialog(page).getByRole('alert').innerText(),/直播间基础设置已保存.*目标已保存 1 项更改/);
    assert.equal(env.data.rooms.length,1);
    assert.deepEqual(env.data.rooms[0].targets.map(item=>item.name),['新房 A']);
    const savedA = env.data.rooms[0].targets[0].id;
    assert.equal(await dialog(page).locator('.lw-target-edit').first().getByLabel(/^推流地址/).inputValue(),'');
    env.failNext.set(upsert,{when:value=>value.name === '新房 C',error:'模拟第三个目标保存失败'});
    await submit(page,'添加直播间');
    await dialog(page).getByRole('alert').filter({hasText:'模拟第三个目标保存失败'}).waitFor();
    assert.equal(postCalls(env).filter(call=>call.path === '/api/live/rooms').length,1,'retry keeps the created room');
    assert.equal(postCalls(env).filter(call=>call.path.endsWith('/update')).length,0,'unchanged base form is not reposted');
    assert.deepEqual(env.data.rooms[0].targets.map(item=>item.name),['新房 A','新房 B']);
    await dialog(page).getByLabel('直播间名称',{exact:true}).fill('继续保存后的房间');
    await submit(page,'添加直播间'); await closed(page);
    assert.equal(env.data.rooms.length,1);
    assert.equal(env.data.rooms[0].name,'继续保存后的房间');
    assert.equal(env.data.rooms[0].targets[0].id,savedA);
    assert.equal(env.data.rooms[0].targets.length,3);
    assert.deepEqual(postCalls(env).filter(call=>call.path === upsert).map(call=>call.payload.name),['新房 A','新房 B','新房 B','新房 C','新房 C']);
    assert.ok(postCalls(env).filter(call=>call.path === '/api/live/rooms' || call.path.endsWith('/update')).every(call=>!('targets' in call.payload)));
    assert.ok(env.data.rooms[0].targets.every(item=>!item.enabled));
    assert.equal(postCalls(env).some(call=>call.path.endsWith('/relay') || call.path === '/api/live/pushes'),false);
    await layout(page);
  });
  await withPage(browser,{width:390},async(page,env)=>{
    const main = env.data.rooms[0];
    main.targets[0].enabled = main.relay_enabled = true;
    for (const id of ['target-keep','target-remove-a','target-remove-b']) {
      main.targets.push({...copy(main.targets[0]),id,name:id,enabled:false});
      env.rawTargets.set(id,'rtmp://my-server.invalid/live/' + id);
    }
    await page.getByRole('button',{name:'刷新状态',exact:true}).click();
    await room(page).getByRole('heading',{name:'独立转推目标 · 4',exact:true}).waitFor();
    await room(page).getByRole('button',{name:'管理目标'}).click();
    await submit(page,'保存目标'); await closed(page);
    assert.equal(postCalls(env).length,0,'unchanged targets produce no POSTs');
    await room(page).getByRole('button',{name:'管理目标'}).click();
    const rows = dialog(page).locator('.lw-target-edit');
    await rows.first().getByLabel('目标名称',{exact:true}).fill('已改名频道');
    await rows.nth(3).getByRole('button',{name:'删除目标'}).click();
    await rows.nth(2).getByRole('button',{name:'删除目标'}).click();
    await addTarget(page,'新增 A'); await addTarget(page,'新增 B');
    const upsert = '/api/live/rooms/room-main/targets/upsert';
    env.failNext.set(upsert,{when:value=>value.name === '新增 B',error:'模拟新增目标失败'});
    await submit(page,'保存目标');
    await dialog(page).getByRole('alert').filter({hasText:'模拟新增目标失败'}).waitFor();
    assert.match(await dialog(page).getByRole('alert').innerText(),/目标已保存 2 项更改，已删除 0 个/);
    const savedA = main.targets.find(item=>item.name === '新增 A').id;
    assert.ok(main.targets.some(item=>item.id === 'target-remove-a'),'deletions wait until upserts finish');
    const deleteB = '/api/live/rooms/room-main/targets/target-remove-b/delete';
    env.failNext.set(deleteB,{error:'模拟删除目标失败'});
    await submit(page,'保存目标');
    await dialog(page).getByRole('alert').filter({hasText:'模拟删除目标失败'}).waitFor();
    assert.match(await dialog(page).getByRole('alert').innerText(),/目标已保存 3 项更改，已删除 1 个/);
    assert.equal(main.targets.find(item=>item.name === '新增 A').id,savedA);
    assert.equal(main.targets.some(item=>item.id === 'target-remove-a'),false);
    await submit(page,'保存目标'); await closed(page);
    assert.deepEqual(main.targets.map(item=>item.name),['已改名频道','target-keep','新增 A','新增 B']);
    assert.equal(main.targets[0].enabled,true,'existing relay policy is preserved');
    assert.ok(main.targets.slice(2).every(item=>!item.enabled),'new relays remain disabled');
    assert.equal(env.rawTargets.get('target-one'),secretTarget);
    const upserts = postCalls(env).filter(call=>call.path === upsert);
    assert.deepEqual(upserts.map(call=>call.payload.name),['已改名频道','新增 A','新增 B','新增 B']);
    assert.deepEqual(upserts[0].payload,{id:'target-one',name:'已改名频道'});
    assert.equal(postCalls(env).filter(call=>call.path.endsWith('/target-remove-a/delete')).length,1);
    assert.equal(postCalls(env).filter(call=>call.path === deleteB).length,2);
    const before = postCalls(env).length;
    await room(page).getByRole('button',{name:'管理目标'}).click();
    await submit(page,'保存目标'); await closed(page);
    assert.equal(postCalls(env).length,before,'completed changes are not reposted on a later no-op save');
    await room(page).getByRole('button',{name:'编辑',exact:true}).click();
    await dialog(page).locator('.lw-target-edit').first().getByLabel(/^推流地址/).fill('rtmps://my-server.invalid/live/replaced-secret');
    await submit(page,'保存修改'); await closed(page);
    assert.deepEqual(postCalls(env).slice(before).map(call=>call.path),['/api/live/rooms/room-main/update',upsert]);
    assert.equal(postCalls(env).at(-1).payload.id,'target-one');
    assert.equal(env.rawTargets.get('target-one'),'rtmps://my-server.invalid/live/replaced-secret');
    assert.equal(postCalls(env).some(call=>call.path.endsWith('/relay') || call.path === '/api/live/pushes'),false);
    await layout(page);
  });
  console.log('MOCKED incremental targets: room base excludes targets, partial creation reuses room/target IDs, changed-only upserts, omitted secrets, per-target deletion/retry, no-op skips and no automatic relay passed');
}
async function pushRetries(browser) {
  await withPage(browser,{width:390,desktop:true},async(page,env)=>{
    for (const kind of ['replay','file']) {
      if (kind === 'replay') {
        await tab(page,'replays');
        await page.locator('[data-replay-id=replay-ready]').getByRole('button',{name:'重新推流'}).click();
      } else {
        await tab(page,'pushes');
        await page.getByRole('button',{name:'本机文件推流',exact:true}).click();
        await dialog(page).getByLabel(/^本机媒体文件完整路径/).fill('/Users/test/Movies/multiple.mp4');
      }
      const names = ['A','B','C'].map(value=>kind + ' ' + value);
      for (const name of names) await addTarget(page,name,'rtmps://my-server.invalid/live/' + name.replace(' ','-') + 'x'.repeat(18000));
      await dialog(page).getByLabel(/^循环推流/).check();
      await dialog(page).getByLabel(/^转码兼容模式/).check();
      const before = postCalls(env).length, count = env.data.pushes.length;
      env.failNext.set('/api/live/pushes',{when:value=>value.targets[0].name === names[1],error:'模拟目标创建失败'});
      await submit(page,'开始推流');
      await dialog(page).getByRole('alert').filter({hasText:'模拟目标创建失败'}).waitFor();
      assert.ok((await dialog(page).getByRole('alert').innerText()).includes('已创建 1 / 3 个目标'));
      assert.equal(env.data.pushes.length,count + 1);
      assert.equal(await dialog(page).locator('.lw-target-edit').first().getByLabel('目标名称',{exact:true}).isDisabled(),true);
      assert.equal(await dialog(page).getByLabel(/^循环推流/).isDisabled(),true,'a partially created batch keeps its source/options');
      assert.equal(await dialog(page).locator('.lw-target-edit').nth(1).getByLabel('目标名称',{exact:true}).isDisabled(),false);
      await layout(page);
      await submit(page,'开始推流'); await closed(page);
      const writes = postCalls(env).slice(before);
      assert.ok(writes.every(call=>call.path === '/api/live/pushes' && call.payload.targets.length === 1 && call.bodyBytes < 32 * 1024));
      assert.ok(writes.reduce((sum,call)=>sum + call.bodyBytes,0) > 32 * 1024);
      assert.deepEqual(writes.map(call=>call.payload.targets[0].name),[names[0],names[1],names[1],names[2]],'retry skips the already-created target');
      assert.ok(writes.every(call=>call.payload.loop && call.payload.transcode));
      assert.ok(writes.every(call=>kind === 'replay' ? call.payload.replay_id === 'replay-ready' && !call.payload.local_path : call.payload.local_path === '/Users/test/Movies/multiple.mp4' && !call.payload.replay_id));
      assert.equal(env.data.pushes.length,count + 3);
      assert.equal(env.data.pushes.filter(item=>item.name === names[0]).length,1);
      await layout(page);
    }
  });
  console.log('MOCKED single-target pushes: replay and desktop file requests stay under 32KiB despite larger aggregate targets, retain partial progress, lock completed targets/source, and retry without duplicating successes passed');
}
async function statusClarity(browser) {
  await withPage(browser,{width:390},async(page,env)=>{
    const main = env.data.rooms[0];
    // Other enabled policies must not inflate the count of actual recordings.
    Object.assign(env.data.rooms[1],{record_enabled:true,capture:{status:'starting'}});
    env.data.rooms.push({...copy(main),id:'room-paused',name:'暂停监控的房间',record_enabled:true,
      monitor_enabled:false,status:'live',capture:{status:'running'},targets:[],relays:[]});
    const cases = [
      {name:'live capture with automatic recording',changes:{},recording:true},
      {name:'monitor off while recording policy remains on',changes:{monitor_enabled:false}},
      {name:'monitor off with a stale running relay',changes:{monitor_enabled:false,relays:[{target_id:'target-one',status:'running'}]}},
      {name:'automatic recording off with a running capture',changes:{record_enabled:false}},
      ...['waiting','connecting','offline','error','stopped'].map(value=>({name:'room ' + value,changes:{status:value}})),
      ...['starting','stopped','error'].map(value=>({name:'capture ' + value,changes:{capture:{status:value}}})),
      {name:'empty capture snapshot',changes:{capture:{}}},
      {name:'missing capture snapshot',changes:{capture:undefined}},
      {name:'disabled target with monitoring off',changes:{monitor_enabled:false},targetEnabled:false},
      {name:'recording resumes after monitoring returns',changes:{},recording:true},
    ];
    for (const test of cases) {
      Object.assign(main,{monitor_enabled:true,record_enabled:true,status:'live',capture:{status:'running'},relays:[]},test.changes);
      main.targets[0].enabled = test.targetEnabled !== false;
      main.relay_enabled = main.targets[0].enabled;
      await page.getByRole('button',{name:'刷新状态',exact:true}).click();
      await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.startsWith('最近同步'));
      assert.equal(await recordingCount(page).innerText(),test.recording ? '1' : '0',test.name);
      const policy = room(page).locator('[data-action=record]');
      assert.equal(await policy.innerText(),main.record_enabled ? '关闭自动录制' : '开启自动录制',test.name);
      assert.equal(await policy.getAttribute('aria-checked'),String(main.record_enabled),test.name);
      assert.equal(await policy.getAttribute('aria-label'),'自动录制：' + unsafeTitle,test.name);
      const capture = room(page).locator('.lw-capture');
      assert.equal(await capture.getByText(test.recording ? '录制中' : '未录制',{exact:true}).count(),1,test.name);
      assert.equal(await capture.getByText(test.recording ? '未录制' : '录制中',{exact:true}).count(),0,test.name);
      if (!main.monitor_enabled && main.capture?.status)
        assert.equal(await capture.getByText('上次采集：',{exact:true}).count(),1,test.name);
      const expectedTarget = !main.targets[0].enabled ? '已停止' : !main.monitor_enabled ? '已暂停，等待监控' : '等待开播';
      assert.equal(await room(page).locator('[data-target-id=target-one] .lw-status').innerText(),expectedTarget,test.name);
      await layout(page);
    }
    assert.equal(postCalls(env).length,0,'rendering status never changes the recording or relay policies');
  });
  console.log('MOCKED 390px status clarity: actual recording counts require monitoring, automatic recording, live source and running capture; policy labels, missing/stale capture, paused targets, resumption and no horizontal overflow passed');
}
async function mobile(browser,width) {
  await withPage(browser,{width,fallback:width === 320,forceHls:width === 320,desktop:false},async(page,env)=>{
    await layout(page);
    await page.evaluate(({source})=>window.dispatchEvent(new CustomEvent('xdownload:live-result',{detail:{source,title:'解析结果',formats:[{stream_name:'actual'}]}})),{source});
    await page.getByRole('button',{name:'添加到直播间',exact:true}).click();
    assert.equal(await dialog(page).getByLabel('直播链接或完整分享文字',{exact:true}).inputValue(),source);
    await addTarget(page,'移动端频道'); await layout(page);
    await page.keyboard.press('Escape'); await closed(page);
    await page.getByLabel('自动刷新').check();
    await room(page).getByRole('button',{name:'管理目标'}).click();
    await dialog(page).getByLabel('目标名称',{exact:true}).fill('尚未保存的输入');
    env.data.health.mediamtx = {available:true,running:false,error:'接入服务已停止'};
    const before = env.calls.length;
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
    await page.waitForFunction(()=>document.querySelector('.lw-health').textContent.includes('已安装，未运行'));
    assert.ok(env.calls.length > before);
    assert.equal(await dialog(page).getByLabel('目标名称',{exact:true}).inputValue(),'尚未保存的输入','refresh must preserve an unfinished dialog');
    await page.keyboard.press('Escape'); await closed(page);
    await page.getByLabel('自动刷新').uncheck();
    await tab(page,'pushes');
    assert.equal(await page.getByRole('button',{name:'本机文件推流',exact:true}).isDisabled(),true,'health.desktop controls file path availability');
    await page.getByRole('button',{name:'选择回放推流',exact:true}).click();
    assert.equal(await dialog(page).getByLabel('文件来源',{exact:true}).locator('option').count(),1);
    assert.equal(await dialog(page).getByLabel(/^本机媒体文件完整路径/).isVisible(),false);
    await layout(page); await page.keyboard.press('Escape'); await closed(page);
    for (const key of ['replays','obs','rooms']) { await tab(page,key); await layout(page); }
    await page.locator('#lw-tab-rooms').focus(); await page.keyboard.press('ArrowRight');
    assert.equal(await page.locator('#lw-tab-replays').getAttribute('aria-selected'),'true');
    await page.keyboard.press('End'); assert.equal(await page.locator('#lw-tab-obs').getAttribute('aria-selected'),'true');
    await page.keyboard.press('Home'); assert.equal(await page.locator('#lw-tab-rooms').getAttribute('aria-selected'),'true');
    await room(page).getByRole('button',{name:'预览',exact:true}).click();
    await page.waitForFunction(()=>window.hlsSources.length || document.querySelector('.lw-player video')?.getAttribute('src'));
    await layout(page);
    await page.evaluate(()=>document.body.classList.remove('live'));
    await closed(page);
    assert.equal(await page.locator('#live-workspace').isVisible(),false);
    const count = env.calls.length;
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
    assert.equal(env.calls.length,count,'do not refresh while hidden');
  });
  console.log('MOCKED',width,'px: responsive rooms/tabs/dialogs, event handoff, safe text, desktop gate, MediaMTX state, refresh without lost input, keyboard navigation and preview cleanup passed');
}
async function failures(browser) {
  await withPage(browser,{width:390,badMedia:true},async(page,env)=>{
    await room(page).getByRole('button',{name:'预览',exact:true}).click();
    await dialog(page).getByText('服务返回的媒体地址无效。',{exact:true}).waitFor();
    assert.equal(await dialog(page).locator('video').getAttribute('src'),null);
    await page.keyboard.press('Escape'); await closed(page);
    env.failNext.set('/api/live/workspace',{status:502,type:'text/html',body:'<html>bad gateway</html>'});
    await page.getByRole('button',{name:'刷新状态',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.includes('HTTP 502'));
    assert.ok(await room(page).isVisible());
    env.failNext.set('/api/live/workspace',{status:200,body:{success:true,data:{rooms:[]}}});
    await page.getByRole('button',{name:'刷新状态',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.includes('数据不完整'));
    assert.ok(await room(page).isVisible());
  });
  await withPage(browser,{width:390,empty:true},async(page)=>{
    for (const key of ['rooms','replays','pushes','obs']) { await tab(page,key); await page.locator('#lw-panel-' + key + ' .lw-empty').waitFor(); await layout(page); }
    await page.getByRole('button',{name:'添加 OBS 配置',exact:true}).click();
    await dialog(page).getByLabel('obs-websocket 地址',{exact:true}).fill('https://wrong.example.invalid');
    await submit(page,'保存 OBS 配置'); await dialog(page).getByRole('alert').waitFor();
    assert.match(await dialog(page).getByRole('alert').innerText(),/ws:\/\//);
    await page.keyboard.press('Escape'); await closed(page);
    await tab(page,'rooms');
    await page.getByRole('button',{name:'添加直播间',exact:true}).click();
    await dialog(page).getByLabel('来源类型',{exact:true}).selectOption('obs');
    await dialog(page).getByLabel('直播间名称',{exact:true}).fill('新 OBS 房间');
    await submit(page,'添加直播间'); await closed(page);
    await page.getByRole('heading',{name:'新 OBS 房间',exact:true}).waitFor();
  });
  console.log('MOCKED failure/empty states: invalid media rejected, malformed/unavailable API preserves confirmed data, OBS URL validation and OBS room creation passed');
}
async function entry(browser) {
  await withPage(browser,{width:390,entry:true},async(page)=>{
    await page.locator('#service-status[data-state=online]').waitFor();
    await page.fill('#url','https://live.bilibili.com/123');
    await page.locator('#go').click();
    await page.locator('#live-record-start').waitFor();
    await page.getByRole('button',{name:'添加到直播间',exact:true}).waitFor();
    await page.locator('#live-record-start').click();
    assert.equal(await dialog(page).getByLabel('画质',{exact:true}).inputValue(),'entry-quality');
    assert.ok(await dialog(page).getByLabel(/^开启自动录制/).isChecked());
    assert.ok(await dialog(page).getByLabel(/^开启监控/).isChecked());
    await layout(page);
    await page.keyboard.press('Escape'); await closed(page);
    await page.locator('#mode-video').click();
    assert.equal(await page.locator('#live-workspace').isVisible(),false);
  });
  console.log('MOCKED real index.html integration: registered CSS/JS, parse-result event and existing recording-button prefill passed');
}
async function uploadCases(browser) {
  const chunkSize = 4 * 1024 * 1024;
  await withPage(browser,{width:390,uploadLostAck:true,failCompleteOnce:true},async(page,env)=>{
    await tab(page,'pushes');
    await page.getByRole('button',{name:'上传本机文件',exact:true}).click();
    const file = {name:'电脑上的原始视频.mp4',mimeType:'video/mp4',buffer:Buffer.alloc(chunkSize * 2 + 17,0x71)};
    await dialog(page).getByLabel('选择本机媒体文件',{exact:true}).setInputFiles(file);
    assert.equal(postCalls(env).filter(call=>call.path.startsWith('/api/live/uploads')).length,0,'file selection alone does not upload');
    await submit(page,'开始上传');
    await dialog(page).getByRole('alert').filter({hasText:'模拟分块响应丢失'}).waitFor();
    assert.equal(await dialog(page).getByRole('progressbar').evaluate(el=>el.value),chunkSize,'only acknowledged bytes count as progress');
    await layout(page);
    await dialog(page).getByRole('button',{name:'重试上传',exact:true}).click();
    await dialog(page).getByRole('alert').filter({hasText:'模拟入库中断'}).waitFor();
    assert.equal(await dialog(page).getByRole('progressbar').evaluate(el=>el.value),file.buffer.length);
    assert.equal(env.calls.filter(call=>call.method === 'GET' && /^\/api\/live\/uploads\//.test(call.path)).length,1,'retry reconciles server offset after lost acknowledgement');
    await dialog(page).getByRole('button',{name:'重试上传',exact:true}).click();
    await dialog(page).getByText('上传完成，已加入回放库',{exact:true}).waitFor();
    const transfer = postCalls(env).filter(call=>call.path.endsWith('/chunk'));
    assert.deepEqual(transfer.map(call=>call.payload),[{bytes:chunkSize,offset:0},{bytes:chunkSize,offset:chunkSize},{bytes:17,offset:chunkSize * 2}]);
    assert.equal(postCalls(env).filter(call=>call.path === '/api/live/uploads').length,1,'retry reuses upload session');
    assert.equal(postCalls(env).filter(call=>call.path.endsWith('/complete')).length,2,'completion retry never retransmits file bytes');
    assert.equal(postCalls(env).some(call=>call.path === '/api/live/pushes' || call.path.endsWith('/push')),false,'upload never starts an external push automatically');
    await dialog(page).getByRole('button',{name:'设置推流目标',exact:true}).click();
    await addTarget(page,'上传文件频道'); await submit(page,'开始推流'); await closed(page);
    const uploaded = Array.from(env.uploads.entries())[0][0];
    assert.equal(postCalls(env).at(-1).path,'/api/live/pushes');
    assert.equal(postCalls(env).at(-1).payload.replay_id,uploaded);
    await tab(page,'replays');
    await page.locator('[data-replay-id="' + uploaded + '"]').getByText('本机上传',{exact:true}).waitFor();
    await page.reload(); await page.locator('#mode-live').click();
    await page.waitForFunction(()=>document.querySelector('.lw-sync').textContent.startsWith('最近同步'));
    await tab(page,'replays');
    await page.locator('[data-replay-id="' + uploaded + '"]').getByText('本机上传',{exact:true}).waitFor();
    await layout(page);
  });
  await withPage(browser,{width:768},async(page,env)=>{
    await tab(page,'pushes'); await page.getByRole('button',{name:'上传本机文件',exact:true}).click();
    await submit(page,'开始上传'); await dialog(page).getByRole('alert').filter({hasText:'请先选择'}).waitFor();
    await dialog(page).getByLabel('选择本机媒体文件',{exact:true}).setInputFiles({name:'empty.mp4',mimeType:'video/mp4',buffer:Buffer.alloc(0)});
    await submit(page,'开始上传'); await dialog(page).getByRole('alert').filter({hasText:'文件为空'}).waitFor();
    assert.equal(postCalls(env).some(call=>call.path === '/api/live/uploads'),false);
    await dialog(page).getByLabel('选择本机媒体文件',{exact:true}).setInputFiles({name:'pause.mp4',mimeType:'video/mp4',buffer:Buffer.alloc(chunkSize+5,0x71)});
    const barrier = env.holdChunk();
    try {
      await submit(page,'开始上传'); await barrier.entered;
      await dialog(page).getByRole('button',{name:'暂停上传',exact:true}).click();
      barrier.release();
      await dialog(page).getByText('已暂停',{exact:true}).waitFor();
      assert.equal(await dialog(page).getByRole('progressbar').evaluate(el=>el.value),chunkSize);
      assert.equal(postCalls(env).filter(call=>call.path.endsWith('/chunk')).length,1);
      await page.keyboard.press('Escape'); await closed(page);
      await page.locator('.lw-upload-task').getByRole('button',{name:'继续上传',exact:true}).click();
      await page.locator('.lw-upload-task').getByText('上传完成，已加入回放库',{exact:true}).waitFor();
      assert.deepEqual(postCalls(env).filter(call=>call.path.endsWith('/chunk')).map(call=>call.payload.bytes),[chunkSize,5]);
      assert.equal(postCalls(env).some(call=>call.path === '/api/live/pushes' || call.path.endsWith('/push')),false);
      await layout(page);
    } finally { barrier.release(); }
  });
  console.log('MOCKED uploads: explicit selection/start, exact 4MiB chunks, confirmed-byte progress, lost-ACK offset reconciliation, retry completion without retransmission, pause/resume, durable uploaded source, no automatic relay and empty-file errors passed');
}

(async()=>{
  const installed = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  const executablePath = process.env.XD_CHROME || (fs.existsSync(chromium.executablePath()) ? undefined : fs.existsSync(installed) ? installed : undefined);
  const browser = await chromium.launch({executablePath,headless:true});
  try {
    await playerSelection(browser);
    await desktop(browser);
    await targetChanges(browser);
    await pushRetries(browser);
    await statusClarity(browser);
    await Promise.all([320,390,768].map(width=>mobile(browser,width)));
    await failures(browser);
    await entry(browser);
    await uploadCases(browser);
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
