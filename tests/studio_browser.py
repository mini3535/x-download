"""Exercise the real web app against generated files and offline platform fixtures.
Run with the repository virtual environment, Playwright Chromium and FFmpeg.
"""
from concurrent.futures import ThreadPoolExecutor
import re
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from unittest.mock import patch
import zipfile

import uvicorn
from playwright.sync_api import expect, sync_playwright

from membership_browser import login
from test_studio import animation, package, texture
from backend import media_api, studio
from backend.ffmpeg import ffmpeg_path
from backend.invite_app import create_app
from backend.materials.base import ContentEntry, FormatInfo, ImgInfo, VideoInfo
from backend.materials.catalog import identify
from backend.materials.resolve import normalize


async def mock_parser(url):
    if url == 'https://v.douyin.com/MobileLink/':
        from backend.materials.errors import LiveShare
        raise LiveShare('https://webcast.amemv.com/douyin/webcast/reflow/12345')
    key = identify(url)
    avatar = 'https://shared.fastly.steamstatic.com/qa/avatar.gif'
    if key == 'steam':
        if '/reward/' in url:
            info = VideoInfo('', avatar, '海边的风', images=[ImgInfo(avatar)])
        else:
            row = ContentEntry('https://store.steampowered.com/points/shop/app/7/reward/1', '海边的风', avatar)
            info = VideoInfo('', '', '头像目录', entries=[row], entry_total=2, next_page_url=url + '?cursor=next')
    elif key == 'hoyoplay':
        host = 'https://launcher-webstatic.mihoyo.com/'
        info = VideoInfo(host + 'clip.webm', host + 'img.jpg', '原神 · HoYoPlay', images=[ImgInfo(host + 'img.jpg')],
                         formats=[FormatInfo(label='预告片', url=host + 'next.webm?token=one%2Btwo&x=3')])
    elif key == 'pinterest':
        info = VideoInfo('https://v.pinimg.com/movie.m3u8?tag=abc%2Bdef&n=1', '', '画面')
    elif key == 'wechat_mp':
        info = VideoInfo('', '', '文章图片', images=[ImgInfo('https://mmbiz.qpic.cn/example/0')])
    elif key == 'qqmusic':
        info = VideoInfo('https://test.stream.tencentmusic.com/artwork.mp4', 'https://y.gtimg.cn/qa/cover.jpg', '夜航',
                         images=[ImgInfo('https://y.gtimg.cn/qa/cover.jpg')])
    else:
        return dict(source=url, title='本地视频示例', url='https://example.org/clip720.mp4', formats=[
            dict(url=f'https://example.org/clip{n}.mp4', height=n, width=n*2, ext='mp4') for n in (720, 360)])
    return normalize(url, key, info)


def exercise(browser, origin, password, width, sample):
    page = browser.new_page(viewport={'width': width, 'height': 880}, accept_downloads=True)
    page.set_default_timeout(9500)
    failures, external, chunks, uploads = [], [], [], []
    page.on('pageerror', lambda error: failures.append(str(error)))
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value:{writeText:async value=>{window.lastCopied=value}}})")

    def intercept(route):
        req = route.request
        if not req.url.startswith(origin + '/'):
            external.append(req.url.split('?')[0])
            return route.abort()
        if '/api/live/parse' in req.url:
            formats = [dict(url=f'https://example.org/{size}.{proto}?a=b&sig=sample', quality=str(size)+'p',
                            display_label=str(size)+'p', width=size*2, height=size, fps=30, protocol=proto,
                            line='H.264', rank=size) for size in (1080, 720) for proto in ('flv','hls')]
            return route.fulfill(json={'success': True, 'data': dict(is_live=True, platform='抖音', title='海岸直播', formats=formats)})
        if '/api/live/' in req.url:
            return route.fulfill(status=404)
        if '/chunk?' in req.url:
            length = len(req.post_data_buffer or b'')
            chunks.append(length)
            if width < 500 and length > 32768:
                return route.fulfill(status=413)
        if req.url.endswith('/api/studio') and req.method == 'POST':
            uploads.append(req.post_data_json)
        return route.continue_()

    page.route('**/*', intercept)
    click, el = page.click, page.locator

    def shot(name):
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (name, width)
        assert page.evaluate('Array.from(document.querySelectorAll("dialog[open]")).every(e=>e.scrollWidth <= e.clientWidth + 1)'), name
        if folder := os.getenv('XD_SCREENSHOTS'):
            page.screenshot(path=str(Path(folder) / f'studio-{name}-{width}.png'), full_page=True)

    def paste(url):
        el('#url').select_text()
        el('#url').evaluate('''(field,text)=>{field.focus();field.select();let d=new DataTransfer(); d.setData('text/plain',text);
          field.dispatchEvent(new ClipboardEvent('paste',{clipboardData:d,cancelable:true,bubbles:true}));}''', url)

    def close():
        page.keyboard.press('Escape')
        expect(el('dialog[open]')).to_have_count(0)

    login(page, origin, f'check-{width}', password)
    expect(el('#studio-tools')).to_be_visible()
    expect(el('#service-status')).to_contain_text('v0.')
    shot('home')
    click('[data-tool=game]')
    expect(el('#studio-catalog button')).to_have_count(7)
    shot('games')
    click('#studio-catalog button:text("动态头像")')
    expect(el('.material-grid button')).to_have_count(1)
    click('.material-next')
    expect(el('.material-heading button')).to_be_visible()
    click('.material-grid button')
    expect(el('.material-title h2')).to_have_text('海边的风')
    click('.material-heading button')
    expect(el('.material-title h2')).to_have_text('头像目录')
    click('#clear-input')
    click('[data-tool=game]')
    click('#studio-catalog button:text("原神")')
    expect(el('.material-grid .material-card')).to_have_count(1)
    click('.material-video .quality-option:last-child')
    expect(el('#preview-video')).to_have_attribute('src', re.compile('.*next.webm.*'))
    click('.material-video .material-copy')
    assert page.evaluate('window.lastCopied') == 'https://launcher-webstatic.mihoyo.com/next.webm?token=one%2Btwo&x=3'
    click('.material-video .quality-option:first-child')
    expect(el('.material-video .material-copy')).to_have_text('复制直链')
    page.evaluate('''() => { window.savedWrite = navigator.clipboard.writeText;
                              navigator.clipboard.writeText = async () => { throw new Error('denied'); }; }''')
    click('.material-video .material-copy')
    expect(el('.material-video .material-link')).to_have_value('https://launcher-webstatic.mihoyo.com/clip.webm')
    click('.material-video .quality-option:last-child')
    expect(el('.material-link')).to_have_count(0)
    page.evaluate('navigator.clipboard.writeText = window.savedWrite')
    click('.material-card .material-copy')
    assert page.evaluate('window.lastCopied') == 'https://launcher-webstatic.mihoyo.com/img.jpg'
    shot('mixed')
    paste('https://www.pinterest.com/pin/12345/')
    expect(el('.material-card .material-copy')).to_have_text('复制 HLS')
    expect(el('.material-card button:text("下载 MP4")')).to_have_count(0)
    click('.material-card .material-copy')
    assert page.evaluate('window.lastCopied') == 'https://v.pinimg.com/movie.m3u8?tag=abc%2Bdef&n=1'
    click('#clear-input')
    click('[data-tool=music]')
    expect(el('#studio-catalog button')).to_have_count(4)
    click('#studio-catalog button:text("QQ 音乐")')
    paste('https://y.qq.com/n/ryqq/albumDetail/123456')
    expect(el('.material-card')).to_have_count(2)
    shot('covers')
    click('.material-card button:text("转换")')
    el('#studio-mode').select_option('apple')
    expect(el('#studio-sound')).to_be_hidden()
    click('#studio-go')
    expect(el('#studio-output a')).to_be_visible(timeout=20000)
    with page.expect_download() as ready:
        click('#studio-output a')
    assert ready.value.suggested_filename == '夜航.zip', ready.value.suggested_filename
    with zipfile.ZipFile(ready.value.path()) as archive:
        assert archive.namelist() == ['夜航.JPG', '夜航.MOV']
    click('#studio-stop')
    close()
    paste('https://mp.weixin.qq.com/s/articleID')
    expect(el('.material-title h2')).to_have_text('文章图片')
    paste('https://mp.weixin.qq.com/sph/Example_123?tracking=unused')
    expect(el('#identified')).to_contain_text('微信视频号')
    expect(el('.convert-selected')).to_be_visible()
    paste('https://youtu.be/TEST_VIDEO1')
    expect(el('.convert-selected')).to_be_visible()
    click('.quality-option:last-child')
    click('.convert-selected')
    expect(el('#studio-dialog')).to_be_visible()
    expect(el('#studio-preview video')).to_have_attribute('src', re.compile('.*clip360.mp4.*'))
    close()
    click('#clear-input')
    click('[data-tool=convert]')
    before = len(uploads)
    el('#studio-file').set_input_files(str(sample))
    expect(el('#studio-preview video')).to_be_visible()
    assert len(uploads) == before
    el('#studio-preview video').evaluate('async v => { await v.play(); v.pause(); }')
    with page.expect_download() as image:
        click('#studio-preview .snapshot')
    assert image.value.suggested_filename == '日落.png'
    frame = image.value.path().read_bytes()
    assert frame[:8] == b'\x89PNG\r\n\x1a\n'
    assert int.from_bytes(frame[16:20], 'big') == 480 and int.from_bytes(frame[20:24], 'big') == 320
    assert len(uploads) == before
    el('#studio-mode').select_option('png')
    expect(el('.end-mark')).to_be_hidden()
    el('#studio-mode').select_option('gif')
    el('#studio-file').set_input_files(dict(name='空文件.mp4', mimeType='video/mp4', buffer=b''))
    expect(el('#studio-preview')).to_be_hidden()
    click('#studio-go')
    expect(el('#studio-state')).to_contain_text('请先选择')
    assert len(uploads) == before
    el('#studio-file').set_input_files(str(sample))
    expect(el('#studio-preview video')).to_be_visible()
    el('#studio-start').fill('0.2'); el('#studio-end').fill('1.5')
    expect(el('#studio-go')).to_be_in_viewport()
    shot('converter')
    click('#studio-go')
    expect(el('#studio-output a')).to_be_visible(timeout=20000)
    assert chunks and max(chunks) > 32768 and (width >= 500 or len(chunks) > 2), chunks
    shot('ready')
    with page.expect_download() as ready:
        click('#studio-output a')
    assert ready.value.suggested_filename == '日落.gif'
    assert ready.value.path().read_bytes().startswith(b'GIF')
    close()
    click('[data-tool=wallpaper]')
    click('#studio-history summary')
    expect(el('#studio-recent a')).to_have_text('日落.gif')
    click('#studio-recent button')
    expect(el('#studio-history')).to_be_hidden()
    el('#studio-file').set_input_files(dict(name='星空.pkg', mimeType='application/octet-stream',
                                           buffer=package([('image.tex',texture()), ('loop.gif',animation())])))
    click('#studio-go')
    expect(el('#studio-output .wallpaper-file')).to_have_count(2)
    shot('wallpaper')
    with page.expect_download() as ready:
        click('#studio-output .wallpaper-file:last-child')
    assert ready.value.suggested_filename == 'loop.gif'
    click('#studio-stop')
    close()
    paste('https://www.douyin.com/search/test?live_web_rid=Summer42' if width > 500 else
          'https://v.douyin.com/MobileLink/')
    expect(el('[data-copy-stream]')).to_have_count(4)
    el('[data-copy-stream=hls]').first.click()
    assert page.evaluate('window.lastCopied') == 'https://example.org/1080.hls?a=b&sig=sample'
    el('[data-copy-stream=flv]').last.click()
    assert page.evaluate('window.lastCopied') == 'https://example.org/720.flv?a=b&sig=sample'
    shot('live')
    assert not external, external
    assert not failures, failures
    page.close()
    print(width, 'px passed. Old proxy fallback:', width < 500, flush=True)


def main():
    with (tempfile.TemporaryDirectory() as tmp, socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool):
        sample = Path(tmp) / '日落.mp4'
        subprocess.run([ffmpeg_path(), '-v','error','-f','lavfi','-i','testsrc2=s=480x320:r=24:d=3',
                        '-c:v','libx264','-pix_fmt','yuv420p','-threads','1',str(sample)], check=True)
        listener.bind(('127.0.0.1', 0))
        origin = 'http://127.0.0.1:' + str(listener.getsockname()[1])

        async def media(target, **kwargs):
            if target.endswith(('.gif', '.jpg', '/0')):
                return media_api.Response(animation(), media_type='image/gif')
            return media_api.Response(sample.read_bytes(), media_type='video/mp4')

        with (patch.dict(os.environ, XDOWNLOAD_DATA=tmp+'/data', XDOWNLOAD_SPOOL=tmp+'/cache', XDOWNLOAD_ORIGIN=origin,
                         XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_DIRECT_HTTPS='0'),
              patch.object(media_api, '_parse_url', side_effect=mock_parser), patch.object(media_api, '_proxy_stream', side_effect=media),
              patch.object(studio, 'fetch_file', side_effect=lambda _, url, path, *args: path.write_bytes(sample.read_bytes()))):
            app = create_app()
            password = app.state.accounts.initialize_admin()
            server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
            future = pool.submit(server.run, sockets=[listener])
            try:
                with sync_playwright() as runtime:
                    browser = runtime.chromium.launch()
                    for width in (1366, 375, 320):
                        name = f'check-{width}'
                        app.state.accounts.authenticate(name, password, app.state.accounts.issue(name))
                        exercise(browser, origin, password, width, sample)
                    browser.close()
            finally:
                server.should_exit = True
                future.result(timeout=10)


if __name__ == '__main__':
    main()
