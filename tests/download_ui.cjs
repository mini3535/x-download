// Optional headless UI test. No platform URLs, cookies or installed app needed.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const web = path.join(__dirname, '../web');
const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8');
const fixture = 'https://example.org/work';
const id = '1'.repeat(32), jobs = '/api/download-jobs', file = jobs + '/' + id + '/file';
const title = '测试作品 🎬';
const filename = title + '.mp4';
const sample = Buffer.from('download test');

async function exerciseWechat(browser, width, origin) {
  const page = await browser.newPage({viewport: {width, height: 820}});
  page.setDefaultTimeout(6500);
  const errors = [], sent = [];
  let mode = 'ask', pending, scenario;
  const first = 'https://weixin.qq.com/sph/Example_123';
  const second = 'https://weixin.qq.com/sph/Other_456';
  const token = url => (url === first ? 'a' : 'b').repeat(32);
  const consent = url => ({url, wechat_mto:true, wechat_offer:token(url)});
  const preview = 'https://channels.weixin.qq.com/finder-preview/pages/sph?id=';
  const variants = ['h264', 'h265'].map(vcodec => ({vcodec, width:576, height:768, duration:15.103,
    format_id:'channels-' + vcodec, url:origin + '/sample-' + vcodec + '.mp4'}));
  await page.addInitScript(() => {
    // Never overwrite the developer's clipboard while checking the selected URL.
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async value=>{
      if (window.denyCopy) throw new Error('denied');
      window.copied = value;
    }}});
  });
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    assert.equal(url.origin, origin);
    if (url.pathname === '/') return route.fulfill({contentType:'text/html; charset=utf-8',
      body:html.replace('<main>', '<main data-member-id="3" data-account="demo">')});
    if (url.pathname.startsWith('/assets/')) return route.fulfill({path:path.join(web, url.pathname)});
    if (url.pathname === '/api/health') return route.fulfill({json:{ok:true, yt_dlp:true, streamlink:true,
      douk_downloader:false, wechat_mode:mode, wechat_provider:mode==='ask' ? 'mto' : null,
      wechat_public:mode==='auto', version:'1.2.3'}});
    if (url.pathname === '/api/parse') {
      const body = req.postDataJSON();
      sent.push(body);
      if (pending) await pending;
      const info = {title:'视频号测试作品', platform:'wechat_channels', uploader:'测试者', digg_count:'120',
        source:scenario==='mismatch' ? second : body.url, wechat_resolver:'official'};
      const preview_url = preview + body.url.split('/').pop();
      if (scenario === 'official') return route.fulfill({json:{success:true, data:{...info, url:variants[0].url, formats:variants}}});
      if (!body.wechat_mto) return route.fulfill({status:422, json:{success:false, data:info,
        error:'微信未提供视频地址。', preview_url, can_retry_mto:mode==='ask',
        wechat_offer:scenario === 'invalid' ? 'bad' : token(body.url),
        error_code:scenario==='restricted' ? 'wechat_restricted' : 'wechat_no_video'}});
      if (scenario === 'empty') return route.fulfill({status:422, json:{success:false, data:info,
        error:'MTO 没有返回可用视频。', preview_url, error_code:'wechat_mto_empty'}});
      return route.fulfill({json:{success:true, data:{...info, wechat_resolver:'mto', url:variants[0].url, formats:variants}}});
    }
    if (url.pathname === '/api/stream') return route.fulfill({status:204});
    errors.push(url.pathname);
    return route.abort();
  });
  await page.goto(origin + '/');
  await page.click('#service-status');
  await page.getByText('通用组件已安装', {exact:true}).waitFor();
  await page.keyboard.press('Escape');
  for (const invalid of [fixture, first + '/other', first.replace('.com/', '.com.example/'), preview+'a&id=b',
                         first.replace('/sph/', '/test/../sph/'), first.replace('.com/', '.com:443/')]) {
    await page.fill('#url', invalid);
    assert.equal(await page.isVisible('#wechat-once'), false);
  }
  await page.fill('#url', first);
  assert.equal(await page.innerText('#go'), '仅用微信');
  assert.equal(await page.isVisible('#wechat-once'), true);
  assert.equal(await page.innerText('#wechat-once'), '同意使用 MTO');
  assert.match(await page.innerText('#parse-hint'), /v\.mtotech\.com.*腾讯元宝.*服务器 IP.*Cookie/);
  assert.doesNotMatch(await page.innerText('#parse-hint'), /ynvan|求原图/);
  await page.press('#url', 'Enter');
  await page.locator('#wechat-retry').waitFor();
  assert.match(await page.innerText('#msg'), /v\.mtotech\.com.*腾讯元宝/);
  assert.ok(!await page.isVisible('#wechat-once'));
  assert.ok(!await page.isVisible('#parse-hint'));
  assert.equal(await page.locator('#download-selected').count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  if (process.env.XD_SCREENSHOTS) await page.screenshot({animations:'disabled', path:path.join(process.env.XD_SCREENSHOTS, 'wechat-ask-' + width + '.png')});
  await page.fill('#url', second);
  assert.equal(await page.locator('#wechat-retry').count(), 0);
  await page.click('#go');
  await page.click('#wechat-retry');
  await page.locator('#download-selected').waitFor();
  assert.match(await page.innerText('.work-meta'), /MTO 解析/);
  assert.match(await page.innerText('#quality-hint'), /2 个版本/);
  assert.match(await page.innerText('#quality-hint'), /分辨率相同/);
  assert.match(await page.innerText('.channels-byline'), /测试者.*120 赞/s);
  assert.equal(await page.innerText('#work-duration'), 'MP4 · 0:15');
  assert.equal(await page.isVisible('#work-play'), true);
  assert.equal(await page.getAttribute('#preview-video','preload'), 'none');
  const box = await page.locator('#preview-video').boundingBox();
  const buttons = await page.locator('.quality-buttons').boundingBox();
  if (width > 800) assert.ok(box.x + box.width <= buttons.x);
  else assert.ok(box.y + box.height <= buttons.y);
  assert.match(await page.innerText('.quality-picker'), /576P · H.264/);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  assert.match(await page.getAttribute('#preview-video', 'src'), /sample-h264/);
  await page.click('#copy-selected');
  assert.equal(await page.evaluate(()=>window.copied), variants[0].url);
  assert.match(await page.innerText('#copy-note'), /已复制/);
  await page.click('[data-quality-index="1"]');
  assert.equal(await page.innerText('#copy-note'), '');
  await page.click('#copy-selected');
  assert.equal(await page.evaluate(()=>window.copied),variants[1].url);
  assert.equal(await page.getAttribute('#raw-selected','href'),variants[1].url);
  assert.match(await page.getAttribute('#preview-video', 'src'), /sample-h265/);
  const selected = new URL(await page.getAttribute('#download-selected', 'href'), origin);
  assert.equal(selected.searchParams.get('url'), variants[1].url);
  assert.equal(selected.searchParams.get('filename'), '视频号测试作品');
  if (process.env.XD_SCREENSHOTS) await page.screenshot({animations:'disabled', path:path.join(process.env.XD_SCREENSHOTS, 'wechat-quality-' + width + '.png')});
  await page.evaluate(()=>{window.denyCopy=true});
  await page.click('#copy-selected');
  assert.match(await page.innerText('#copy-note'), /右键/);
  await page.locator('#preview-video').dispatchEvent('error');
  assert.match(await page.innerText('#quality-hint'), /切换到 H.264/);
  assert.ok(await page.isVisible('#download-selected'));
  await page.click('[data-quality-index="0"]');
  assert.ok(await page.isVisible('#work-play'));
  await page.fill('#url', first);
  assert.equal(await page.isVisible('#result'), false);
  await page.click('#wechat-once');
  await page.locator('#download-selected').waitFor();
  assert.deepEqual(sent,[{url:first,wechat_public:false}, {url:second,wechat_public:false},
    consent(second), {url:first,wechat_public:false}, consent(first)]);
  await page.click('#wechat-once');
  await page.locator('#download-selected').waitFor();
  assert.deepEqual(sent.slice(-2), [{url:first,wechat_public:false,refresh:true}, consent(first)]);
  await page.press('#url', 'Enter');
  await page.locator('#wechat-retry').waitFor();
  assert.deepEqual(sent.at(-1), {url:first,wechat_public:false,refresh:true});
  const long = preview + 'Example_123&from=test';
  await page.fill('#url', long);
  let finish;
  pending = new Promise(resolve=>{finish=resolve});
  const started = page.waitForRequest('**/api/parse');
  await page.click('#wechat-once');
  await started;
  await page.fill('#url', second);
  finish();
  await page.waitForFunction(()=>!document.getElementById('go').disabled);
  assert.deepEqual(sent.at(-1), {url:first,wechat_public:false});
  assert.equal(await page.isVisible('#result'),false);
  await page.click('#go');
  await page.locator('#wechat-retry').waitFor();
  assert.deepEqual(sent.at(-1), {url:second,wechat_public:false});
  await page.fill('#url',first.replace('weixin.', 'mp.weixin.')+'?from=extra#private');
  for (scenario of ['invalid','restricted','mismatch','official']) {
    const before = sent.length;
    await page.click('#wechat-once');
    await page.locator('#pending').waitFor({state:'hidden'});
    assert.deepEqual(sent.slice(before),[{url:first,wechat_public:false}]);
    assert.ok(!await page.isVisible('#wechat-retry'));
  }
  scenario = 'empty';
  await page.click('#wechat-once');
  await page.locator('#wechat-recheck').waitFor();
  assert.equal(await page.isVisible('#download-selected'),false);
  assert.match(await page.innerText('#msg'), /MTO 没有返回/);
  await page.click('#wechat-recheck');
  await page.locator('#wechat-retry').waitFor();
  assert.deepEqual(sent.at(-1),{url:first,wechat_public:false,refresh:true});
  scenario = null;
  await page.fill('#url',first);
  const before = sent.length;
  pending = new Promise(resolve=>{finish=resolve});
  const start = page.waitForRequest('**/api/parse');
  await page.click('#wechat-once');
  await start;
  await page.click('#cancel-parse');
  finish();
  await page.press('#url', 'Enter');
  await page.locator('#wechat-retry').waitFor();
  assert.deepEqual(sent.slice(before),[{url:first,wechat_public:false},{url:first,wechat_public:false}]);
  await page.click('#mode-live');
  assert.equal(await page.locator('#wechat-retry').count(), 0);
  assert.equal(await page.isVisible('#wechat-once'), false);
  for (mode of ['off','auto']) {
    await page.reload();
    await page.click('#service-status');
    await page.getByText('通用组件已安装', {exact:true}).waitFor();
    await page.keyboard.press('Escape');
    await page.fill('#url', first);
    assert.equal(await page.isVisible('#wechat-once'), false);
    assert.match(await page.innerText('#parse-hint'), /x wechat ask/);
    await page.click('#go');
    await page.locator('#wechat-message').waitFor();
    assert.deepEqual(sent.at(-1), {url:first,wechat_public:false});
    assert.equal(await page.isVisible('#wechat-retry'), false);
  }
  assert.deepEqual(errors, []);
  console.log('site', width, 'passed WeChat per-link consent, stale link, quality and download switching');
  await page.close();
}

async function exercise(browser, desktop, width, origin) {
  const page = await browser.newPage({viewport: {width, height: 820}, acceptDownloads: true});
  page.setDefaultTimeout(6500);
  const errors = [], parses = [], starts = [];
  let step = 'denied', polls = 0;
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    const json = (data, status = 200) => route.fulfill({status, json: data});
    assert.equal(url.origin, origin);
    if (p === '/') return route.fulfill({contentType: 'text/html; charset=utf-8', body: desktop ? html :
      html.replace('<main>', '<main data-member-id="3" data-account="demo">')});
    if (p.startsWith('/assets/')) {
      return route.fulfill({path: path.join(web, p)});
    }
    if (p === '/api/health') return json({ok:true, desktop, ffmpeg:true, yt_dlp:true, streamlink:true, douk_downloader:true, version:'1.2.3'});
    if (p === '/api/parse') {
      parses.push(req.postDataJSON());
      const url = 'https://example.org/sample-' + parses.length + '.mp4';
      return json({success:true, data:{title, source:fixture, url:url.replace('sample-', 'sample-low-'),
      formats:[
        {url, format_id:'hd', height:1080, width:1920, acodec:'none', vcodec:'avc1'},
        {url:url.replace('sample-', 'sample-low-'), format_id:'sd', height:720, width:1280, acodec:'none', vcodec:'avc1'},
      ]}});
    }
    if (p === '/api/stream') return route.fulfill({status:204});
    if (p === jobs) {
      starts.push(req.postDataJSON());
      if (step === 'expired') return json({error_code:'grant_expired'}, 403);
      if (step === 'site') return json({error:'Forbidden'}, 403);
      if (step === 'busy') return json({error:'正在排队，请稍后重试。'}, 429);
      return json({status:'queued', job_id:id}, 202);
    }
    if (p === jobs + '/' + id) {
      polls++;
      if (step === 'denied') return json({status:'error', job_id:id, refreshed:true, error_code:'media_forbidden',
        phase:'来源平台拒绝下载（HTTP 403）', error:'下载地址可能已失效，或平台限制了下载。请确认作品允许保存，再重新解析或选择其他清晰度。',
        percent:13, downloaded_bytes:51170508, total_bytes:281332940, track:'视频轨'});
      if (step === 'offline') return route.abort('failed');
      if (step === 'downloading') return json({status:'downloading',job_id:id,refreshed:true,percent:28,track:'音频轨',downloaded_bytes:100,total_bytes:250});
      if (step === 'done') return json({status:'ready', job_id:id, percent:100, filename,download_url:file});
    }
    if (p === file) return route.continue();
    errors.push('unexpected ' + p);
    return route.abort();
  });
  const visible = selector => page.locator(selector).waitFor({state:'visible'});
  const expectText = (selector, text) => page.locator(selector).filter({hasText:text}).waitFor();
  const click = selector => page.locator(selector).click();
  const capture = async label => {
    if (process.env.XD_SCREENSHOTS) await page.screenshot({path:path.join(process.env.XD_SCREENSHOTS, (desktop?'app':'site')+'-'+label+'-'+width+'.png')});
  };
  await page.goto(origin + '/');
  await expectText('#app-version','v1.2.3');
  assert.equal(await page.locator('body.desktop').count(), Number(desktop));
  await capture('home');
  await page.fill('#url', fixture);
  await click('#go');
  await page.waitForFunction(() => document.querySelectorAll('[data-quality-index]').length === 2);
  assert.equal(await page.locator('[data-quality-index="0"]').getAttribute('aria-pressed'), 'true');
  assert.match(await page.locator('#preview-video').getAttribute('src'), /sample-1\.mp4/);
  assert.match(await page.innerText('.quality-picker'), /1080P/);
  assert.match(await page.innerText('.quality-picker'), /720P/);
  await click('[data-quality-index="1"]');
  assert.match(await page.locator('#preview-video').getAttribute('src'), /sample-low-1\.mp4/);
  await click('#download-selected');
  await expectText('#progress-phase','来源平台拒绝下载');
  await expectText('#progress-error','已自动重新解析一次');
  await expectText('#progress-size','视频轨');
  assert.equal(await page.innerText('#progress-percent'),'13%');
  assert.ok((await page.locator('#download-progress').boundingBox()).height < 400);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await capture('denied');
  await page.fill('#url','https://example.org/changed');
  await click('#progress-action');
  await visible('#download-selected');
  assert.deepEqual(parses,[{url:fixture},{url:fixture,refresh:true}]);
  assert.equal(starts.length,1);
  assert.deepEqual(starts[0],{url:fixture,format_id:'sd',merge_audio:true,title});
  for (const [scenario, title] of [['expired','作品授权已失效'],['site','站点拒绝'],['busy','暂时无法创建任务']]) {
    step = scenario;
    await click('#download-selected');
    await expectText('#progress-phase', title);
    assert.equal(await page.isVisible('#progress-action'), scenario === 'expired');
    await click('#progress-close');
  }
  step = 'offline';
  await click('#download-selected');
  await expectText('#progress-action','重新连接');
  step = 'downloading';
  await click('#progress-action');
  await expectText('#progress-size','音频轨');
  await click('#progress-close');
  const before = polls;
  await page.waitForFunction(() => activeDownloadState === 'downloading');
  await click('#download-selected');
  await visible('#download-progress');
  assert.equal(starts.length,5);
  const ready = page.waitForEvent('download');
  step = 'done';
  const download = await ready;
  assert.ok(polls > before);
  assert.equal(download.suggestedFilename(),filename);
  assert.deepEqual(fs.readFileSync(await download.path()),sample);
  await expectText('#progress-title','文件已准备好');
  assert.equal(starts.length,5);
  assert.deepEqual(errors,[]);
  console.log(desktop?'desktop':'site',width,'passed 403, original reparse, expired grant, rate limit, reconnect and byte-for-byte save');
  await page.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.XD_CHROME || undefined,headless:true});
  // Chromium handles attachment downloads outside page.route in some versions.
  const server = http.createServer((req, res) => {
    if (req.url !== file) return res.writeHead(404).end();
    res.writeHead(200, {'Content-Disposition':`attachment; filename="download.mp4"; filename*=UTF-8''${encodeURIComponent(filename)}`, 'Content-Type':'video/mp4'}).end(sample);
  });
  try {
    await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
    const origin = 'http://127.0.0.1:' + server.address().port;
    await Promise.all([1320,810,540,390,320].map(width => exerciseWechat(browser, width, origin)));
    await Promise.all([true,false].flatMap(app => [1320,390].map(width => exercise(browser,app,width,origin))));
  } finally {
    server.close();
    await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode = 1;});
