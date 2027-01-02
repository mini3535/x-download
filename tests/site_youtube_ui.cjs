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
const lowFile = '/api/download-jobs/test-low/file';
const sampleLow = Buffer.from('360P fixture');
const sampleHigh = Buffer.from('1080P fixture');
const first = 'https://youtu.be/TestClip_01';
const second = 'https://youtu.be/TestClip_02';
const share = 'https://weixin.qq.com/sph/Example_123';
const formats = [1080, 720, 480, 360].map((height, i) => ({
  width: Math.round(height * 16 / 9), height, url:'https://example.googlevideo.com/media-' + height, ext:'mp4', vcodec:'avc1',
  delivery:'direct', acodec:i === 3 ? 'aac' : 'none', merge_audio: i !== 3, format_id:String(101 + i),
}));
async function run(browser, width, origin) {
  const page = await browser.newPage({viewport:{width,height:812}, reducedMotion:'reduce',acceptDownloads:true});
  const sent = [], errors = [], jobs = [];
  let remaining = 1, mode = 'unavailable', releaseFirst;
  page.setDefaultTimeout(4500);
  page.on('pageerror', e => errors.push(e.message));
  const click = s => page.locator(s).click();
  const wait = s => page.locator(s).waitFor();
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
    if (p === '/api/health') return json({ok:true,douk_downloader:false,yt_dlp:true,streamlink:true,ffmpeg:true,wechat_mode:'official',resolver_mode:'local',version:'0.8.7'});
    if (p === '/api/me/download-quota') return json({daily_limit:1,used_today:1-remaining,quota_resets_at:1800000000});
    if (p === '/api/parse') {
      const payload = request.postDataJSON();
      sent.push(payload);
      const source = payload.url.split('?')[0];
      if (source === share) return json({success:false, error_code:'wechat_no_video',
        preview_url:'https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123',
        error:'只有封面和文字', data:{title:'示例', thumbnail:origin+'/missing.jpg'}},422);
      const data = {source,title:source === first ? workTitle : '作品标题'.repeat(18),uploader:'测试作者',platform:'youtube',
        thumbnail:origin+'/assets/coast.svg',duration:588};
      if (mode === 'pending') await new Promise(resolve => {releaseFirst = resolve;});
      if (mode === 'private') return json({success:false,error:'访问受限'},422);
      if (mode === 'primary') return json({success:true,data:{...data,formats,url:formats[0].url}});
      if (mode === 'empty') return json({success:false,error_code:'youtube_no_formats',data,
        error:'YouTube 没有可用画质',preview_url:source},422);
      return json({success:false,error_code:'youtube_verification',error:'YouTube 要求验证本站服务器。',
        preview_url:mode === 'mismatch' ? second : source},422);
    }
    if (p === '/missing.jpg') return route.fulfill({status:404});
    if (p === '/api/download-jobs') {
      const payload = request.postDataJSON();
      jobs.push(payload);
      if (!remaining) return json({error_code:'daily_download_limit', error:'今日下载次数已用完'},429);
      const low = payload.format_id === formats[3].format_id;
      return json({status:'ready',job_id:low ? 'test-low' : 'test',filename:savedName,download_url:low ? lowFile : file,
        phase:'处理完成，请确认保存位置',percent:100,total_bytes:100,downloaded_bytes:100},202);
    }
    if (p === file || p === lowFile || (p === '/api/stream' && u.searchParams.has('download'))) return route.continue();
    if (p === '/api/stream') return route.fulfill({status:204});
    errors.push(p);
    return route.abort();
  });
  await page.goto(origin);
  await wait('#service-status[data-state=online]');
  await page.fill('#url',first+'?si=extra');
  assert.equal(await page.locator('#youtube-once, #wechat-once').count(), 0);
  assert.match(await page.innerText('#parse-hint'),/本站直接访问/);
  assert.equal(await page.innerText('#go'),'开始解析');
  await page.press('#url','Enter');
  await wait('#youtube-recheck');
  assert.match(await page.innerText('#youtube-message'), /要求验证/);
  assert.equal(await page.locator('#youtube-message a').getAttribute('href'),first);
  assert.ok(!await page.isVisible('#download-selected'));
  assert.deepEqual(sent,[{url:first}]);
  mode = 'primary';
  await click('#youtube-recheck');
  await wait('#download-selected');
  assert.deepEqual(sent,[{url:first},{url:first,refresh:true}]);
  assert.equal(await page.locator('.quality-option').count(),4);
  assert.ok(await page.isVisible('#copy-selected'));
  assert.match(await page.innerText('#quality-hint'),/合并音频/);
  assert.match(await page.innerText('.work-meta'), /本站解析/);
  assert.equal(await page.textContent('.work-title'), workTitle);
  const savedHigh = page.waitForEvent('download');
  await click('#download-selected');
  await wait('#download-progress.complete');
  await checkSaved(await savedHigh, origin + file, sampleHigh);
  await click('.quality-option:last-child');
  const lowUrl = new URL(await page.getAttribute('#download-selected','href'), origin);
  assert.equal(lowUrl.searchParams.get('url'),formats[3].url);
  assert.equal(lowUrl.searchParams.get('filename'),workTitle);
  assert.equal(new URL(await page.getAttribute('#preview-video','src'),origin).searchParams.get('url'),formats[3].url);
  const savedLow = page.waitForEvent('download');
  await click('#download-selected');
  await checkSaved(await savedLow, origin + lowFile, sampleLow);
  remaining = 0;
  await click('#download-selected');
  await page.waitForFunction(() => document.querySelector('#progress-phase').textContent.includes('今日下载次数已用完'));
  const directJob = {url:first,format_id:formats[3].format_id,merge_audio:false,title:workTitle,media_url:formats[3].url};
  assert.deepEqual(jobs,[{url:first,format_id:formats[0].format_id,merge_audio:true,title:workTitle},directJob,directJob]);
  mode = 'unavailable';
  await click('#batch-mode');
  assert.ok(!await page.isVisible('#youtube-once'));
  await page.fill('#batch-urls',[first,second,share+'?tracking=abc','https://www.youtube.com/watch?v=TestClip_01&t=20',second+'?si=other'].join('\n'));
  await click('#go');
  await wait('#batch-list .batch-item:first-child');
  assert.equal(await page.isVisible('#download-progress'), false);
  assert.deepEqual(sent.slice(2),[{url:first},{url:second},{url:share}]);
  assert.match(await page.innerText('.batch-item:first-child'), /访问受限/);
  assert.match(await page.innerText('.batch-item:last-child'), /仅封面/);
  await click('.batch-item:nth-child(2)');
  mode = 'primary';
  await click('#youtube-recheck');
  await wait('#download-selected');
  assert.deepEqual(sent[5],{url:second,refresh:true});
  assert.match(await page.innerText('#batch-summary'),/1 \/ 3/);
  await click('.batch-item:first-child');
  await wait('#youtube-recheck');
  await click('.batch-item:last-child');
  await click('#copy-share');
  assert.equal(await page.evaluate(()=>window.copied),share);
  assert.ok(!await page.isVisible('#download-selected'));
  await page.waitForFunction(()=>!document.querySelector('.share-cover')?.offsetWidth);
  assert.equal(sent.length,6);
  await click('.batch-item:first-child');
  mode = 'empty';
  await click('#youtube-recheck');
  await wait('#youtube-recheck');
  assert.match(await page.innerText('#youtube-message'), /没有可用画质/);
  assert.match(await page.innerText('.batch-item:first-child'), /无视频/);
  assert.equal(await page.locator('#youtube-retry, #download-selected').count(),0);
  assert.deepEqual(sent.slice(6),[{url:first,refresh:true}]);
  await click('#single-mode');
  for (mode of ['mismatch','private']) {
    await page.fill('#url',first);
    await click('#go');
    await wait('#msg .error');
    assert.equal(await page.locator('#youtube-message').count(),0);
  }
  const start = sent.length;
  mode = 'pending';
  await page.fill('#url',first);
  await click('#go');
  await wait('#cancel-parse');
  await assertEventually(() => releaseFirst);
  await click('#cancel-parse');
  releaseFirst();
  mode = 'unavailable';
  await page.fill('#url',second);
  await click('#go');
  await wait('#youtube-recheck');
  assert.deepEqual(sent.slice(start),[{url:first},{url:second}]);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('Passed',width,'px, direct-only, cancel, identity check, batch retry, two downloads, cover only');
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
    const bytes = request.url === file ? sampleHigh : request.url === lowFile ? sampleLow : null;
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
