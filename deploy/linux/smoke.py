"""Local acceptance test without connecting to any platform or creating permanent accounts."""
import http.cookiejar
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def main():
    os.chdir(Path(__file__).resolve().parent)
    from backend import __version__
    # The running service only checks for packages until a parser is first used.
    # Import them here in the short-lived check process to catch broken installs.
    subprocess.run([sys.executable, '-B', '-c',
                    'from streamlink import Streamlink, StreamError; '
                    'from streamlink.stream.hls import HLSStream; '
                    'from streamlink.stream.http import HTTPStream; '
                    'from PIL import Image, features; import piexif, lxml.html; assert features.check("webp"); '
                    'from backend.materials import livephoto, resolve, wallpaper; '
                    'from yt_dlp import YoutubeDL'], check=True)
    with tempfile.TemporaryDirectory(prefix='xd-preflight-') as tmp:
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0))
            port=listener.getsockname()[1]
        origin='http://127.0.0.1:'+str(port)
        env={**os.environ,'XDOWNLOAD_DATA':tmp+'/state','XDOWNLOAD_SPOOL':tmp+'/spool',
             'XDOWNLOAD_ORIGIN':origin,'XDOWNLOAD_WECHAT_PUBLIC':'1','XDOWNLOAD_WECHAT_ASK':'1','HOME':tmp,
             'PYTHONNOUSERSITE':'1','PYTHONDONTWRITEBYTECODE':'1'}
        def admin(*args):
            return subprocess.check_output([sys.executable,'-B','-m','backend.accounts',*args],env=env,text=True)
        browser=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def call(path, data=None, want=200):
            req=urllib.request.Request(origin+path, data=None if data is None else json.dumps(data).encode(),
                    headers={'Origin':origin,'Content-Type':'application/json'})
            try:
                reply=browser.open(req, timeout=8)
            except urllib.error.HTTPError as e:
                reply=e
            with reply:
                if reply.status != want:
                    raise RuntimeError(f'{path} 应返回 {want}，实际返回 {reply.status}')
                return json.load(reply)
        proc=subprocess.Popen([sys.executable,'-B','-m','uvicorn','backend.invited:app','--host','127.0.0.1',
                '--port',str(port),'--loop','asyncio','--http','h11','--no-proxy-headers','--no-access-log','--log-level','error'],env=env)
        try:
            for _ in range(160):
                if proc.poll() is not None:
                    raise RuntimeError('临时服务未启动。')
                try:
                    if call('/readyz').get('mode')=='invite': break
                except OSError:time.sleep(0.1)
            else: raise RuntimeError('临时服务未通过就绪检查。')
            call('/api/me',want=401)
            name='xdcheck'
            invite=admin('invite',name).splitlines()[-1]
            token=invite.split('#',1)[1].split('/',1)[1]
            pwd=secrets.token_urlsafe(24)
            call('/api/auth/activate',{'token':token,'name':name,'password':pwd})
            if call('/api/me')['name']!=name:raise RuntimeError('账号未激活。')
            health=call('/api/health')
            if health.get('version') != __version__ or health.get('desktop') is not False:
                raise RuntimeError('服务版本或界面类型不匹配。')
            if not all(health.get(k) for k in ('ok','ffmpeg','yt_dlp','streamlink')):
                raise RuntimeError('请检查 FFmpeg、yt-dlp 和 Streamlink。')
            if (health.get('resolver_mode') != 'local' or health.get('wechat_mode') != 'official'
                    or health.get('wechat_public') is not False or health.get('wechat_provider') is not None):
                raise RuntimeError('旧配置不应改变本站直连方式。')
            call('/api/auth/logout',{});call('/api/me',want=401)
            call('/api/auth/login',{'name':name,'password':pwd})
            new_password=secrets.token_urlsafe(24)
            call('/api/auth/password',{'current_password':pwd,'new_password':new_password})
            if call('/api/me')['name']!=name:raise RuntimeError('改密后登录状态异常。')
            call('/api/auth/logout',{})
            call('/api/auth/login',{'name':name,'password':pwd},want=401)
            call('/api/auth/login',{'name':name,'password':new_password})
            admin('disable',name);call('/api/me',want=401)
            print('临时服务、组件、邀请激活、修改密码、退出、重新登录及停用检查通过。')
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()


if __name__=='__main__':main()
