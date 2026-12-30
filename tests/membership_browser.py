"""Run with python tests/membership_browser.py after installing Playwright and Chromium.

Exercises the real ASGI routes and templates with an isolated SQLite database.
The parser and media server use local fixtures. No external requests are made.
"""
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend import media_api
from backend.invite_app import create_app

SOURCE = 'https://www.bilibili.com/video/BV1234'
MEDIA = 'https://media.example.org/sample.mp4'
TITLE = '成员自己的作品'
OTHER_TITLE = '另一位成员的记录'
PASSWORD = 'local-fixture-member-password'
NEW_PASSWORD = 'local-fixture-new-password'


def login(page, origin, name, password):
    page.goto(origin + '/login')
    page.locator('#name').fill(name)
    page.locator('#password').fill(password)
    page.locator('#enter').click()
    page.wait_for_url(origin + '/')


def set_password(page, invite, password, expect_success=True):
    page.goto(invite)
    expect(page.locator('#title')).to_have_text('设置登录密码')
    page.locator('#password').fill(password)
    page.locator('#confirm').fill(password)
    page.locator('#enter').click()
    if expect_success:
        page.wait_for_url(invite.split('/login')[0] + '/')
    else:
        expect(page.locator('#message')).to_contain_text('已使用')


def exercise(browser, origin, store, admin_password):
    wide = browser.new_context(viewport={'width': 1440, 'height': 900})
    phone = browser.new_context(viewport={'width': 375, 'height': 812}, is_mobile=True, has_touch=True)
    fresh = browser.new_context()
    admin, member, other = wide.new_page(), phone.new_page(), fresh.new_page()
    page_errors = []
    for page in (admin, member, other):
        page.on('pageerror', lambda exc: page_errors.append(str(exc)))
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/') else route.abort())
    login(admin, origin, 'admin', admin_password)
    admin.locator('#account-menu').click()
    admin.get_by_role('link', name='会员管理').click()
    expect(admin.get_by_role('heading', name='会员管理')).to_be_visible()
    expect(admin.locator('#members')).to_contain_text('admin')
    admin.locator('#invite-open').click()
    admin.locator('#member-name').fill('browser-member')
    admin.locator('#tier').select_option('trial')
    expect(admin.locator('[name=member_days]')).to_have_value('7')
    expect(admin.locator('[name=daily_limit]')).to_have_value('5')
    admin.locator('[name=daily_limit]').fill('1')
    admin.locator('#policy-save').click()
    expect(admin.locator('#issued-invite')).to_be_visible()
    invite = admin.locator('#invite-url').input_value()
    assert invite.startswith(origin + '/login#browser-member/')
    admin.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText(value) { window.copiedInvite = value; return Promise.resolve(); }}})")
    admin.locator('#copy-invite').click()
    expect(admin.locator('#member-message')).to_contain_text('已复制')
    assert admin.evaluate('window.copiedInvite') == invite
    admin.locator('#hide-invite').click()
    expect(admin.locator('#invite-url')).to_have_value('')
    row = admin.locator('#members [data-account=browser-member]')
    expect(row).to_contain_text('待激活')
    set_password(member, invite, PASSWORD)
    set_password(other, invite, PASSWORD, expect_success=False)
    assert member.evaluate("fetch('/api/admin/members').then(r => r.status)") == 403
    assert member.evaluate('''async ([source, media, title]) => {
      const result = await fetch('/api/parse', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({url: source})});
      if (!(await result.json()).success) throw new Error('fixture parse failed');
      const url = '/api/stream?' + new URLSearchParams({url: media, filename: title, download: '1'});
      const saved = await fetch(url);
      if (await saved.text() !== 'fixture' || saved.status !== 200) throw new Error('fixture save failed');
      const denied = await fetch(url);
      return denied.status === 429 && (await denied.json()).error_code === 'daily_download_limit';
    }''', [SOURCE, MEDIA, TITLE])
    member.locator('#account-menu').click()
    member.get_by_role('link', name='会员中心').click()
    expect(member.locator('#summary-tier')).to_have_text('体验会员')
    expect(member.locator('#summary-usage')).to_have_text('1 / 1')
    expect(member.locator('#history')).to_contain_text(TITLE)
    expect(member.locator('#history')).not_to_contain_text(OTHER_TITLE)
    assert member.evaluate('document.documentElement.scrollWidth <= innerWidth')
    admin.locator('#refresh-history').click()
    expect(admin.locator('#history')).to_contain_text(OTHER_TITLE)
    expect(admin.locator('#history')).to_contain_text(TITLE)
    admin.locator('#refresh').click()
    expect(row).to_contain_text('1 / 1')
    login(other, origin, 'browser-member', PASSWORD)
    member.reload()
    member.wait_for_url(origin + '/login')
    row.get_by_role('button', name='设置会员').click()
    admin.locator('#tier').select_option('lifetime')
    expect(admin.locator('#expiry')).to_have_value('forever')
    admin.locator('#policy-save').click()
    expect(row).to_contain_text('永久会员')
    expect(row).to_contain_text('1 / 不限')
    admin.once('dialog', lambda dialog: dialog.accept())
    row.get_by_role('button', name='重置密码').click()
    expect(admin.locator('#issued-invite')).to_be_visible()
    reset = admin.locator('#invite-url').input_value()
    assert reset != invite
    other.reload()
    other.wait_for_url(origin + '/login')
    set_password(member, reset, NEW_PASSWORD)
    mobile_admin = browser.new_context(viewport={'width': 375, 'height': 812}, is_mobile=True, has_touch=True)
    phone_admin = mobile_admin.new_page()
    phone_admin.on('pageerror', lambda exc: page_errors.append(str(exc)))
    login(phone_admin, origin, 'admin', admin_password)
    phone_admin.goto(origin + '/admin')
    mobile_row = phone_admin.locator('#members [data-account=browser-member]')
    expect(mobile_row).to_contain_text('正常')
    assert phone_admin.evaluate('document.documentElement.scrollWidth <= innerWidth')
    phone_admin.locator('#invite-open').click()
    expect(phone_admin.locator('#policy-dialog')).to_be_visible()
    assert phone_admin.evaluate('document.documentElement.scrollWidth <= innerWidth')
    phone_admin.locator('#policy-cancel').click()
    phone_admin.once('dialog', lambda dialog: dialog.accept())
    mobile_row.get_by_role('button', name='停用').click()
    expect(mobile_row).to_contain_text('已停用')
    member.goto(origin + '/membership')
    member.wait_for_url(origin + '/login')
    mobile_row.get_by_role('button', name='启用').click()
    expect(mobile_row).to_contain_text('正常')
    with store.connect(write=True) as db:
        db.execute('UPDATE users SET member_until=? WHERE name=?', (int(time.time()) - 1, 'browser-member'))
        db.execute("UPDATE users SET tier='trial' WHERE name='browser-member'")
    phone_admin.locator('#refresh').click()
    expect(mobile_row).to_contain_text('会员已过期')
    mobile_row.get_by_role('button', name='续期').click()
    expect(phone_admin.locator('[name=member_days]')).to_have_value('7')
    phone_admin.locator('#policy-save').click()
    expect(mobile_row).to_contain_text('正常')
    login(member, origin, 'browser-member', NEW_PASSWORD)
    assert not page_errors, page_errors


def main():
    with (tempfile.TemporaryDirectory() as directory,
          socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener,
          ThreadPoolExecutor(max_workers=1) as worker):
        listener.bind(('127.0.0.1', 0))
        origin = 'http://127.0.0.1:' + str(listener.getsockname()[1])
        with (patch.dict(os.environ, XDOWNLOAD_DATA=directory, XDOWNLOAD_SPOOL=directory + '/cache',
                         XDOWNLOAD_ORIGIN=origin, XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_DIRECT_HTTPS='0'),
              patch.object(media_api, '_parse_url', return_value={'source': SOURCE, 'title': TITLE, 'url': MEDIA}),
              patch.object(media_api, '_proxy_stream', return_value=media_api.Response(b'fixture', media_type='video/mp4'))):
            app = create_app()
            store = app.state.accounts
            password = store.initialize_admin()
            token = store.issue('other-member')
            other = store.lookup(store.authenticate('other-member', PASSWORD, token))
            record = store.reserve_download(other['id'], source=SOURCE, title=OTHER_TITLE)
            store.finish_download(record, 'ready')
            server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
            future = worker.submit(server.run, sockets=[listener])
            try:
                for _ in range(100):
                    try:
                        with urllib.request.urlopen(origin + '/readyz', timeout=0.5) as reply:
                            if reply.status == 200:
                                break
                    except OSError:
                        if future.done():
                            future.result()
                            raise RuntimeError('Local fixture server stopped')
                        time.sleep(0.05)
                else:
                    raise RuntimeError('Local fixture server did not start')
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        exercise(browser, origin, store, password)
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                future.result(timeout=10)
    print('Membership browser checks passed at 1440 px and 375 px.')


if __name__ == '__main__':
    main()
