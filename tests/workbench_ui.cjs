// Headless interactions against local fixtures only. No external requests or clipboard writes.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../web');
const template = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const origin = 'http://127.0.0.1:17700';
const video = 'https://youtu.be/TestClip_01';
const channels = 'https://weixin.qq.com/sph/Example_123';
const gallery = 'https://www.douyin.com/note/12345678';
const invalid = 'https://example.org/unavailable';
const room = 'https://live.bilibili.com/123';
const image = origin + '/assets/coast.svg';
const title = '示例作品 · 这是一条很长的标题，用来检查两行省略效果和完整内容。'.repeat(4);
const formats = [1080, 720, 480, 360, 240, 144].map(height => ({
  height, width: Math.round(height * 16 / 9), fps: 30, ext: 'mp4', filesize: 1234567,
  url: origin + '/movie-' + height + '.mp4?signature=private', vcodec: 'avc1',
}));

async function exercise(browser, width) {
  const page = await browser.newPage({viewport: {width, height: 820}, reducedMotion: 'reduce'});
  const errors = [], sent = [];
  let member = '1', name = 'test_visitor_with_a_long_name', pause;
  const click = target => page.locator(target).click();
  const visible = target => page.locator(target).waitFor();
  const shot = async label => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ' overflow');
    if (process.env.XD_SCREENSHOTS) await page.screenshot({fullPage:true, path:path.join(process.env.XD_SCREENSHOTS, label + '-' + width + '.png')});
  };
  const ready = async () => {
    await page.goto(origin + '/');
    await visible('#service-status[data-state=online]');
  };
  const hold = () => {
    let resolve;
    pause = new Promise(r => { resolve = r; });
    return () => { pause = null; resolve(); };
  };
  page.setDefaultTimeout(6500);
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    window.clipReads = 0;
    Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
      readText() {
        window.clipReads++;
        if (window.clip === 'pending') return new Promise(resolve => { window.returnClip = resolve; });
        if (window.clip === 'denied') throw new Error('permission denied');
        return Promise.resolve(window.clip);
      },
    }});
  });
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    const json = (json, status = 200) => route.fulfill({status, json});
    const p = url.pathname;
    assert.equal(url.origin, origin);
    if (p === '/') return route.fulfill({contentType:'text/html; charset=utf-8',
      body:template.replace('<main>', '<main data-member-id="' + member + '" data-account="' + name + '">')});
    if (p.startsWith('/assets/')) return route.fulfill({path:path.join(root, p)});
    if (p === '/api/live/workspace') return json({success:true,data:{rooms:[],replays:[],pushes:[],obs_profiles:[],
      health:{ffmpeg:true,mediamtx:{available:false,running:false},disk_free:12e9,desktop:false}}});
    if (p === '/api/health') return json({ok:true, yt_dlp:true, streamlink:true, ffmpeg:true,
      douk_downloader:false, wechat_mode:'official', resolver_mode:'local', version:'1.2.3'});
    if (p === '/api/parse') {
      const payload = request.postDataJSON();
      const source = payload.url;
      sent.push(payload);
      if (pause && source === invalid) await pause;
      if (source === invalid) return json({success:false, error:'来源未提供视频。'}, 422);
      if (source === channels && !payload.refresh) return json({success:false, error:'仅有封面',
        data:{source, thumbnail:image, wechat_resolver:'official'}, error_code:'wechat_no_video',
        preview_url:'https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123'}, 422);
      if (source === gallery) return json({success:true, data:{title:'湖边的夏日', source, images:[image,image,image],
        audio_title:'示例背景音乐', audio_url:origin+'/sample.aac', platform:'douyin'}});
      return json({success:true, data:{source, thumbnail:image, title:source === channels ? '测试短片' : title,
        platform:source === channels ? 'wechat_channels' : 'youtube', duration:588, digg_count:381,
        uploader:'示例作者'.repeat(10), formats, url:formats[0].url}});
    }
    if (p === '/api/live/parse') {
      assert.equal(request.postDataJSON().url, room);
      return json({success:true, data:{source:room, platform:'哔哩哔哩', title:'森林直播间', uploader:'测试者',
        result_id:'sample', is_live:true, formats:[{quality:'原画', recordable:true, stream_name:'original', rank:3},
          {quality:'高清', recordable:true, stream_name:'hd', rank:2}]}});
    }
    if (p === '/api/live/recordings') {
      assert.deepEqual(request.postDataJSON(), {url:room, stream_name:'hd', result_id:'sample'});
      return json({success:true, data:{job_id:'a'.repeat(32), title:'森林直播间', quality:'高清', status:'recording'}});
    }
    if (p.endsWith('/stop')) return json({success:true, data:{status:'stopped', title:'森林直播间', quality:'高清',
      bytes_written:8400, elapsed:15, download_url:'yes'}});
    if (p === '/api/stream') return route.fulfill({status:204});
    errors.push('Unhandled request ' + p);
    return route.abort();
  });
  await ready();
  assert.match(await page.getAttribute('#account-menu', 'aria-label'), new RegExp(name));
  await click('#account-menu');
  assert.equal(await page.textContent('#menu-name'), name);
  assert.ok(await page.isVisible(width < 566 ? '#menu-name' : '#account-name'));
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => window.clipReads), 0);
  const paste = async text => {
    await page.evaluate(value => { window.clip = value; }, text);
    await click('#paste-input');
  };
  for (const value of ['denied', '  ', 'a'.repeat(16385)]) {
    await paste(value);
    await visible('#paste-note');
    assert.match(await page.innerText('#paste-note'), value.length > 16384 ? /过长/ : /长按粘贴/);
    assert.equal(await page.inputValue('#url'), '');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'url');
  }
  await paste('pending');
  assert.ok(await page.isDisabled('#paste-input'));
  await page.fill('#url', video);
  await page.evaluate(value => window.returnClip(value), invalid);
  assert.equal(await page.inputValue('#url'), video);
  assert.ok(!await page.isVisible('#paste-note'));
  await click('#clear-input');
  await paste('pending');
  await click('#batch-mode');
  await page.evaluate(value => window.returnClip(value), invalid);
  assert.equal(await page.inputValue('#batch-urls'), '');
  await paste([video, gallery, video].join('\n'));
  assert.equal(await page.inputValue('#batch-urls'), [video, gallery, video].join('\n'));
  assert.match(await page.innerText('#identified'), /2 条/);
  await click('#clear-input');
  await click('#single-mode');
  await paste(video + '\r\n' + gallery);
  assert.equal(await page.inputValue('#url'), video + ' ' + gallery);
  assert.match(await page.innerText('#parse-hint'), /批量解析/);
  assert.equal(sent.length, 0);
  await click('#clear-input');
  await page.fill('#url',video);
  await click('#mode-live');
  assert.equal(await page.inputValue('#url'), '');
  assert.match(await page.locator('.panorama').evaluate(el => getComputedStyle(el).backgroundImage), /harbor\.svg/);
  assert.equal(await page.innerText('#platform-count'), '15 个');
  await paste(room);
  await click('#mode-video');
  assert.equal(await page.inputValue('#url'), video);
  await click('#mode-live');
  assert.equal(await page.inputValue('#url'), room);
  await click('#clear-input');
  await click('#mode-video');
  assert.match(await page.locator('.panorama').evaluate(el => getComputedStyle(el).backgroundImage), /coast\.svg/);
  await click('#clear-input');
  assert.equal(sent.length, 0);
  assert.ok(!await page.isVisible('#history-count'));
  assert.equal(await page.locator('#platform-list li').count(), 9);
  await click('#platform-list li:nth-child(2) button');
  assert.match(await page.innerText('#platform-domains'), /weixin.qq.com/);
  await click('#focus-link');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'url');
  await click('#platform-toggle');
  assert.equal(await page.getAttribute('#platform-toggle', 'aria-expanded'), 'true');
  assert.equal(await page.locator('#platform-list li').count(), 41);
  assert.equal(new Set(await page.locator('#platform-list button').allTextContents()).size, 41);
  assert.equal(await page.textContent('#platform-count'), '41 个');
  await shot('platforms');
  await click('#platform-toggle');
  assert.equal(await page.getAttribute('#platform-toggle', 'aria-expanded'), 'false');
  assert.equal(await page.locator('#platform-list li').count(), 9);
  await click('#help-open');
  await visible('#help-dialog');
  await page.keyboard.press('Escape');
  await click('#go');
  assert.match(await page.innerText('#msg'), /没有找到/);
  assert.equal(sent.length, 0);
  await page.fill('#url', '一起看看 ' + video + '，' + gallery);
  await click('#go');
  assert.match(await page.innerText('#msg'), /批量/);
  assert.equal(sent.length, 0);
  await click('#clear-input');
  assert.equal(await page.inputValue('#url'), '');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'url');

  // Cancel a blocked response and submit a new link before the old reply arrives.
  const release = hold();
  await page.fill('#url', invalid);
  const failed = page.waitForEvent('requestfailed', req => req.url().endsWith('/api/parse'));
  await click('#go');
  await visible('#pending');
  assert.ok(await page.isDisabled('#batch-mode'));
  assert.ok(!await page.isVisible('#headline'));
  const cancel = await page.locator('#cancel-parse').boundingBox();
  assert.ok(cancel.y + cancel.height < 680);
  await shot('busy');
  await click('#cancel-parse');
  await failed;
  assert.equal(await page.inputValue('#url'), invalid);
  assert.ok(await page.isVisible('#welcome'));
  assert.ok(await page.isVisible('#headline'));
  await click('#clear-input');
  await paste('复制这段分享文案《示例》 ' + video + '?si=private#params ，打开看看');
  await visible('#download-selected');
  release();
  assert.deepEqual(sent.at(-1), {url:video});
  assert.equal(await page.locator('[data-quality-index]').count(), 6);
  const player = await page.locator('#preview-video').boundingBox();
  const picker = await page.locator('.quality-picker').boundingBox();
  assert.ok(width > 800 ? player.x + player.width <= picker.x : player.y + player.height <= picker.y);
  await click('[data-quality-index="3"]');
  assert.equal((await page.innerText('#download-selected')).trim(), '下载视频 · 360P');
  assert.match(await page.innerText('#format-details'), /MP4 · 640 × 360 · 30 FPS · H.264/);
  assert.equal(await page.getAttribute('#raw-selected', 'href'), formats[3].url);
  for (const [selector,key] of [['#preview-video','src'], ['#download-selected','href']]) {
    assert.equal(new URL(await page.getAttribute(selector,key),origin).searchParams.get('url'), formats[3].url);
  }
  assert.equal(await page.innerText('#msg'), '');
  assert.equal(await page.innerText('#history-count'), '1');
  assert.ok(!await page.isVisible('#headline'));
  await shot('versions');
  await click('#info-open');
  assert.equal(await page.textContent('#info-body h3'), title);
  await page.keyboard.press('Escape');
  await click('#history-open');
  assert.ok(!(await page.evaluate(() => JSON.stringify(sessionStorage))).includes('private'));
  assert.equal(await page.innerText('#history-list small'), video);
  await click('#history-list button');
  assert.equal(await page.inputValue('#url'), video);
  assert.equal(sent.length, 2);
  assert.ok(!await page.isVisible('#result'));

  await click('#batch-mode');
  await page.fill('#batch-urls', Array.from({length:11}, (_, i) => video + i).join('\n'));
  await click('#go');
  assert.equal(sent.length, 2);
  assert.match(await page.innerText('#msg'), /最多解析 10/);
  await page.fill('#batch-urls', [video, '示例：' + gallery + '。', video, invalid, channels,
    channels.replace('weixin.', 'mp.weixin.')+'?via=private',
    'https://channels.weixin.qq.com/finder-preview/pages/sph?id=Example_123&from=private'].join('\n'));
  assert.match(await page.innerText('#identified'), /4 条/);
  assert.ok(!(await page.isVisible('#wechat-once')));
  await page.press('#batch-urls', 'Control+Enter');
  await visible('#batch-results');
  assert.deepEqual(sent.slice(2), [{url:video},{url:gallery},{url:invalid},{url:channels}]);
  assert.match(await page.innerText('#batch-summary'), /2 \/ 4/);
  await click('[data-quality-index="3"]');
  await click('.batch-item:nth-child(2)');
  assert.equal(await page.locator('.gallery-download').count(), 3);
  const zip = new URL(await page.getAttribute('#gallery-download-selected','href'), origin);
  assert.equal(zip.pathname, '/api/gallery-download');
  assert.equal(zip.searchParams.get('title'), '湖边的夏日');
  const photo = new URL(await page.locator('.gallery-download').first().getAttribute('href'), origin);
  assert.equal(photo.searchParams.get('filename'), '01 - 湖边的夏日');
  await click('[data-gallery-mode=audio]');
  assert.match(await page.getAttribute('#gallery-download-selected','href'), /sample.aac/);
  const audio = new URL(await page.getAttribute('#gallery-download-selected', 'href'), origin);
  assert.equal(audio.searchParams.get('filename'), '湖边的夏日');
  await shot('gallery');
  await click('.batch-item:nth-child(3)');
  assert.match(await page.innerText('#msg'), /未提供视频/);
  await click('.batch-item:nth-child(4)');
  assert.match(await page.innerText('.batch-item:nth-child(4)'), /仅封面/);
  await click('#wechat-recheck');
  await visible('#download-selected');
  assert.deepEqual(sent.at(-1), {url:channels,refresh:true});
  assert.equal(sent.length, 7);
  assert.match(await page.innerText('#batch-summary'), /3 \/ 4/);
  assert.match(await page.innerText('.work-title'), /测试短片/);
  const videoDownload = new URL(await page.getAttribute('#download-selected', 'href'), origin);
  assert.equal(videoDownload.searchParams.get('filename'), '测试短片');
  await shot('mixed');
  await click('.batch-item:first-child');
  assert.equal(await page.getAttribute('[data-quality-index="3"]', 'aria-pressed'), 'true');
  assert.equal(await page.getAttribute('#raw-selected','href'), formats[3].url);
  await click('.batch-item:nth-child(2)');
  assert.match(await page.getAttribute('#gallery-download-selected','href'), /sample.aac/);

  const resume = hold();
  await page.fill('#batch-urls', [gallery, invalid, channels].join('\n'));
  const blocked = page.waitForRequest(req => req.url().endsWith('/api/parse') && req.postDataJSON().url === invalid);
  await click('#go');
  await blocked;
  await click('#cancel-parse');
  resume();
  await visible('#gallery-download-selected');
  assert.match(await page.innerText('#batch-summary'), /已取消/);
  assert.deepEqual(sent.slice(7), [{url:gallery},{url:invalid}]);

  // Retain history across refresh but never reuse the previous account.
  member = '2';
  await ready();
  await click('#history-open');
  assert.equal(await page.locator('#history-list button').count(), 0);
  member = '1';
  await ready();
  await click('#history-open');
  assert.equal(await page.locator('#history-list button').count(), 3);
  await page.locator('#history-list button').filter({hasText:channels}).click();
  await page.press('#url','Enter');
  await visible('#wechat-recheck');
  assert.deepEqual(sent.at(-1), {url:channels});
  await click('#history-open');
  await click('#history-clear');
  assert.ok(!await page.isVisible('#history-count'));
  assert.equal(await page.locator('#history-list button').count(), 0);
  await page.keyboard.press('Escape');
  await click('#batch-mode');
  await page.fill('#batch-urls', Array.from({length:10}, (_, i) => video + i).join('\n'));
  await click('#go');
  await visible('#batch-toggle');
  assert.equal(await page.innerText('#history-count'), '10');
  assert.ok(await page.locator('.workspace-head').evaluate(el => el.scrollWidth <= el.clientWidth && el.clientHeight < 48));
  assert.equal(await page.locator('.batch-item:visible').count(), 4);
  await click('#batch-toggle');
  assert.equal(await page.locator('.batch-item:visible').count(), 10);
  await click('.batch-item:last-child');
  await click('#batch-toggle');
  assert.ok(await page.isVisible('.batch-item:last-child.active'));
  assert.equal(await page.locator('.batch-item:visible').count(), 4);
  await click('#mode-live');
  await page.fill('#url','分享直播间 ' + room + ' ，来看');
  await click('#go');
  await visible('#live-record-start');
  await click('[data-live-index="1"]');
  await click('#live-record-start');
  await visible('#lw-dialog');
  assert.ok(await page.getByLabel(/^开启自动录制/).isChecked());
  assert.ok(await page.getByLabel(/^开启监控/).isChecked());
  await page.keyboard.press('Escape');
  assert.ok(await page.isVisible('#live-workspace'));
  await shot('live');
  await click('#mode-video');
  assert.ok(!await page.isVisible('#result'));
  assert.ok(!await page.isVisible('#live-workspace'));
  await page.fill('#url', video);
  await click('#go');
  await visible('#download-selected');
  await click('#clear-input');
  assert.ok(await page.isVisible('#headline'));
  assert.ok(!await page.isVisible('#result'));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {configurable:true, get() { throw new Error('unavailable'); }});
  });
  await ready();
  assert.ok(!await page.isVisible('#paste-input'));
  await page.fill('#url', video);
  assert.match(await page.innerText('#identified'), /YouTube/);
  assert.deepEqual(errors, []);
  await page.close();
  console.log(width, 'passed navigation, clipboard, share text, cancellation, versions, gallery, batch retry, history and live recording');
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.XD_CHROME || undefined, headless:true});
  try {
    await Promise.all([1440, 810, 620, 390, 320].map(w => exercise(browser, w)));
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
