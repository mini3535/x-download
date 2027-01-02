"""Durable, self-hosted live rooms, recording library and independent outputs."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import mimetypes
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import FileResponse, JSONResponse, Response

from backend import live_api
from backend.ffmpeg import ffmpeg_path
from backend.live_media import local_input_format
from backend.live_rooms import RoomUnavailable, prepare_formats
from backend.paths import DATA_ROOT
from backend.sharing import member, shared, valid_live_source

class WorkspaceRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def wrapped(request):
            try:
                return await handler(request)
            except HTTPException as exc:
                return JSONResponse({'success': False, 'error': str(exc.detail)}, status_code=exc.status_code)
            except RequestValidationError:
                return JSONResponse({'success': False, 'error': '请求参数无效。'}, status_code=422)
        return wrapped


router = APIRouter(tags=['直播工作台'], route_class=WorkspaceRoute)
PLAY_PATH = re.compile(r'^/api/live/play/([a-f0-9]{32})/([A-Za-z0-9_-]{43})/([A-Za-z0-9_.-]+)$')
_ID = re.compile(r'^[a-f0-9]{32}$')
UPLOAD_CHUNK = 4 * 1024 ** 2
UPLOAD_PATH = re.compile(r'^/api/live/uploads/[a-f0-9]{32}/chunk$')
MEDIA_SUFFIXES = {'.mp4', '.mkv', '.mov', '.webm', '.flv', '.ts', '.m4v', '.avi', '.mp3', '.m4a'}


def state_root() -> Path:
    if value := os.getenv('XDOWNLOAD_LIVE_STATE'):
        return Path(value).expanduser().resolve()
    if shared():
        from backend.accounts import state_path
        return state_path() / 'live-workspace'
    return DATA_ROOT / 'live-data'


def clean_error(error) -> str:
    text = re.sub(r'(?:https?|rtmps?|wss?|rtsp)://[^\s\]"<>]+', '[媒体地址]', str(error))
    text = re.sub(r'(?i)\bauthorization\s*[=:]\s*[^\r\n]*', 'Authorization=***', text)
    text = re.sub(r'(?i)(password|pass|token|key|authorization)\s*[=:]\s*[^\s,;]+', r'\1=***', text)
    return text[:500] or '操作未完成，请查看服务状态后重试。'


def masked_url(url: str) -> str:
    try:
        p = urlsplit(url)
        return f'{p.scheme}://{p.hostname or ""}' + (f':{p.port}' if p.port else '') + '/***'
    except ValueError:
        return '***'


def number(value, name: str, default=0) -> float:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f'{name}须为非负数。')
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f'{name}须为非负数。') from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError(f'{name}须为非负数。')
    return value


def boolean(body: dict, key: str, default=False) -> bool:
    value = body.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f'{key}须为开关值。')
    return value


def validate_target(value: str, shared_mode: bool) -> str:
    if not isinstance(value, str) or len(value) > 8192 or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('请填写完整的 RTMP 或 RTMPS 推流地址。')
    try:
        p = urlsplit(value)
        if p.scheme not in {'rtmp', 'rtmps'} or not p.hostname or not p.path.strip('/') or p.fragment:
            raise ValueError
        port = p.port or (443 if p.scheme == 'rtmps' else 1935)
    except ValueError as exc:
        raise ValueError('请填写包含串流密钥的 RTMP 或 RTMPS 地址。') from exc
    hosts = {s.strip().lower() for s in os.getenv('XDOWNLOAD_LIVE_RELAY_HOSTS', '').split(',') if s.strip()}
    try:
        addresses = {ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError('转推目标域名无法解析。') from exc
    if not addresses or any(a.is_multicast or a.is_unspecified or a.is_link_local for a in addresses):
        raise ValueError('转推目标地址不可用。')
    if shared_mode and p.hostname.lower() not in hosts and any(not a.is_global for a in addresses):
        raise ValueError('内网转推目的端须由管理员在自有服务器上配置。')
    return value


class _Reader:
    def __init__(self, reader, session):
        self.reader, self.session = reader, session
        self._closed = False
        self._lock = threading.Lock()

    def read(self, size=-1):
        return self.reader.read(size)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self.reader.close()
        finally:
            live_api._close_streamlink_session(self.session)


class LiveWorkspace:
    def __init__(self, root: Path, *, shared_mode=None, resolver=None, opener=None, capture_factory=None, push_factory=None):
        from backend.live_store import LiveStore
        from backend.live_media import CaptureJob, PushJob
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store = LiveStore(self.root)
        self.shared_mode = shared() if shared_mode is None else shared_mode
        self.resolver = resolver or live_api.resolve_live
        self.opener = opener or self._open_source
        self.capture_factory = capture_factory or CaptureJob
        self.push_factory = push_factory or PushJob
        self.lock = threading.RLock()
        self.ingest_lock = threading.Lock()
        self.rooms: dict[str, dict] = {}
        self.pushes: dict[str, dict] = {}
        self.stopping = threading.Event()
        self.archives = queue.Queue()
        self.archive_thread = None
        self.maintenance_thread = None
        self.ingest = None
        self.ingest_auth = secrets.token_urlsafe(32)
        self.started = False
        self._owner_check = None
        for name in ('streams', 'spool', 'library', 'uploads'):
            (self.root / name).mkdir(mode=0o700, exist_ok=True)

    def start(self, *, owner_check=None, auth_origin=None):
        if self.started:
            return
        self.started = True
        self._owner_check = owner_check
        from backend.live_ingest import IngestService
        origin = auth_origin or os.getenv('XDOWNLOAD_LIVE_AUTH_ORIGIN') or f'http://127.0.0.1:{os.getenv("XDOWNLOAD_PORT", "18111")}'
        self.ingest = IngestService(self.root / 'ingest', f'{origin}/api/live/ingest/auth?key={self.ingest_auth}')
        self.ingest.start()
        self.archive_thread = threading.Thread(target=self._archive_loop, daemon=True, name='live-archive')
        self.archive_thread.start()
        self._recover_archives()
        self.maintenance_thread = threading.Thread(target=self._maintenance, daemon=True, name='live-maintenance')
        self.maintenance_thread.start()
        for push in self.store.list('pushes'):
            if push.get('status') in {'running', 'starting', 'reconnecting'}:
                self.store.save('pushes', {**push, 'status': 'interrupted', 'error': '服务已重启，请确认后重新推流。'}, push['owner'])
        for room in self.store.list('rooms'):
            if room.get('monitor_enabled') and self._owner_allowed(room['owner']):
                self._ensure_room(room)

    def _owner_allowed(self, owner):
        return not owner or self._owner_check is None or self._owner_check(owner)

    def stop(self):
        self.stopping.set()
        with self.lock:
            rooms, pushes = list(self.rooms.values()), list(self.pushes.values())
        for runtime in rooms:
            runtime['stop'].set()
            runtime['wake'].set()
        jobs = []
        for runtime in rooms:
            if runtime.get('capture'):
                jobs.append(runtime['capture'])
            jobs.extend(v['job'] for v in list(runtime.get('relays', {}).values()) if v.get('job'))
        for value in pushes:
            value['stop'].set()
            if value.get('job'):
                jobs.append(value['job'])
        self._stop_jobs(jobs)
        deadline = time.monotonic() + 15
        for runtime in rooms + pushes:
            thread = runtime.get('thread')
            if thread and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
        self.archives.put(None)
        if self.archive_thread:
            self.archive_thread.join(timeout=30)
        if self.maintenance_thread:
            self.maintenance_thread.join(timeout=5)
        with self.ingest_lock:
            if self.ingest:
                self.ingest.stop()

    def _maintenance(self):
        while not self.stopping.wait(60):
            try:
                self.expire_library()
                owners = {r['owner'] for kind in ('rooms', 'pushes') for r in self.store.list(kind)}
                disabled = {owner for owner in owners if not self._owner_allowed(owner)}
                self.prune_owners(disabled)
                with self.ingest_lock:
                    if not self.stopping.is_set() and self.ingest and self.ingest.status().get('available') and not self.ingest.status().get('running'):
                        self.ingest.start()
            except Exception:
                # Recording and push errors are attached to their own jobs; a
                # housekeeping failure must not terminate media workers.
                continue

    def prune_owners(self, disabled):
        for room in self.store.list('rooms'):
            if room['owner'] in disabled:
                self._halt_room(room['id'])
        for item in self.store.list('pushes'):
            if item['owner'] in disabled:
                self.stop_push(item['owner'], item['id'])

    def _room(self, owner, room_id):
        value = self.store.get('rooms', room_id, owner)
        if value is None:
            raise LookupError('未找到直播间。')
        return value

    def _targets(self, values, previous=None):
        if not isinstance(values, list):
            raise ValueError('转推目标须为列表。')
        old = {item['id']: item for item in previous or []}
        result, seen = [], set()
        for item in values:
            if not isinstance(item, dict):
                raise ValueError('请检查转推目标配置。')
            target_id = item.get('id') or uuid.uuid4().hex
            if not isinstance(target_id, str) or not _ID.fullmatch(target_id) or target_id in seen:
                raise ValueError('转推目标编号重复或无效。')
            seen.add(target_id)
            saved = old.get(target_id, {})
            url = item.get('url') or saved.get('url')
            if isinstance(url, str) and url.endswith('/***'):
                url = saved.get('url')
            url = validate_target(url, self.shared_mode)
            name = item.get('name') or saved.get('name') or f'目标 {len(result) + 1}'
            if not isinstance(name, str) or len(name) > 200:
                raise ValueError('转推目标名称过长。')
            result.append({'id': target_id, 'name': name, 'url': url, 'enabled': saved.get('enabled', False)})
        return result

    def save_room(self, owner: int, body: dict, room_id=None):
        previous = self._room(owner, room_id) if room_id else {}
        kind = previous.get('source_kind') or body.get('source_kind', 'platform')
        if kind not in {'platform', 'obs'}:
            raise ValueError('请选择平台直播间或 OBS 输入。')
        source = body.get('source', previous.get('source', ''))
        if kind == 'platform':
            if not isinstance(source, str) or not source.strip():
                raise ValueError('请填写直播间链接或分享文案。')
            source = live_api._room_url(source)
            if self.shared_mode and not valid_live_source(source):
                raise ValueError('请使用本站支持的公开平台直播间链接。')
        else:
            source = ''
        name = body.get('name', previous.get('name', '')) or ('OBS 输入' if kind == 'obs' else live_api._platform_name(source))
        quality = body.get('quality', previous.get('quality', 'best'))
        if not isinstance(name, str) or len(name) > 200 or not isinstance(quality, str) or len(quality) > 200:
            raise ValueError('请检查直播间名称和画质。')
        document = {**previous, 'source': source, 'source_kind': kind, 'name': name.strip(), 'quality': quality,
                    'segment_seconds': number(body.get('segment_seconds', previous.get('segment_seconds', 0)), '分段时长'),
                    'retention_days': number(body.get('retention_days', previous.get('retention_days', 0)), '保留天数'),
                    'record_enabled': boolean(body, 'record_enabled', previous.get('record_enabled', False)),
                    'monitor_enabled': boolean(body, 'monitor_enabled', previous.get('monitor_enabled', False)),
                    'transcode': boolean(body, 'transcode', previous.get('transcode', False)),
                    'play_token': previous.get('play_token') or secrets.token_urlsafe(32),
                    'publish_token': previous.get('publish_token') or secrets.token_urlsafe(32)}
        if 'targets' in body or not previous:
            document['targets'] = self._targets(body.get('targets', []), previous.get('targets'))
        if previous:
            document = {key: value for key, value in document.items() if key == 'id' or key in body}
        document = self.store.save('rooms', document, owner)
        if document['monitor_enabled']:
            self._ensure_room(document)
            if previous and any(previous.get(k) != document.get(k) for k in ('source', 'quality', 'record_enabled', 'segment_seconds', 'transcode')):
                self._restart_room(document['id'])
        else:
            self._halt_room(document['id'])
        return self.public_room(document)

    def _ensure_room(self, room):
        with self.lock:
            existing = self.rooms.get(room['id'])
            if existing and existing['thread'].is_alive():
                if not existing['stop'].is_set():
                    existing['wake'].set()
                elif not existing.get('replacement'):
                    existing['replacement'] = True
                    def replace():
                        existing['thread'].join()
                        current = self.store.get('rooms', room['id'], room['owner'])
                        if current and current.get('monitor_enabled') and self._owner_allowed(room['owner']):
                            self._ensure_room(current)
                    threading.Thread(target=replace, daemon=True, name='live-restart').start()
                return
            if self.stopping.is_set():
                return
            runtime = {'stop': threading.Event(), 'wake': threading.Event(), 'restart': threading.Event(),
                       'status': 'waiting', 'error': '', 'detail': {}, 'capture': None, 'relays': {}, 'next_check': 0}
            runtime['thread'] = threading.Thread(target=self._monitor, args=(room['owner'], room['id'], runtime), daemon=True, name='live-' + room['id'][:8])
            self.rooms[room['id']] = runtime
            runtime['thread'].start()

    def _restart_room(self, room_id):
        with self.lock:
            runtime = self.rooms.get(room_id)
        if runtime:
            runtime['restart'].set()
            runtime['wake'].set()

    def _halt_room(self, room_id):
        with self.lock:
            runtime = self.rooms.get(room_id)
        if runtime:
            runtime['stop'].set()
            runtime['wake'].set()
            self._stop_media(runtime)
            if runtime['thread'] is not threading.current_thread():
                runtime['thread'].join(timeout=15)

    def set_monitor(self, owner, room_id, enabled):
        room = self._room(owner, room_id)
        room = self.store.save('rooms', {'id': room_id, 'monitor_enabled': enabled}, owner)
        if enabled:
            self._ensure_room(room)
        else:
            self._halt_room(room_id)
        return self.public_room(room)

    def set_record(self, owner, room_id, enabled):
        room = self._room(owner, room_id)
        changed = room.get('record_enabled') != enabled
        changes = {'id': room_id, 'record_enabled': enabled}
        if enabled:
            changes['monitor_enabled'] = True
        room = self.store.save('rooms', changes, owner)
        if room['monitor_enabled']:
            self._ensure_room(room)
        if changed:
            self._restart_room(room_id)
        return self.public_room(room)

    def set_targets(self, owner, room_id, targets):
        with self.lock:
            room = self._room(owner, room_id)
            room = self.store.save('rooms', {'id': room_id, 'targets': self._targets(targets, room.get('targets'))}, owner)
            runtime = self.rooms.get(room_id)
            if runtime:
                runtime['wake'].set()
        return self.public_room(room)

    def upsert_target(self, owner, room_id, body):
        with self.lock:
            room = self._room(owner, room_id)
            targets = room.get('targets', [])
            target = self._targets([body], targets)[0]
            if body.get('id') and not any(t['id'] == body['id'] for t in targets):
                raise LookupError('未找到转推目标。')
            targets = [target if t['id'] == target['id'] else t for t in targets]
            if not body.get('id'):
                targets.append(target)
            room = self.store.save('rooms', {'id': room_id, 'targets': targets}, owner)
            if runtime := self.rooms.get(room_id):
                runtime['wake'].set()
        return self.public_room(room)

    def delete_target(self, owner, room_id, target_id):
        with self.lock:
            room = self._room(owner, room_id)
            targets = room.get('targets', [])
            if not any(t['id'] == target_id for t in targets):
                raise LookupError('未找到转推目标。')
            room = self.store.save('rooms', {'id': room_id, 'targets': [t for t in targets if t['id'] != target_id]}, owner)
            if runtime := self.rooms.get(room_id):
                runtime['wake'].set()
        return self.public_room(room)

    def set_relay(self, owner, room_id, enabled, target_id=None):
        with self.lock:
            room = self._room(owner, room_id)
            targets = room.get('targets', [])
            chosen = [t for t in targets if target_id is None or t['id'] == target_id]
            if not chosen:
                raise ValueError('请先配置转推目标。')
            for target in chosen:
                target['enabled'] = enabled
            changes = {'id': room_id, 'targets': targets}
            if enabled:
                changes['monitor_enabled'] = True
            room = self.store.save('rooms', changes, owner)
        if room['monitor_enabled']:
            self._ensure_room(room)
        return self.public_room(room)

    def delete_room(self, owner, room_id):
        self._room(owner, room_id)
        self._halt_room(room_id)
        self.store.delete('rooms', room_id, owner)
        with self.lock:
            self.rooms.pop(room_id, None)
        shutil.rmtree(self.root / 'streams' / room_id, ignore_errors=True)
        return {'deleted': True}

    def _resolve(self, room):
        if room['source_kind'] == 'obs':
            if not self.ingest or not self.ingest.status().get('running'):
                raise RoomUnavailable('自托管媒体服务尚未运行，请先安装并启用 MediaMTX。', 'offline')
            source = self.ingest.read_source(room['id'])
            return {'source': '', 'platform': 'OBS', 'title': room['name'], 'is_live': None,
                    'formats': [{'url': source['url'], 'http_headers': source['http_headers'], 'protocol': 'hls',
                                 'stream_name': 'best', 'display_label': 'OBS 输入', 'recordable': True, 'internal_ingest': True}]}
        detail = self.resolver(room['source'])
        if detail.get('is_live') is False:
            raise RoomUnavailable('当前未开播，等待下一次检查。', 'offline')
        prepare_formats(detail, True)
        if not detail.get('formats'):
            raise RoomUnavailable('没有取得可用直播流。', 'offline')
        return detail

    def refresh(self, owner, room_id):
        room = self._room(owner, room_id)
        detail = self._resolve(room)
        with self.lock:
            runtime = self.rooms.get(room_id)
            if runtime:
                runtime['detail'] = detail
                runtime['wake'].set()
        result = self.public_room(room)
        result['detail'] = self._public_detail(detail, room['source_kind'])
        return result

    def _select(self, room, detail):
        items = list(detail.get('formats') or [])
        preferred = room.get('quality', 'best')
        for item in items:
            if preferred != 'best' and preferred in {item.get('stream_name'), item.get('display_label'), item.get('quality')}:
                return item
        def rank(item):
            try:
                return float(item.get('rank') or item.get('height') or 0)
            except (ValueError, TypeError):
                return 0
        return max(items, key=lambda item: (item.get('recommended', False), rank(item)))

    def _open_source(self, room, detail, selected):
        session = live_api._new_streamlink_session()
        try:
            if selected.get('internal_ingest'):
                from streamlink.stream.hls import HLSStream
                # Loopback ingest is our own service. Environment proxies and
                # platform cookies must never affect or receive this traffic.
                session.http.trust_env = False
                session.http.proxies.clear()
                session.http.cookies.clear()
                variants = HLSStream.parse_variant_playlist(session, selected['url'], headers=selected['http_headers'])
                stream = max(variants.values(), key=lambda s: getattr(s, 'height', 0) or 0) if variants else HLSStream(session, selected['url'], headers=selected['http_headers'])
            else:
                stream = live_api._record_stream(session, {'source': room['source'], 'selected': selected, 'stream_name': selected.get('stream_name', 'best')})
            return _Reader(stream.open(), session)
        except Exception:
            live_api._close_streamlink_session(session)
            raise

    def _monitor(self, owner, room_id, runtime):
        failures = 0
        try:
            while not runtime['stop'].is_set() and not self.stopping.is_set():
                room = self.store.get('rooms', room_id, owner)
                if not room or not room.get('monitor_enabled') or not self._owner_allowed(owner):
                    break
                runtime['restart'].clear()
                runtime.update(status='connecting', error='', next_check=0)
                try:
                    detail = self._resolve(room)
                    if runtime['stop'].is_set() or self.stopping.is_set():
                        break
                    selected = self._select(room, detail)
                    runtime['detail'] = detail
                    session_id = uuid.uuid4().hex
                    record_dir = self.root / 'spool' / room_id / session_id if room.get('record_enabled') else None
                    if record_dir:
                        record_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                        context = {'owner': owner, 'room_id': room_id, 'room_name': room['name'], 'session_id': session_id,
                                   'title': detail.get('title') or room['name'], 'started_at': time.time()}
                        (record_dir / 'context.json').write_text(json.dumps(context, ensure_ascii=False), encoding='utf-8')
                    else:
                        context = {}
                    capture = self.capture_factory(lambda r=room, d=detail, s=selected: self.opener(r, d, s), self.root / 'streams' / room_id,
                                                   record_dir=record_dir, segment_seconds=room['segment_seconds'],
                                                   on_segment=lambda path, meta, ctx=context: self._queue_archive(path, meta, ctx), transcode=room.get('transcode', False))
                    runtime['capture'] = capture
                    capture.start()
                    start = time.monotonic()
                    while capture.alive and not runtime['stop'].is_set() and not self.stopping.is_set() and not runtime['restart'].is_set():
                        current = self.store.get('rooms', room_id, owner)
                        if not current or not current.get('monitor_enabled') or not self._owner_allowed(owner):
                            runtime['stop'].set()
                            break
                        snap = capture.snapshot()
                        runtime['status'] = 'live' if snap.get('status') == 'running' and Path(capture.playlist).is_file() and snap.get('seconds', 0) > 0 else 'connecting'
                        if snap.get('status') == 'running':
                            failures = 0
                        self._sync_relays(current, runtime, Path(capture.playlist))
                        runtime['wake'].wait(0.5)
                        runtime['wake'].clear()
                    capture.stop()
                    snapshot = capture.snapshot()
                    runtime['last_capture'] = snapshot
                    if not runtime['stop'].is_set() and not runtime['restart'].is_set():
                        raise RuntimeError(snapshot.get('error') or ('直播源连接中断，正在重新解析。' if time.monotonic() - start > 2 else '尚未收到直播媒体，稍后重新检查。'))
                except Exception as exc:
                    failures += 1
                    runtime['status'] = 'offline' if isinstance(exc, RoomUnavailable) and exc.code == 'offline' else 'error'
                    runtime['error'] = clean_error(exc)
                finally:
                    self._stop_media(runtime)
                if runtime['restart'].is_set():
                    continue
                if runtime['stop'].is_set() or self.stopping.is_set():
                    break
                delay = min(60, 3 * 2 ** min(failures, 4))
                runtime['next_check'] = time.time() + delay
                runtime['wake'].wait(delay)
                runtime['wake'].clear()
        finally:
            self._stop_media(runtime)
            runtime.update(status='stopped', next_check=0)

    def _stop_media(self, runtime):
        capture = runtime.get('capture')
        with self.lock:
            values = list(runtime.get('relays', {}).values())
        self._stop_jobs(([capture] if capture else []) + [value['job'] for value in values if value.get('job')])
        if capture:
            runtime['last_capture'] = capture.snapshot()
            if runtime.get('capture') is capture:
                runtime['capture'] = None

    @staticmethod
    def _stop_jobs(jobs):
        # A failed output must not delay stopping every other output. There is
        # no fixed room/target count hidden in a shutdown executor.
        def stop(job):
            with contextlib.suppress(Exception):
                job.stop()
        threads = [threading.Thread(target=stop, args=(job,), daemon=True, name='live-stop') for job in jobs]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 12
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))

    def _sync_relays(self, room, runtime, playlist):
        wanted = {t['id']: t for t in room.get('targets', []) if t.get('enabled')}
        relays = runtime['relays']
        for key, value in list(relays.items()):
            if key not in wanted or wanted[key]['url'] != value.get('target_url'):
                if value.get('job'):
                    value['job'].stop()
                relays.pop(key, None)
        if not playlist.is_file():
            return
        for key, target in wanted.items():
            value = relays.setdefault(key, {'attempts': 0, 'retry_at': 0, 'name': target['name'], 'target_url': target['url']})
            job = value.get('job')
            if job and job.alive:
                if job.snapshot().get('status') == 'running':
                    value['attempts'] = 0
                continue
            if time.time() < value['retry_at']:
                continue
            try:
                validate_target(target['url'], self.shared_mode)
                job = self.push_factory(playlist, target['url'], transcode=room.get('transcode', False), realtime=False)
                value['job'] = job
                job.start()
                value.pop('error', None)
            except Exception as exc:
                value['error'] = clean_error(exc)
            value['attempts'] += 1
            value['retry_at'] = time.time() + min(60, 2 ** min(value['attempts'], 6))

    def _queue_archive(self, path, metadata, context):
        path = Path(path)
        if (not isinstance(context, dict) or not isinstance(context.get('owner'), int) or isinstance(context.get('owner'), bool)
                or context['owner'] < 0 or any(not isinstance(context.get(k), str) or not _ID.fullmatch(context[k]) for k in ('room_id', 'session_id'))
                or not path.resolve().is_relative_to(self.root / 'spool') or not path.is_file() or path.stat().st_size == 0):
            return
        replay_id = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:32]
        if self.store.get('replays', replay_id):
            return
        document = {**context, 'id': replay_id, 'path': str(path.resolve()), 'status': 'archiving', 'error': '',
                    'duration': number(metadata.get('duration', 0), '时长'), 'bytes': path.stat().st_size}
        self.store.save('replays', document, context['owner'])
        self.archives.put(replay_id)

    def _recover_archives(self):
        for path in (self.root / 'spool').glob('*/*/context.json'):
            try:
                context = json.loads(path.read_text(encoding='utf-8'))
                for media in path.parent.glob('*.mkv'):
                    self._queue_archive(media, {}, context)
            except (ValueError, OSError, KeyError, TypeError):
                continue
        for record in self.store.list('replays'):
            if record.get('status') == 'archiving':
                self.archives.put(record['id'])

    def _archive_loop(self):
        while True:
            record_id = self.archives.get()
            try:
                if record_id is None:
                    return
                self._archive(record_id)
            finally:
                self.archives.task_done()

    def _archive(self, record_id):
        record = self.store.get('replays', record_id)
        if not record or record.get('status') != 'archiving':
            return
        owner = record['owner']
        try:
            raw = record['path']
            if not Path(raw).is_file() and record.get('original_path'):
                raw = record['original_path']
            folder = self.root / 'library' / str(owner) / record['room_id'] / record['session_id']
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = folder / (record_id + '.mkv')
            recovered_mp4 = folder / (record_id + '.mp4')
            source = self._safe_file(raw if Path(raw).is_file() else recovered_mp4)
            if source == recovered_mp4:
                duration = self._probe_media(source)
                self.store.save('replays', {**record, 'path': str(source), 'filename': source.name, 'bytes': source.stat().st_size,
                                          'duration': duration, 'status': 'ready', 'error': '', 'archived_at': time.time()}, owner)
                return
            if source != target:
                record = self.store.save('replays', {**record, 'original_path': str(source), 'path': str(target)}, owner)
                shutil.move(str(source), target)
            final = target
            binary = ffmpeg_path()
            if binary:
                mp4 = folder / (record_id + '.mp4')
                partial = folder / (record_id + '.partial.mp4')
                command = [binary, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                           '-f', local_input_format(target), '-protocol_whitelist', 'file,pipe', '-i', str(target),
                           '-map', '0:v?', '-map', '0:a?', '-c', 'copy', '-movflags', '+faststart', str(partial)]
                result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=max(300, target.stat().st_size / (1024 ** 2)))
                if result.returncode == 0 and partial.is_file() and partial.stat().st_size:
                    partial.replace(mp4)
                    final = mp4
                    target.unlink(missing_ok=True)
                else:
                    partial.unlink(missing_ok=True)
            duration = self._probe_media(final) or record.get('duration') or 0
            self.store.save('replays', {**record, 'path': str(final), 'filename': final.name, 'bytes': final.stat().st_size,
                                      'duration': duration, 'status': 'ready', 'error': '', 'archived_at': time.time()}, owner)
        except Exception as exc:
            self.store.save('replays', {**record, 'status': 'error', 'error': clean_error(exc)}, owner)

    def _safe_file(self, value):
        path = Path(value).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError('录播文件不存在。')
        return path

    @staticmethod
    def _probe_media(path):
        binary = ffmpeg_path()
        if not binary:
            raise ValueError('请安装 FFmpeg 后重试媒体校验。')
        result = subprocess.run([binary, '-hide_banner', '-nostdin', '-f', local_input_format(Path(path)),
                                 '-protocol_whitelist', 'file,pipe', '-i', str(path), '-map', '0:v:0?', '-map', '0:a:0?',
                                 '-t', '0.15', '-f', 'null', '-'], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
        if result.returncode or b'Output file is empty' in result.stderr or not re.search(rb'Stream #.*(?:Video|Audio):', result.stderr):
            raise ValueError('文件未通过媒体解码校验，请检查输入源或重新上传。')
        found = re.search(rb'Duration: (\d+):(\d+):([0-9.]+)', result.stderr)
        return int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3]) if found else 0

    def start_upload(self, owner, body):
        name = body.get('name')
        if not isinstance(name, str) or len(name) > 500 or any(ord(c) < 32 for c in name):
            raise ValueError('请选择有效的本机媒体文件。')
        name = name.replace('\\', '/').rsplit('/', 1)[-1]
        suffix = Path(name).suffix.lower()
        if suffix not in MEDIA_SUFFIXES:
            raise ValueError('请选择支持的视频或音频文件。')
        size = body.get('size')
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError('文件大小须为正整数。')
        if size > shutil.disk_usage(self.root).free:
            raise ValueError('服务器可用磁盘空间不足，请清理空间或选择其他存储目录。')
        upload_id = uuid.uuid4().hex
        folder = self.root / 'uploads' / str(owner)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / (upload_id + suffix)
        with path.open('xb'):
            pass
        self.store.save('replays', {'id': upload_id, 'room_id': 'uploaded', 'room_name': '本机上传', 'session_id': upload_id,
                                   'title': name, 'filename': name, 'path': str(path), 'status': 'uploading', 'bytes': 0,
                                   'expected_bytes': size, 'duration': 0, 'error': ''}, owner)
        return {'upload_id': upload_id, 'offset': 0, 'chunk_url': f'/api/live/uploads/{upload_id}/chunk',
                'complete_url': f'/api/live/uploads/{upload_id}/complete'}

    def upload_status(self, owner, upload_id):
        record = self.store.get('replays', upload_id, owner)
        if not record or record.get('room_id') != 'uploaded':
            raise LookupError('未找到上传任务。')
        path = self._safe_file(record['path'])
        return {'upload_id': upload_id, 'offset': path.stat().st_size, 'bytes': path.stat().st_size, 'status': record['status']}

    def upload_chunk(self, owner, upload_id, offset, data):
        if not data or len(data) > UPLOAD_CHUNK:
            raise ValueError('请分块上传媒体文件，每块不超过 4 MiB。')
        with self.lock:
            record = self.store.get('replays', upload_id, owner)
            if not record or record.get('room_id') != 'uploaded':
                raise LookupError('未找到上传任务。')
            if record.get('status') != 'uploading':
                raise ValueError('上传任务已结束。')
            path = self._safe_file(record['path'])
            if offset != path.stat().st_size:
                raise ValueError('上传位置不一致，请获取当前进度后重试。')
            if offset + len(data) > record['expected_bytes']:
                raise ValueError('上传内容超过声明的文件大小。')
            with path.open('ab') as output:
                output.write(data)
            self.store.save('replays', {'id': upload_id, 'bytes': offset + len(data)}, owner)
        return {'upload_id': upload_id, 'offset': offset + len(data), 'bytes': offset + len(data)}

    def complete_upload(self, owner, upload_id):
        with self.lock:
            record = self.store.get('replays', upload_id, owner)
            if not record or record.get('room_id') != 'uploaded':
                raise LookupError('未找到上传任务。')
            if record.get('status') == 'ready':
                return self.public_replay(record)
            path = self._safe_file(record['path'])
            if path.stat().st_size != record.get('expected_bytes'):
                raise ValueError('文件尚未上传完整，请继续上传。')
            self.store.save('replays', {'id': upload_id, 'status': 'validating'}, owner)
        try:
            duration = self._probe_media(path)
            with self.lock:
                if not self.store.get('replays', upload_id, owner):
                    raise LookupError('上传任务已取消。')
                record = self.store.save('replays', {'id': upload_id, 'status': 'ready', 'duration': duration, 'error': ''}, owner)
        except Exception as exc:
            with self.lock:
                if self.store.get('replays', upload_id, owner):
                    self.store.save('replays', {'id': upload_id, 'status': 'upload_error', 'error': clean_error(exc)}, owner)
            raise
        return self.public_replay(record)

    def replay_file(self, owner, record_id):
        record = self.store.get('replays', record_id, owner)
        if not record:
            raise LookupError('未找到录播文件。')
        if record.get('status') != 'ready':
            raise ValueError('录播文件尚未归档完成。')
        return self._safe_file(record['path']), record

    def delete_replay(self, owner, record_id):
        with self.lock:
            return self._delete_replay(owner, record_id)

    def _delete_replay(self, owner, record_id):
        record = self.store.get('replays', record_id, owner)
        if not record:
            raise LookupError('未找到录播文件。')
        if record.get('status') in {'archiving', 'validating'}:
            raise ValueError('文件正在归档，请完成后再删除。')
        for push in self.store.list('pushes', owner):
            if push.get('replay_id') == record_id:
                self.stop_push(owner, push['id'])
        with contextlib.suppress(ValueError, FileNotFoundError):
            self._safe_file(record['path']).unlink(missing_ok=True)
        self.store.delete('replays', record_id, owner)
        return {'deleted': True}

    def expire_library(self):
        rooms = {r['id']: r for r in self.store.list('rooms')}
        for replay in self.store.list('replays'):
            days = rooms.get(replay.get('room_id'), {}).get('retention_days', 0)
            if days and replay.get('status') == 'ready' and replay['created_at'] < time.time() - days * 86400:
                self.delete_replay(replay['owner'], replay['id'])

    def retry_archive(self, owner, replay_id):
        replay = self.store.get('replays', replay_id, owner)
        if not replay:
            raise LookupError('未找到录播文件。')
        if replay.get('status') != 'error':
            raise ValueError('只有归档失败的文件需要重试。')
        if not Path(replay['path']).is_file() and replay.get('original_path'):
            replay['path'] = replay['original_path']
        replay = self.store.save('replays', {**replay, 'status': 'archiving', 'error': ''}, owner)
        self.archives.put(replay_id)
        return self.public_replay(replay)

    def start_pushes(self, owner, body, replay_id=None):
        replay_id = replay_id or body.get('replay_id')
        if replay_id:
            path, replay = self.replay_file(owner, replay_id)
            source_name = replay.get('title') or replay.get('room_name') or path.name
        else:
            if self.shared_mode:
                raise ValueError('网页版请从录播库选择推流文件。')
            raw = body.get('local_path')
            if not isinstance(raw, str) or not raw:
                raise ValueError('请选择录播文件或填写本机媒体文件路径。')
            path = Path(raw).expanduser().resolve()
            if not path.is_file() or path.suffix.lower() not in MEDIA_SUFFIXES:
                raise ValueError('请选择本机可读取的视频或音频文件。')
            source_name = path.name
        targets = self._targets(body.get('targets', []))
        if not targets:
            raise ValueError('请至少填写一个推流目标。')
        loop = boolean(body, 'loop')
        transcode = boolean(body, 'transcode')
        results = []
        for target in targets:
            record = self.store.save('pushes', {'name': target['name'], 'url': target['url'], 'source': str(path),
                                               'source_name': source_name, 'replay_id': replay_id, 'loop': loop, 'transcode': transcode,
                                               'status': 'starting', 'error': ''}, owner)
            runtime = {'stop': threading.Event(), 'job': None}
            runtime['thread'] = threading.Thread(target=self._file_push, args=(record, runtime), daemon=True, name='push-' + record['id'][:8])
            with self.lock:
                self.pushes[record['id']] = runtime
            runtime['thread'].start()
            results.append(self.public_push(record))
        return results

    def _file_push(self, record, runtime):
        attempts = 0
        try:
            while True:
                if self.stopping.is_set() or runtime['stop'].is_set() or not self._owner_allowed(record['owner']):
                    self.store.save('pushes', {'id': record['id'], 'status': 'interrupted' if self.stopping.is_set() else 'stopped'}, record['owner'])
                    return
                validate_target(record['url'], self.shared_mode)
                job = self.push_factory(Path(record['source']), record['url'], loop=record['loop'], transcode=record['transcode'])
                runtime['job'] = job
                job.start()
                while job.alive and not runtime['stop'].is_set() and not self.stopping.is_set() and self._owner_allowed(record['owner']):
                    runtime['stop'].wait(0.5)
                job.stop()
                snapshot = job.snapshot()
                status = snapshot.get('status', 'error')
                if status != 'error' or runtime['stop'].is_set() or self.stopping.is_set() or not self._owner_allowed(record['owner']):
                    final_status = ('interrupted' if self.stopping.is_set() else 'stopped'
                                    if runtime['stop'].is_set() or not self._owner_allowed(record['owner']) else 'finished')
                    self.store.save('pushes', {'id': record['id'], **snapshot, 'status': final_status}, record['owner'])
                    return
                attempts += 1
                self.store.save('pushes', {**record, **snapshot, 'status': 'reconnecting'}, record['owner'])
                runtime['stop'].wait(min(60, 2 ** min(attempts, 6)))
        except Exception as exc:
            self.store.save('pushes', {**record, 'status': 'error', 'error': clean_error(exc)}, record['owner'])
        finally:
            if runtime.get('job'):
                runtime['job'].stop()

    def stop_push(self, owner, record_id):
        record = self.store.get('pushes', record_id, owner)
        if not record:
            raise LookupError('未找到推流任务。')
        with self.lock:
            runtime = self.pushes.get(record_id)
        if runtime:
            runtime['stop'].set()
            if runtime.get('job'):
                runtime['job'].stop()
            if runtime['thread'] is not threading.current_thread():
                runtime['thread'].join(timeout=10)
        self.store.save('pushes', {'id': record_id, 'status': 'stopped'}, owner)
        return self.public_push(self.store.get('pushes', record_id, owner))

    def save_obs(self, owner, body):
        previous = self.store.get('obs', body.get('id', ''), owner) if body.get('id') else {}
        if body.get('id') and not previous:
            raise LookupError('未找到 OBS 连接。')
        url = body.get('url', (previous or {}).get('url', 'ws://127.0.0.1:4455'))
        self._validate_obs(url)
        name = body.get('name') or (previous or {}).get('name') or 'OBS'
        password = body.get('password', (previous or {}).get('password', ''))
        if not isinstance(name, str) or len(name) > 200 or not isinstance(password, str) or len(password) > 8192:
            raise ValueError('请检查 OBS 名称和密码。')
        if not password and previous:
            password = previous.get('password', '')
        record = self.store.save('obs', {**(previous or {}), 'name': name, 'url': url, 'password': password}, owner)
        return self.public_obs(record)

    def _validate_obs(self, url):
        if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError('请填写 OBS WebSocket 地址。')
        p = urlsplit(url)
        if p.scheme not in {'ws', 'wss'} or not p.hostname or p.username or p.password or p.query or p.fragment:
            raise ValueError('请使用 ws://主机:4455 或 wss://主机地址。')
        allow = {s.strip().lower() for s in os.getenv('XDOWNLOAD_OBS_HOSTS', '').split(',') if s.strip()}
        if self.shared_mode and p.hostname.lower() not in allow:
            raise ValueError('请先由管理员在服务器配置允许连接的 OBS 主机。服务器 localhost 指向服务器本身。')
        try:
            addresses = {ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == 'wss' else 4455), type=socket.SOCK_STREAM)}
        except OSError as exc:
            raise ValueError('OBS 主机无法解析。') from exc
        if not addresses or any(a.is_link_local or a.is_multicast or a.is_unspecified for a in addresses):
            raise ValueError('OBS 地址不可用。')

    def obs_call(self, owner, profile_id, action_name=None, body=None, origin=''):
        from backend import live_obs
        profile = self.store.get('obs', profile_id, owner)
        if not profile:
            raise LookupError('未找到 OBS 连接。')
        self._validate_obs(profile['url'])
        if action_name is None:
            return live_obs.status(profile['url'], profile['password'])
        if action_name not in {'start_stream', 'stop_stream', 'start_record', 'stop_record', 'set_source'}:
            raise ValueError('不支持此 OBS 操作。')
        body = body or {}
        media_url = ''
        if action_name == 'set_source':
            media_url = self.access(owner, body.get('room_id'), origin)['hls_url']
        input_name = body.get('input_name') or 'x-download 直播'
        if not isinstance(input_name, str) or len(input_name) > 200:
            raise ValueError('请检查 OBS 来源名称。')
        return live_obs.action(profile['url'], profile['password'], action_name, input_name=input_name, media_url=media_url)

    def access(self, owner, room_id, origin):
        room = self._room(owner, room_id)
        result = {'hls_url': origin.rstrip('/') + f'/api/live/play/{room_id}/{room["play_token"]}/index.m3u8'}
        if room['source_kind'] == 'obs':
            if not self.ingest or not self.ingest.status().get('running'):
                raise ValueError('MediaMTX 尚未运行，请先在自有机器安装并启动媒体服务。')
            host = os.getenv('XDOWNLOAD_RTMP_PUBLIC_HOST') or urlsplit(origin).hostname or '127.0.0.1'
            result.update(self.ingest.publish_details(room_id, room['publish_token'], host))
        return result

    def allow_play(self, room_id, token):
        room = self.store.get('rooms', room_id)
        return bool(room and self._owner_allowed(room['owner']) and hmac.compare_digest(room.get('play_token', ''), token))

    def allow_ingest(self, key, client_host, payload):
        if client_host not in {'127.0.0.1', '::1', 'localhost'} or not hmac.compare_digest(key or '', self.ingest_auth):
            return False
        path = payload.get('path', '')
        match = re.fullmatch(r'live/([a-f0-9]{32})', path) if isinstance(path, str) else None
        if not match:
            return False
        room = self.store.get('rooms', match[1])
        if not room or room.get('source_kind') != 'obs' or not self._owner_allowed(room['owner']):
            return False
        action_name = payload.get('action')
        if action_name == 'publish':
            return payload.get('user') == 'publish-' + room['id'] and hmac.compare_digest(str(payload.get('password', '')), room['publish_token'])
        if action_name == 'read' and self.ingest:
            return hmac.compare_digest(str(payload.get('user', '')), self.ingest.reader_user) and hmac.compare_digest(str(payload.get('password', '')), self.ingest.reader_password)
        return False

    def public_room(self, room):
        with self.lock:
            rt = self.rooms.get(room['id'], {})
            relays = list(rt.get('relays', {}).items())
        targets = [{'id': t['id'], 'name': t['name'], 'masked_url': masked_url(t['url']), 'configured': True, 'enabled': bool(t.get('enabled'))} for t in room.get('targets', [])]
        result = {k: room.get(k) for k in ('id', 'source', 'source_kind', 'name', 'quality', 'segment_seconds', 'record_enabled',
                                          'monitor_enabled', 'retention_days', 'transcode', 'created_at', 'updated_at')}
        capture = rt.get('capture')
        result.update(targets=targets, relay_enabled=any(t['enabled'] for t in targets), status=rt.get('status', 'stopped'),
                      error=clean_error(rt['error']) if rt.get('error') else '', next_check=rt.get('next_check', 0),
                      detail=self._public_detail(rt.get('detail', {}), room['source_kind']),
                      capture=capture.snapshot() if capture else rt.get('last_capture', {}), relays=[])
        for key, value in relays:
            snap = value['job'].snapshot() if value.get('job') else {'status': 'error', 'error': value.get('error', '')}
            if value.get('job') and not value['job'].alive and key in {t['id'] for t in targets if t['enabled']} and room.get('monitor_enabled'):
                snap = {**snap, 'status': 'reconnecting'}
            result['relays'].append({**snap, 'target_id': key, 'name': value['name'], 'error': clean_error(snap['error']) if snap.get('error') else ''})
        return result

    @staticmethod
    def _public_detail(detail, kind):
        if kind == 'obs':
            return {k: detail[k] for k in ('platform', 'title', 'is_live') if k in detail}
        return {k: detail[k] for k in ('platform', 'uploader', 'title', 'thumbnail', 'formats', 'source', 'is_live') if k in detail}

    @staticmethod
    def public_replay(record):
        result = {k: record.get(k) for k in ('id', 'room_id', 'room_name', 'session_id', 'title', 'created_at', 'duration', 'bytes', 'status', 'filename')}
        result['error'] = clean_error(record['error']) if record.get('error') else ''
        result['download_url'] = f'/api/live/replays/{record["id"]}/file?download=1' if record.get('status') == 'ready' else ''
        result['play_url'] = f'/api/live/replays/{record["id"]}/file' if record.get('status') == 'ready' else ''
        return result

    def public_push(self, record):
        result = {k: record.get(k) for k in ('id', 'name', 'source_name', 'status', 'seconds', 'bytes_written', 'speed', 'loop', 'created_at')}
        result['masked_url'] = masked_url(record.get('url', ''))
        result['error'] = clean_error(record['error']) if record.get('error') else ''
        with self.lock:
            runtime = self.pushes.get(record['id'])
        if runtime and runtime.get('job') and runtime['job'].alive:
            result.update(runtime['job'].snapshot())
            result['error'] = clean_error(result['error']) if result.get('error') else ''
        return result

    @staticmethod
    def public_obs(record):
        return {'id': record['id'], 'name': record['name'], 'url': record['url'], 'configured': bool(record.get('password'))}

    def snapshot(self, owner):
        return {'rooms': [self.public_room(r) for r in self.store.list('rooms', owner)],
                'replays': [self.public_replay(r) for r in self.store.list('replays', owner)],
                'pushes': [self.public_push(r) for r in self.store.list('pushes', owner)],
                'obs_profiles': [self.public_obs(r) for r in self.store.list('obs', owner)],
                'health': {'ffmpeg': bool(ffmpeg_path()), 'mediamtx': self.ingest.status() if self.ingest else {'available': False, 'running': False},
                           'disk_free': shutil.disk_usage(self.root).free, 'storage_dir': str(self.root), 'desktop': not self.shared_mode, 'errors': []}}


def workspace(request):
    value = getattr(request.app.state, 'live_workspace', None)
    if value is None:
        raise HTTPException(503, '直播服务尚未启动，请重新启动应用。')
    return value


def origin_url(request):
    if shared():
        from backend.accounts import public_origin
        return public_origin().rstrip('/')
    return str(request.base_url).rstrip('/')


async def body_json(request):
    try:
        value = await request.json()
    except Exception as exc:
        raise HTTPException(400, '请提交 JSON 对象。') from exc
    if not isinstance(value, dict):
        raise HTTPException(400, '请提交 JSON 对象。')
    return value


async def api_call(request, operation, *args):
    try:
        origin = request.headers.get('origin')
        if request.method == 'POST' and origin and origin.rstrip('/') != origin_url(request):
            return JSONResponse({'success': False, 'error': '请从本站发起操作。'}, status_code=403)
        data = await asyncio.to_thread(operation, *args)
        return JSONResponse({'success': True, 'data': data})
    except LookupError as exc:
        return JSONResponse({'success': False, 'error': clean_error(exc)}, status_code=404)
    except (ValueError, RoomUnavailable) as exc:
        return JSONResponse({'success': False, 'error': clean_error(exc)}, status_code=422)
    except Exception as exc:
        return JSONResponse({'success': False, 'error': clean_error(exc)}, status_code=503)


@router.get('/api/live/workspace')
async def get_workspace(request: Request):
    return await api_call(request, workspace(request).snapshot, member(request))


@router.post('/api/live/rooms')
async def create_room(request: Request):
    return await api_call(request, workspace(request).save_room, member(request), await body_json(request))


@router.post('/api/live/uploads')
async def start_upload(request: Request):
    return await api_call(request, workspace(request).start_upload, member(request), await body_json(request))


@router.get('/api/live/uploads/{upload_id}')
async def upload_status(upload_id: str, request: Request):
    return await api_call(request, workspace(request).upload_status, member(request), upload_id)


@router.post('/api/live/uploads/{upload_id}/chunk')
async def upload_chunk(upload_id: str, request: Request, offset: int = 0):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > UPLOAD_CHUNK:
            return JSONResponse({'success': False, 'error': '每块不超过 4 MiB。'}, status_code=413)
        data.extend(chunk)
    return await api_call(request, workspace(request).upload_chunk, member(request), upload_id, offset, bytes(data))


@router.post('/api/live/uploads/{upload_id}/complete')
async def complete_upload(upload_id: str, request: Request):
    await body_json(request)
    return await api_call(request, workspace(request).complete_upload, member(request), upload_id)


@router.post('/api/live/rooms/{room_id}/{operation}')
async def operate_room(room_id: str, operation: str, request: Request):
    manager, owner, body = workspace(request), member(request), await body_json(request)
    if operation == 'update':
        return await api_call(request, manager.save_room, owner, body, room_id)
    if operation in {'monitor', 'record', 'relay'}:
        try:
            enabled = boolean(body, 'enabled')
        except ValueError as exc:
            return JSONResponse({'success': False, 'error': str(exc)}, status_code=422)
        fn = {'monitor': manager.set_monitor, 'record': manager.set_record, 'relay': manager.set_relay}[operation]
        args = [owner, room_id, enabled] + ([body.get('target_id')] if operation == 'relay' else [])
        return await api_call(request, fn, *args)
    if operation == 'targets':
        return await api_call(request, manager.set_targets, owner, room_id, body.get('targets'))
    if operation == 'access':
        return await api_call(request, manager.access, owner, room_id, origin_url(request))
    if operation == 'refresh':
        return await api_call(request, manager.refresh, owner, room_id)
    if operation == 'delete':
        return await api_call(request, manager.delete_room, owner, room_id)
    return JSONResponse({'success': False, 'error': '未找到操作。'}, status_code=404)


@router.post('/api/live/rooms/{room_id}/targets/upsert')
async def upsert_target(room_id: str, request: Request):
    return await api_call(request, workspace(request).upsert_target, member(request), room_id, await body_json(request))


@router.post('/api/live/rooms/{room_id}/targets/{target_id}/delete')
async def delete_target(room_id: str, target_id: str, request: Request):
    await body_json(request)
    return await api_call(request, workspace(request).delete_target, member(request), room_id, target_id)


@router.get('/api/live/replays/{record_id}/file')
@router.head('/api/live/replays/{record_id}/file')
async def replay_file(record_id: str, request: Request, download: bool = False):
    try:
        path, record = workspace(request).replay_file(member(request), record_id)
        return FileResponse(path, filename=(record.get('room_name') or '直播录制') + '-' + path.name if download else None,
                            media_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
                            headers={'Cache-Control': 'private, no-store'})
    except (LookupError, ValueError) as exc:
        return JSONResponse({'success': False, 'error': clean_error(exc)}, status_code=404)


@router.post('/api/live/replays/{record_id}/{operation}')
async def operate_replay(record_id: str, operation: str, request: Request):
    manager, owner, body = workspace(request), member(request), await body_json(request)
    if operation == 'delete':
        return await api_call(request, manager.delete_replay, owner, record_id)
    if operation == 'retry':
        return await api_call(request, manager.retry_archive, owner, record_id)
    if operation == 'push':
        return await api_call(request, manager.start_pushes, owner, body, record_id)
    return JSONResponse({'success': False, 'error': '未找到操作。'}, status_code=404)


@router.post('/api/live/pushes')
async def create_push(request: Request):
    return await api_call(request, workspace(request).start_pushes, member(request), await body_json(request))


@router.post('/api/live/pushes/{push_id}/stop')
async def stop_push(push_id: str, request: Request):
    return await api_call(request, workspace(request).stop_push, member(request), push_id)


@router.post('/api/live/obs/profiles')
async def save_obs(request: Request):
    return await api_call(request, workspace(request).save_obs, member(request), await body_json(request))


@router.post('/api/live/obs/profiles/{profile_id}/{operation}')
async def operate_obs(profile_id: str, operation: str, request: Request):
    manager, owner, body = workspace(request), member(request), await body_json(request)
    if operation == 'status':
        return await api_call(request, manager.obs_call, owner, profile_id)
    if operation == 'action':
        return await api_call(request, manager.obs_call, owner, profile_id, body.get('action'), body, origin_url(request))
    if operation == 'delete':
        def delete():
            if not manager.store.delete('obs', profile_id, owner):
                raise LookupError('未找到 OBS 连接。')
            return {'deleted': True}
        return await api_call(request, delete)
    return JSONResponse({'success': False, 'error': '未找到操作。'}, status_code=404)


@router.get('/api/live/play/{room_id}/{token}/{filename}')
@router.head('/api/live/play/{room_id}/{token}/{filename}')
async def play_live(room_id: str, token: str, filename: str, request: Request):
    manager = workspace(request)
    if not PLAY_PATH.fullmatch(request.url.path) or not manager.allow_play(room_id, token):
        return Response(status_code=404)
    if filename.endswith('.m3u8'):
        with manager.lock:
            runtime = manager.rooms.get(room_id, {})
            capture = runtime.get('capture')
        if not capture or not capture.alive or runtime.get('status') != 'live':
            return JSONResponse({'success': False, 'error': '直播源尚未就绪，请确认监控已开启且主播正在直播。'},
                                status_code=503, headers={'Retry-After': '3'})
    folder = (manager.root / 'streams' / room_id).resolve()
    path = (folder / filename).resolve()
    if path.parent != folder or path.suffix not in {'.m3u8', '.ts', '.m4s', '.mp4'}:
        return Response(status_code=404)
    if not path.is_file():
        return JSONResponse({'success': False, 'error': '直播源尚未就绪，请确认监控已开启且主播正在直播。'}, status_code=503, headers={'Retry-After': '3'})
    return FileResponse(path, media_type='application/vnd.apple.mpegurl' if path.suffix == '.m3u8' else 'video/mp2t' if path.suffix == '.ts' else 'video/mp4',
                        headers={'Cache-Control': 'no-store'})


@router.post('/api/live/ingest/auth')
async def ingest_auth(request: Request, key: str = ''):
    try:
        payload = await body_json(request)
        allowed = workspace(request).allow_ingest(key, request.client.host if request.client else '', payload)
    except Exception:
        allowed = False
    return Response(status_code=204 if allowed else 401)
