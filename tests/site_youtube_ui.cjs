// Offline browser regression. Only synthetic links and in-memory downloads.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const root = path.resolve(__dirname, '../web');
const template = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const workTitle = '一起看海 🎬';
const savedName = workTitle + '.mp4';
const file = '/api/download-jobs/test/file';
const sampleLow = Buffer.from('360P fixture');
const sampleHigh = Buffer.from('1080P fixture');
const first = 'https://youtu.be/TestClip_01';
const second = 'https://youtu.be/TestClip_02';
const share = 'https://weixin.qq.com/sph/Example_123';
const preview = '/api/youtube/preview/' + 'c'.repeat(32);
const formats = [1080, 720, 480, 360].map((height, i) => ({
  width: Math.round(height * 16 / 9), height, url:preview, ext:'mp4', vcodec:'avc1',
  delivery:i === 3 ? 'site_preview' : 'site_job',
  format_id:i === 3 ? 'yt-preview' : 'ytweb-' + 'c'.repeat(32) + '-' + i,
}));
async function run(browser, width, origin) {
  const page = await browser.newPage({viewport:{width,height:812}, reducedMotion:'reduce',acceptDownloads:true});
  const sent = [], errors = [], jobs = [];
  let remaining = 1, restricted = false, mode = 'offer', releaseFirst;
  page.setDefaultTimeout(4500);
  page.on('pageerror', e => errors.push(e.message));
  const click = s => page.locator(s).click();
  const wait = s => page.locator(s).waitFor();
  const offer = source => (source === first ? 'a' : 'b').repeat(32);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async s => {window.copied = s;}}});
  });
  await page.route('**/*', async route => {
    const request = route.request(), u = new URL(request.url()), p = u.pathname;
    const json = (json,status=200) => route.fulfill({json,status});
    if (u.origin !== origin) {errors.push(u.origin); return route.abort();}
    if (p === '/') return route.fulfill({contentType:'text/html; charset=utf-8',
      body:template.replace('<main>', '<main data-member-id="1" data-account="tester">')});
    if (p.startsWith('/assets/')) return route.fulfill({path:path.join(root,p)});
    if (p === '/api/health') return json({ok:true,douk_downloader:false,yt_dlp:true,streamlink:true,ffmpeg:true,wechat_mode:'ask',version:'0.8.2'});
    if (p === '/api/me/download-quota') return json({daily_limit:1,used_today:1-remaining,quota_resets_at:1800000000});
    if (p === '/api/parse') {
      const payload = request.postDataJSON();
      sent.push(payload);
      const source = payload.url.split('?')[0];
      if (source === share) return json({success:false, error_code:'wechat_provider_cover_only',
        preview_url:'https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123',
        error:'只有封面和文字', data:{title:'示例', thumbnail:origin+'/missing.jpg'}},422);
      const data = {source,title:source === first ? workTitle : '作品标题'.repeat(18),uploader:'测试作者',platform:'youtube',
        thumbnail:origin+'/assets/coast.svg',duration:588};
      if (mode === 'pending') await new Promise(resolve => {releaseFirst = resolve;});
      if (mode === 'mismatch') data.source = second;
      if (mode === 'private') return json({success:false,error:'访问受限'},422);
      if (mode === 'primary') return json({success:true,data:{...data,formats,url:preview}});
      if (!payload.youtube_public) return json({success:false,error_code:'youtube_verification',data,
        error:'需要验证',can_retry_youtube:true,youtube_offer:offer(source),preview_url:source},422);
      if (restricted) return json({success:false,error_code:'youtube_provider_restricted',data,
        primary_error_code:'youtube_verification',error:'秋源图也受到平台访问限制',preview_url:source},422);
      return json({success:true,data:{...data,formats,url:preview,youtube_resolver:'public',preview_resolution:360}});
    }
    if (p === '/missing.jpg') return route.fulfill({status:404});
    if (p === '/api/download-jobs') {
      jobs.push(request.postDataJSON());
      return json({status:'ready',job_id:'test',filename:savedName,download_url:file,
        phase:'处理完成，请确认保存位置',percent:100,total_bytes:100,downloaded_bytes:100},202);
    }
    if (p === file || (p === preview && u.searchParams.has('download'))) return route.continue();
    if (p === preview) return route.fulfill({status:204});
    errors.push(p);
    return route.abort();
  });
  await page.goto(origin);
  await wait('#service-status[data-state=online]');
  await page.fill('#url',first+'?si=extra');
  await wait('#youtube-once');
  assert.match(await page.innerText('#parse-hint'),/ynvan.com/);
  assert.equal(await page.innerText('#go'),'仅用本站');
  assert.ok(!await page.isVisible('#wechat-once'));
  await page.press('#url','Enter');
  await wait('#youtube-retry');
  assert.match(await page.innerText('#consent-note'),/秋源图/);
  assert.equal(await page.locator('#youtube-message a').getAttribute('href'),first);
  assert.ok(!await page.isVisible('#download-selected'));
  await click('#youtube-retry');
  await wait('#download-selected');
  assert.deepEqual(sent,[{url:first+'?si=extra'},{url:first+'?si=extra',youtube_public:true,youtube_offer:offer(first)}]);
  assert.equal(await page.locator('.quality-option').count(),4);
  assert.ok(!await page.isVisible('#copy-selected'));
  assert.match(await page.innerText('#quality-hint'),/360P.+1080P/);
  assert.equal(await page.textContent('.work-title'), workTitle);
  const savedHigh = page.waitForEvent('download');
  await click('#download-selected');
  await wait('#download-progress.complete');
  await checkSaved(await savedHigh, origin + file, sampleHigh);
  await click('.quality-option:last-child');
  assert.equal(await page.getAttribute('#preview-video','src'),preview);
  const savedLow = page.waitForEvent('download');
  await click('#download-selected');
  await checkSaved(await savedLow, origin + preview + '?download=1', sampleLow);
  remaining = 0;
  await click('#download-selected');
  await page.waitForFunction(() => document.querySelector('#copy-note').textContent.includes('今日下载次数已用完'));
  assert.deepEqual(jobs,[{url:first,format_id:formats[0].format_id,merge_audio:false}]);
  await click('#batch-mode');
  assert.ok(!await page.isVisible('#youtube-once'));
  await page.fill('#batch-urls',[first,second,share+'?tracking=abc','https://www.youtube.com/watch?v=TestClip_01&t=20',second+'?si=other'].join('\n'));
  await click('#go');
  await wait('#batch-list .batch-item:first-child');
  assert.deepEqual(sent.slice(2),[{url:first},{url:second},{url:share+'?tracking=abc',wechat_public:false}]);
  await click('.batch-item:nth-child(2)');
  await click('#youtube-retry');
  await wait('#result.site-video');
  assert.deepEqual(sent[5],{url:second,youtube_public:true,youtube_offer:offer(second)});
  assert.match(await page.innerText('#batch-summary'),/1 \/ 3/);
  await click('.batch-item:first-child');
  await wait('#youtube-retry');
  await click('.batch-item:last-child');
  await click('#copy-share');
  assert.equal(await page.evaluate(()=>window.copied),share);
  assert.ok(!await page.isVisible('#download-selected'));
  await page.waitForFunction(()=>!document.querySelector('.share-cover')?.offsetWidth);
  assert.equal(sent.length,6);
  restricted = true;
  await click('.batch-item:first-child');
  await click('#youtube-retry');
  await wait('#youtube-recheck');
  assert.match(await page.innerText('#youtube-primary'), /YouTube 要求验证/);
  assert.match(await page.innerText('#youtube-message'), /秋源图也受到平台访问限制/);
  assert.match(await page.innerText('.batch-item:first-child'), /访问受限/);
  assert.ok(!await page.isVisible('#download-selected'));
  assert.ok(!await page.isVisible('#youtube-retry'));
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
  await click('#youtube-recheck');
  await wait('#youtube-retry');
  assert.deepEqual(sent.slice(6),[{url:first,youtube_public:true,youtube_offer:offer(first)},{url:first,refresh:true}]);
  assert.ok((await page.innerText('#batch-summary')).includes('1 / 3'));
  await click('.batch-item:nth-child(2)');
  await wait('#result.site-video');
  assert.equal(sent.length,8);
  restricted = false;
  await click('#single-mode');
  await page.fill('#url',first+'?si=another');
  await click('#youtube-once');
  await wait('#result.site-video');
  assert.deepEqual(sent.slice(8),[{url:first+'?si=another'},
    {url:first+'?si=another',youtube_public:true,youtube_offer:offer(first)}]);
  await page.fill('#url',first);
  for (mode of ['primary','private','mismatch']) {
    const start = sent.length;
    await click('#youtube-once');
    await page.locator('#pending').waitFor({state:'hidden'});
    assert.deepEqual(sent.slice(start),[{url:first}]);
    assert.ok(!await page.isVisible('#youtube-retry'));
  }
  mode = 'pending';
  const start = sent.length;
  await click('#youtube-once');
  await wait('#cancel-parse');
  await assertEventually(() => releaseFirst);
  await click('#cancel-parse');
  releaseFirst();
  mode = 'offer';
  await page.fill('#url',second);
  await click('#go');
  await wait('#youtube-retry');
  assert.deepEqual(sent.slice(start),[{url:first},{url:second}]);
  for (const url of [first+'?v=ambiguous',first+'extra','https://www.youtube.com/playlist?list=test',first+' '+second]) {
    await page.fill('#url',url);
    assert.ok(!await page.isVisible('#youtube-once'));
  }
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('Passed',width,'px, one-click, cancel, identity check, batch retry, two downloads, cover only');
}
async function assertEventually(test) {
  for (let n=0;n<100 && !test();n++) await new Promise(resolve=>setTimeout(resolve,10));
  assert.ok(test());
}
async function checkSaved(download, url, bytes) {
  assert.equal(download.url(), url);
  assert.equal(download.suggestedFilename(), savedName);
  assert.deepEqual(fs.readFileSync(await download.path()), bytes);
}
(async ()=>{
  const server = http.createServer((request, response) => {
    const bytes = request.url === file ? sampleHigh : request.url === preview + '?download=1' ? sampleLow : null;
    if (!bytes) return response.writeHead(404).end();
    response.writeHead(200, {'Content-Type':'video/mp4',
      'Content-Disposition': `attachment; filename="download.mp4"; filename*=UTF-8''${encodeURIComponent(savedName)}`}).end(bytes);
  });
  const browser = await chromium.launch({executablePath:process.env.XD_CHROME});
  try {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const origin = 'http://127.0.0.1:' + server.address().port;
    for (const width of [375,320,768,1366]) await run(browser,width,origin);
  } finally {
    server.close();
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
