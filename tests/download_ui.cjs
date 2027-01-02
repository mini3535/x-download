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
  let pending, scenario;
  const first = 'https://weixin.qq.com/sph/Example_123';
  const second = 'https://weixin.qq.com/sph/Other_456';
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
      douk_downloader:false, resolver_mode:'local', wechat_mode:'official', wechat_public:false, version:'1.2.3'}});
    if (url.pathname === '/api/parse') {
      const body = req.postDataJSON();
      sent.push(body);
      if (pending) await pending;
      const info = {title:'视频号测试作品', platform:'wechat_channels', uploader:'测试者', digg_count:'120',
        source:body.url, wechat_resolver:'official', thumbnail:origin+'/assets/coast.svg'};
      const preview_url = preview + body.url.split('/').pop();
      if (scenario === 'official') return route.fulfill({json:{success:true, data:{...info, url:variants[0].url, formats:variants}}});
      return route.fulfill({status:422, json:{success:false, data:info,
        error:scenario==='restricted' ? '微信限制访问。' : '微信只返回了封面和作品信息，没有提供视频地址。',
        preview_url:scenario==='mismatch' ? preview + 'Other_456' : preview_url,
        error_code:scenario==='restricted' ? 'wechat_restricted' : 'wechat_no_video'}});
    }
    if (url.pathname === '/api/stream') return route.fulfill({status:204});
    errors.push(url.pathname);
    return route.abort();
  });
  await page.goto(origin + '/');
  await page.click('#service-status');
  await page.getByText('通用组件已安装', {exact:true}).waitFor();
  await page.keyboard.press('Escape');
  const paste = value => page.locator('#url').evaluate((el, text) => {
    const data = new DataTransfer();
    data.setData('text/plain', text);
    el.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true}));
  }, value);
  for (const invalid of [fixture, first + '/other', first.replace('.com/', '.com.example/'), preview+'a&id=b',
                         first.replace('/sph/', '/test/../sph/'), first.replace('.com/', '.com:443/')]) {
    await page.fill('#url', '');
    await paste(invalid);
    assert.match(await page.innerText('#identified'), /暂不支持|未识别到视频号作品/);
    assert.match(await page.innerText('#parse-hint'), /支持平台|完整分享链接/);
    assert.equal(await page.getAttribute('#link-status', 'data-state'), 'warn');
  }
  await page.fill('#url', '文字');
  await paste('\n' + first);
  assert.equal(await page.inputValue('#url'), '文字 ' + first);
  assert.deepEqual(sent, []);
  await page.fill('#url', first);
  assert.equal(await page.innerText('#go'), '开始解析');
  assert.equal(await page.locator('#wechat-once, #youtube-once').count(), 0);
  assert.match(await page.innerText('#parse-hint'), /仅直连微信/);
  await page.press('#url', 'Enter');
  await page.locator('#wechat-recheck').waitFor();
  assert.match(await page.innerText('#msg'), /只返回了封面/);
  assert.equal(await page.locator('#download-selected, #wechat-retry').count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  if (process.env.XD_SCREENSHOTS) await page.screenshot({animations:'disabled', path:path.join(process.env.XD_SCREENSHOTS, 'wechat-cover-' + width + '.png')});
  await page.fill('#url', second);
  assert.equal(await page.locator('#wechat-recheck').count(), 0);
  scenario = 'official';
  await page.click('#go');
  await page.locator('#download-selected').waitFor();
  assert.match(await page.innerText('.work-meta'), /微信直连/);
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
  await page.click('#go');
  await page.locator('#download-selected').waitFor();
  assert.deepEqual(sent,[{url:first}, {url:second}, {url:first}]);
  scenario = 'restricted';
  await page.press('#url', 'Enter');
  await page.locator('#wechat-recheck').waitFor();
  assert.deepEqual(sent.at(-1), {url:first,refresh:true});
  assert.match(await page.innerText('#msg'), /微信限制访问/);
  assert.equal(await page.locator('#download-selected, #raw-selected, #copy-selected, #preview-video').count(), 0);
  scenario = 'official';
  await page.click('#wechat-recheck');
  await page.locator('#download-selected').waitFor();
  assert.deepEqual(sent.at(-1), {url:first,refresh:true});
  scenario = 'mismatch';
  await page.press('#url', 'Enter');
  await page.locator('#msg .error').waitFor();
  assert.equal(await page.locator('#wechat-message a').count(), 0);
  // An intentional whole-field paste auto-parses once and strips share parameters.
  await page.fill('#url','');
  scenario = 'official';
  const before = sent.length;
  await paste('一段分享文案\n' + second + '?tracking=private');
  await page.locator('#download-selected').waitFor();
  assert.deepEqual(sent.slice(before),[{url:second}]);
  // Editing a pending source prevents its eventual response replacing the new one.
  let release;
  pending = new Promise(resolve => {release = resolve;});
  await page.fill('#url',first);
  const start = page.waitForRequest(r => r.url().endsWith('/api/parse'));
  await page.click('#go');
  await start;
  await page.fill('#url',second);
  release();
  pending = null;
  assert.equal(await page.isVisible('#result'), false);
  assert.deepEqual(errors, []);
  console.log('site', width, 'passed WeChat direct parse, paste, cover only, stale link, quality and download switching');
  await page.close();
}

async function exercise(browser, desktop, width, origin, direct = false) {
  const page = await browser.newPage({viewport: {width, height: 820}, acceptDownloads: true});
  page.setDefaultTimeout(6500);
  const errors = [], parses = [], starts = [];
  let step = 'denied', polls = 0, hls = false;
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
      if (hls) return json({success:true, data:{title, source:fixture, url:'https://example.org/index.m3u8',
        formats:[1080,720].map(height => ({url:'https://example.org/index.m3u8', format_id:'hls-' + height,
          height, width:height * 16 / 9, acodec:'aac', vcodec:'avc1', delivery:'hls'}))}});
      return json({success:true, data:{title, source:fixture, url:url.replace('sample-', 'sample-low-'),
      formats:[
        {url, format_id:direct ? undefined : 'hd', height:1080, width:1920, acodec:direct ? 'aac' : 'none', vcodec:'avc1'},
        {url:url.replace('sample-', 'sample-low-'), format_id:direct ? undefined : 'sd', height:720, width:1280, acodec:direct ? 'aac' : 'none', vcodec:'avc1'},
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
  assert.deepEqual(starts[0],{url:fixture,format_id:direct ? '' : 'sd',merge_audio:!direct,title,
    ...(direct ? {media_url:'https://example.org/sample-low-1.mp4'} : {})});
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
  hls = true;
  await page.fill('#url', fixture);
  await click('#go');
  await page.waitForFunction(() => document.querySelectorAll('[data-quality-index]').length === 2);
  await click('[data-quality-index="1"]');
  const secondDownload = page.waitForEvent('download');
  await click('#download-selected');
  await secondDownload;
  assert.deepEqual(starts[5],{url:fixture,format_id:'hls-720',merge_audio:false,title});
  assert.deepEqual(errors,[]);
  console.log(desktop?'desktop':'site',width,direct?'direct (no format ID)':'split',
    'passed 403, original reparse, expired grant, rate limit, reconnect, exact save and shared-manifest HLS choices');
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
    await Promise.all([true,false].flatMap(app => [1320,390].map(width => exercise(browser,app,width,origin,true))));
  } finally {
    server.close();
    await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode = 1;});
