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
const sample = Buffer.from('download test');

async function exerciseWechat(browser, width, origin) {
  const page = await browser.newPage({viewport: {width, height: 820}});
  page.setDefaultTimeout(6500);
  const errors = [], sent = [];
  const first = 'https://weixin.qq.com/sph/Example_123';
  const second = 'https://weixin.qq.com/sph/Other_456';
  const preview = 'https://channels.weixin.qq.com/finder-preview/pages/sph?id=';
  const variants = ['h264', 'h265'].map(vcodec => ({vcodec, width:576, height:768,
    format_id:'channels-' + vcodec, url:origin + '/sample-' + vcodec + '.mp4'}));
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url());
    assert.equal(url.origin, origin);
    if (url.pathname === '/') return route.fulfill({contentType:'text/html; charset=utf-8',
      body:html.replace('<main>', '<main data-member-id="3" data-account="demo">')});
    if (url.pathname.startsWith('/assets/')) return route.fulfill({path:path.join(web, url.pathname)});
    if (url.pathname === '/api/health') return route.fulfill({json:{ok:true, yt_dlp:true, streamlink:true,
      douk_downloader:false, wechat_mode:'ask', wechat_public:false, version:'1.2.3'}});
    if (url.pathname === '/api/parse') {
      const body = req.postDataJSON();
      sent.push(body);
      const info = {title:'视频号测试作品', platform:'wechat_channels', uploader:'测试者', source:body.url};
      if (!body.wechat_public) return route.fulfill({status:422, json:{success:false, data:info,
        error:'未提供视频地址。', preview_url:preview + body.url.split('/').pop(), can_retry_public:true}});
      return route.fulfill({json:{success:true, data:{...info, url:variants[0].url, formats:variants}}});
    }
    if (url.pathname === '/api/stream') return route.fulfill({status:204});
    errors.push(url.pathname);
    return route.abort();
  });
  await page.goto(origin + '/');
  await page.getByText('通用组件已安装', {exact:true}).waitFor();
  await page.fill('#url', first);
  await page.click('#go');
  await page.locator('#wechat-retry').waitFor();
  assert.match(await page.innerText('#msg'), /ynvan.com/);
  assert.equal(await page.locator('#download-selected').count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  if (process.env.XD_SCREENSHOTS) await page.screenshot({animations:'disabled', path:path.join(process.env.XD_SCREENSHOTS, 'wechat-ask-' + width + '.png')});
  await page.fill('#url', second);
  assert.equal(await page.locator('#wechat-retry').count(), 0);
  await page.click('#go');
  await page.click('#wechat-retry');
  await page.locator('#download-selected').waitFor();
  assert.match(await page.innerText('#quality-hint'), /2 个版本/);
  assert.match(await page.innerText('.quality-picker'), /576P · H.264/);
  assert.match(await page.getAttribute('#preview-video', 'src'), /sample-h264/);
  await page.click('[data-quality-index="1"]');
  assert.match(await page.getAttribute('#preview-video', 'src'), /sample-h265/);
  assert.match(await page.getAttribute('#download-selected', 'href'), /wechat-Other_456-h265.mp4/);
  if (process.env.XD_SCREENSHOTS) await page.screenshot({animations:'disabled', path:path.join(process.env.XD_SCREENSHOTS, 'wechat-quality-' + width + '.png')});
  await page.fill('#url', first);
  await page.click('#go');
  await page.locator('#wechat-retry').waitFor();
  assert.deepEqual(sent, [{url:first}, {url:second}, {url:second, wechat_public:true}, {url:first}]);
  await page.click('#mode-live');
  assert.equal(await page.locator('#wechat-retry').count(), 0);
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
    if (['/assets/x-download-logo.svg', '/assets/x-download-mark.svg'].includes(p)) {
      return route.fulfill({path: path.join(web, p)});
    }
    if (p === '/api/health') return json({ok:true, desktop, ffmpeg:true, yt_dlp:true, streamlink:true, douk_downloader:true, version:'1.2.3'});
    if (p === '/api/parse') {
      parses.push(req.postDataJSON());
      const url = 'https://example.org/sample-' + parses.length + '.mp4';
      return json({success:true, data:{title:'测试作品', source:fixture, url:url.replace('sample-', 'sample-low-'),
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
      if (step === 'done') return json({status:'ready', job_id:id, percent:100, filename:'sample.mp4',download_url:file});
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
  assert.deepEqual(starts[0],{url:fixture,format_id:'sd',merge_audio:true});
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
  assert.equal(download.suggestedFilename(),'sample.mp4');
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
    res.writeHead(200, {'Content-Disposition':'attachment; filename="sample.mp4"', 'Content-Type':'video/mp4'}).end(sample);
  });
  try {
    await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
    const origin = 'http://127.0.0.1:' + server.address().port;
    await Promise.all([1320,390].map(width => exerciseWechat(browser, width, origin)));
    await Promise.all([true,false].flatMap(app => [1320,390].map(width => exercise(browser,app,width,origin))));
  } finally {
    server.close();
    await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode = 1;});
