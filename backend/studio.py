"""Short-lived per-member uploads and isolated media conversions for the Linux site."""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from backend import media_api
from backend.download_names import attachment_header, download_filename
from backend.materials.artwork import MAX_SOURCE, StudioError, fetch_file
from backend.materials.catalog import COVERS, identify
from backend.materials.convert import OUTPUTS, options
from backend.member_downloads import charge_download
from backend.paths import ROOT
from backend.sharing import member, require_grant

router = APIRouter(tags=['素材与转换'])
CHUNK = 2 << 20
CHUNK_PATH = re.compile(r'/api/studio/[0-9a-f]{32}/chunk')
FREE = 3 << 30
SUFFIXES = {'.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi', '.gif', '.apng', '.webp', '.jpg', '.jpeg', '.png'}


def error(text, status=400):
    return JSONResponse({'success': False, 'error': text}, status_code=status)


def missing():
    return error('转换任务不存在、已取消或已过期。', 404)


@dataclass
class Job:
    owner: int
    directory: Path
    title: str
    opts: dict
    expected: int
    source: str = ''
    url: str = ''
    playlist: bool = False
    paired: str = ''
    ident: str = field(default_factory=lambda: secrets.token_hex(16))
    created: float = field(default_factory=time.monotonic)
    updated: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    status: str = 'uploading'
    phase: str = '等待上传'
    offset: int = 0
    percent: int = 0
    busy: bool = False
    readers: int = 0
    failure: str = ''
    output: Path | None = None
    assets: list = field(default_factory=list)
    skipped: int = 0
    charge: object = None

    @property
    def filename(self):
        return download_filename(self.title, OUTPUTS[self.opts['mode']])

    def public(self):
        root = '/api/studio/' + self.ident
        data = dict(job_id=self.ident, status=self.status, phase=self.phase, offset=self.offset, percent=self.percent,
                    error=self.failure, filename=self.filename, mode=self.opts['mode'])
        if self.status == 'ready':
            data.update(download_url=root + '/file', skipped=self.skipped, assets=[
                dict(name=r['name'], size=r['size'], kind=r['kind'], url=f"{root}/assets/{r['id']}/file")
                for r in self.assets])
        return data


class Studio:
    """All mutations are synchronous and short. Only the shared file worker does media processing."""
    def __init__(self, spool):
        self.spool = spool
        self.jobs = {}
        self.lock = threading.RLock()

    def find(self, owner, ident):
        job = self.jobs.get(ident)
        if not job or job.owner != owner or job.cancel.is_set():
            return None
        if job.status == 'ready' and time.monotonic() - job.updated >= 1200:
            self.remove(job)
            return None
        return job

    def remove(self, job):
        job.cancel.set()
        if not job.busy and job.readers == 0 and self.jobs.pop(job.ident, None) is not None:
            shutil.rmtree(job.directory, ignore_errors=True)

    def prune(self, disabled=(), *, stop=False):
        now = time.monotonic()
        with self.lock:
            for job in list(self.jobs.values()):
                age = now - job.updated
                if (stop or job.owner in disabled or now - job.created > 3600 or
                        job.status == 'uploading' and age > 600 or job.status == 'ready' and age >= 1200 or
                        job.status == 'error' and age > 180):
                    self.remove(job)

    def advance(self, job, status, phase, percent):
        with self.lock:
            job.status, job.phase, job.percent, job.updated = status, phase, int(percent), time.monotonic()

    def start(self, request, job):
        charge = charge_download(request, job.source, job.title if job.source else '本地文件转换',
                                 'wallpaper' if job.opts['mode'] == 'wallpaper' else 'convert')
        if isinstance(charge, JSONResponse):
            self.remove(job)
            return charge
        job.charge, job.busy = charge, True
        self.advance(job, 'queued', '等待转换', 0)
        try:
            media_api._download_executor.submit(self.run, job)
        except RuntimeError:
            charge.finish('refunded')
            job.busy = False
            self.remove(job)
            return error('转换队列暂时不可用。', 503)
        return JSONResponse(job.public(), status_code=202)

    def run(self, job):
        deadline = time.monotonic() + 240
        work = job.directory
        mode = job.opts['mode']

        def check():
            if job.cancel.is_set():
                raise StudioError('已取消转换。')
            if time.monotonic() > deadline:
                raise StudioError('处理超时，请选择更短或更小的文件。')

        def progress(fraction):
            self.advance(job, 'fetching', '正在读取来源素材', 1 + fraction * 43)

        def execute():
            check()
            if shutil.disk_usage(work).free < FREE:
                raise StudioError('服务器临时空间不足，请联系管理员。')
            if job.url:
                progress(0)
                fetch_file(job.source, job.url, work / 'input', job.playlist, check, progress)
                if job.paired:
                    fetch_file(job.source, job.paired, work / 'paired', False, check, lambda _: None, limit=32 << 20)
            check()
            self.advance(job, 'processing', '正在提取壁纸素材' if mode == 'wallpaper' else '正在转换并校验文件', 48)
            (work / 'options.json').write_text(json.dumps({**job.opts, 'title': job.title}), encoding='utf-8')
            # Spawn on demand, with no member credentials, network configuration, or inherited server paths.
            env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'PYTHONUTF8': '1', 'HOME': str(work),
                   'TMPDIR': str(work), 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MALLOC_ARENA_MAX': '2'}
            with subprocess.Popen([sys.executable, '-B', '-s', '-m', 'backend.materials.convert', str(work)],
                                  cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True) as proc:
                try:
                    while proc.poll() is None:
                        check()
                        job.cancel.wait(0.15)
                finally:
                    if proc.poll() is None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                if proc.returncode:
                    message = work / 'error.txt'
                    raise StudioError(message.read_text(encoding='utf-8')[:160] if message.is_file() else
                                      '转换进程未完成，请尝试较小的素材或较短的片段。')
            check()
            result = work / ('assets.zip' if mode == 'wallpaper' else 'result' + OUTPUTS[mode])
            if not result.is_file() or not result.stat().st_size:
                raise StudioError('转换未生成文件，请检查源文件。')
            if mode == 'wallpaper':
                manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
                job.assets, job.skipped = manifest['assets'], len(manifest['skipped'])
            return result

        failure, output = '', None
        try:
            output = execute()
        except StudioError as exc:
            failure = str(exc)
        except Exception:
            failure = '处理文件失败，请确认来源可用并重试。'
        finally:
            keep = {output, *(work / a['file'] for a in job.assets)} if output else set()
            try:
                for path in work.iterdir():
                    if path not in keep and path.is_file():
                        path.unlink(missing_ok=True)
            except OSError:
                failure = '无法整理临时文件，请稍后重试。'
            with self.lock:
                job.busy, job.url, job.paired, job.source = False, '', '', ''
                if failure or job.cancel.is_set() or not output:
                    job.charge.finish('refunded')
                    shutil.rmtree(work, ignore_errors=True)
                    if job.cancel.is_set():
                        self.remove(job)
                    else:
                        job.failure = failure or '未生成可下载的文件。'
                        self.advance(job, 'error', '未完成', 0)
                else:
                    job.charge.finish('ready')
                    job.output = output
                    self.advance(job, 'ready', '文件已就绪', 100)

    def finish_read(self, job):
        with self.lock:
            job.readers -= 1
            if job.cancel.is_set():
                self.remove(job)


@router.get('/api/studio/results')
async def results(request: Request):
    studio, owner = request.app.state.studio, member(request)
    studio.prune()
    with studio.lock:
        recent = sorted((job for job in studio.jobs.values() if job.owner == owner and
                         job.status == 'ready' and not job.cancel.is_set()), key=lambda job: -job.updated)
        return {'results': [dict(job_id=job.ident, filename=job.filename,
                                 download_url=f'/api/studio/{job.ident}/file',
                                 seconds_left=max(0, int(1200 - (time.monotonic() - job.updated))))
                            for job in recent]}


@router.get('/api/studio/catalog')
async def catalog():
    from backend.materials.hoyoplay import GAMES, game_url
    from backend.materials.wutheringwaves import CONFIG_URL
    return {'wallpapers': [dict(label=name, url=game_url(key)) for key, (name, _, _) in GAMES.items()] +
                          [dict(label='鸣潮 · 国际服', url=CONFIG_URL)],
            'steam': [dict(label=label, url=f'https://store.steampowered.com/points/shop/c/avatar/cluster/{i}')
                      for i, label in enumerate(('动态头像', '头像框'))]}


@router.post('/api/studio')
async def create(request: Request):
    studio, owner = request.app.state.studio, member(request)
    try:
        body = await request.json()
        if type(body) is not dict:
            raise ValueError()
        opts = options(body)
        opts['suffix'] = ''
        mode = opts['mode']
        url, paired = body.get('url', ''), body.get('paired', '')
        if not isinstance(url, str) or not isinstance(paired, str):
            raise ValueError()
        source, size, playlist = '', 0, False
        if url:
            if mode == 'wallpaper':
                return error('请选择本地 PKG 或 TEX 文件。')
            grants = request.app.state.grants
            playlist = grants.allows(owner, 'artwork_hls', url)
            kind = 'artwork_hls' if playlist else 'media'
            if denied := require_grant(request, kind, url):
                return denied
            source = grants.source(owner, kind, url)
            if not source or (mode == 'original' and not playlist):
                return error('请从当前解析结果中选择可用素材。')
            if mode == 'pair':
                if not paired or grants.source(owner, 'media', paired) != source or playlist:
                    return error('配对照片与视频必须来自本次解析的同一作品。', 403)
            elif paired:
                return error('仅配对实况照片需要封面。')
            if identify(source) in COVERS:
                opts['sound'] = False
            title = download_filename(body.get('title'), '', fallback='公开素材')
        else:
            if mode in ('pair', 'original') or paired:
                return error('请从解析结果选择配对实况或动态素材。')
            size = body.get('size')
            limit = (128 << 20) if mode == 'wallpaper' else MAX_SOURCE
            if type(size) is not int or not 0 < size <= limit:
                return error(f'请选择不超过 {limit >> 20} MiB 的非空文件。', 413)
            name = body.get('name')
            if not isinstance(name, str) or len(name) > 512:
                raise ValueError()
            stem, _, ext = name.rpartition('.')
            opts['suffix'] = '.' + ext.lower()
            if opts['suffix'] not in ({'.pkg', '.tex'} if mode == 'wallpaper' else SUFFIXES):
                return error('不支持这个文件后缀，请检查文件类型和所选工具。')
            if opts['suffix'] in {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.apng'} and size > 48 << 20:
                return error('图片或动图不能超过 48 MiB。', 413)
            title = download_filename(stem, '', fallback='本地文件')
    except StudioError as exc:
        return error(str(exc))
    except (ValueError, RecursionError, UnicodeError, TypeError):
        return error('请检查文件信息与转换参数。')
    studio.prune()
    with studio.lock:
        jobs = list(studio.jobs.values())
        mine = [j for j in jobs if j.owner == owner]
        if any(j.busy or j.status == 'uploading' for j in mine):
            return error('当前账号已有任务在处理，请等它完成或取消。', 409)
        if len(jobs) >= 12 or sum(j.busy or j.status == 'uploading' for j in jobs) >= 3:
            return error('服务器转换队列已满，请稍后重试。', 429)
        for job in sorted(mine, key=lambda j: j.updated)[:-2]:
            studio.remove(job)
        try:
            if shutil.disk_usage(studio.spool).free < FREE:
                return error('服务器剩余空间不足，请联系管理员。', 507)
            directory = Path(tempfile.mkdtemp(prefix='studio-', dir=studio.spool))
            job = Job(owner, directory, title, opts, size, source, url, playlist, paired)
            studio.jobs[job.ident] = job
            if url:
                return studio.start(request, job)
            return JSONResponse(job.public(), status_code=201)
        except OSError:
            return error('暂时无法创建临时目录。', 507)


@router.post('/api/studio/{ident}/chunk')
async def chunk(ident: str, request: Request, offset: int):
    studio, owner = request.app.state.studio, member(request)
    size = int(request.headers.get('content-length', '0'))
    with studio.lock:
        job = studio.find(owner, ident)
        if not job:
            return missing()
        if job.busy or job.status != 'uploading' or offset != job.offset:
            return error('上传位置不一致，请重新选择文件。', 409)
        if not 0 < size <= min(CHUNK, job.expected - job.offset) or request.headers.get('content-type') != 'application/octet-stream':
            return error('文件分块大小或类型无效。', 413)
        job.busy = True
    try:
        data = await asyncio.wait_for(request.body(), timeout=60)
        if len(data) != size:
            return error('本次上传不完整。')
        if shutil.disk_usage(job.directory).free < FREE:
            return error('服务器临时空间不足。', 507)
        with (job.directory / 'input').open('ab') as out:
            out.write(data)
        job.offset += size
        studio.advance(job, 'uploading', '正在上传', 100 * job.offset / job.expected)
        return {'offset': job.offset}
    except (OSError, TimeoutError):
        job.cancel.set()
        return error('保存上传文件失败，请检查网络和服务器空间。', 503)
    finally:
        with studio.lock:
            job.busy = False
            if job.cancel.is_set():
                studio.remove(job)


@router.post('/api/studio/{ident}/start')
async def start(ident: str, request: Request):
    studio = request.app.state.studio
    with studio.lock:
        job = studio.find(member(request), ident)
        if not job:
            return missing()
        if job.busy or job.status != 'uploading' or job.offset != job.expected:
            return error('请等待文件完整上传。', 409)
        return studio.start(request, job)


@router.get('/api/studio/{ident}')
async def status(ident: str, request: Request):
    studio = request.app.state.studio
    with studio.lock:
        job = studio.find(member(request), ident)
        return job.public() if job else missing()


@router.post('/api/studio/{ident}/cancel')
async def cancel(ident: str, request: Request):
    studio = request.app.state.studio
    with studio.lock:
        job = studio.find(member(request), ident)
        if job:
            studio.remove(job)
        return {'success': True}


@router.get('/api/studio/{ident}/file')
@router.get('/api/studio/{ident}/assets/{index}/file')
async def file(ident: str, request: Request, index: int | None = None):
    studio = request.app.state.studio
    with studio.lock:
        job = studio.find(member(request), ident)
        if not job or job.status != 'ready' or job.readers >= 3:
            return missing()
        target, name = job.output, job.filename
        if index is not None:
            if not 0 <= index < len(job.assets):
                return missing()
            target = job.directory / job.assets[index]['file']
            name = job.assets[index]['name']
        job.readers += 1
        return FileResponse(target, headers={'Content-Disposition': attachment_header(name)},
                            background=BackgroundTask(studio.finish_read, job))
