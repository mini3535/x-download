"""Local HTTP/worker integration tests; no platform, FFmpeg or RTMP connections.

Only media acquisition/outputs, DNS and the optional ingest/OBS adapters are
faked. The router, workspace scheduling, archive worker, SQLite and file/range
responses are real. All persistent data lives in each test's temporary root.
Archive state tests explicitly mock media probing; their bytes are not media.
"""
from __future__ import annotations

import copy
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend import live_ingest, live_obs, live_workspace as api
from backend.live_rooms import RoomUnavailable


ORIGIN = "https://workspace.example.test"
INTERNAL_ORIGIN = "http://127.0.0.1:18113"
OWNER = 101
OTHER = 202
SOURCE = "https://www.twitch.tv/local_fixture"
REPLAY_BYTES = b"Local replay fixture: 0123456789abcdefghijklmnopqrstuvwxyz\n" * 4


class FakeResolver:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.offline = False
        self.detail = {
            "source": SOURCE, "platform": "Local fixture", "uploader": "Fixture host",
            "title": "Local test stream", "is_live": True,
            "formats": [{"format_id": "fixture-720", "stream_name": "fixture-720",
                         "display_label": "Fixture 720p", "height": 720,
                         "url": "https://media.example.test/fixture.m3u8", "protocol": "m3u8_native"}],
        }

    def __call__(self, source):
        with self.lock:
            self.calls.append(source)
            offline = self.offline
            detail = copy.deepcopy(self.detail)
        if offline:
            raise RoomUnavailable("Fixture source is offline", "offline")
        return detail


class FakeCapture:
    def __init__(self, open_source, directory, *, record_dir=None, segment_seconds=0, on_segment=None, transcode=False):
        self.open_source = open_source
        self.directory = Path(directory)
        self.record_dir = Path(record_dir) if record_dir else None
        self.segment_seconds = segment_seconds
        self.on_segment = on_segment
        self.transcode = transcode
        self.playlist = self.directory / "index.m3u8"
        self.lock = threading.RLock()
        self.alive = False
        self.status = "starting"
        self.start_status = "running"
        self.seconds = 1.0
        self.error = ""
        self.reader = None
        self.stops = 0

    def start(self):
        self.reader = self.open_source()
        self.reader.read(1)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.directory / "segment-000.ts").write_bytes(b"local transport fixture")
        self.playlist.write_text("#EXTM3U\n#EXTINF:1.0,\nsegment-000.ts\n", encoding="utf-8")
        with self.lock:
            self.alive, self.status = True, self.start_status
        return self

    def stop(self):
        with self.lock:
            if self.alive:
                self.stops += 1
            self.alive = False
            if self.status != "error":
                self.status = "stopped"
            if self.reader is not None:
                self.reader.close()

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "seconds": self.seconds, "bytes_written": 32, "error": self.error}

    def fail(self, error="Fixture source disconnected"):
        with self.lock:
            self.alive, self.status, self.error = False, "error", error

    def finish_segment(self, payload=REPLAY_BYTES, duration=2.5):
        if self.record_dir is None:
            raise AssertionError("Recording was not requested")
        path = self.record_dir / (uuid.uuid4().hex + ".mkv")
        path.write_bytes(payload)
        self.on_segment(path, {"duration": duration, "bytes": len(payload)})
        return path


class FakePush:
    def __init__(self, source, target, *, loop=False, transcode=False, realtime=True, start_error=None):
        self.source, self.target = Path(source), target
        self.loop, self.transcode, self.realtime = loop, transcode, realtime
        self.start_error = start_error
        self.alive, self.status, self.error = False, "starting", ""
        self.lock = threading.RLock()

    def start(self):
        with self.lock:
            if self.start_error:
                self.status, self.error = "error", self.start_error
                raise RuntimeError(self.start_error)
            self.alive, self.status = True, "running"
        return self

    def stop(self):
        with self.lock:
            self.alive = False
            if self.status != "error":
                self.status = "stopped"

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "seconds": 1.25, "bytes_written": 48,
                    "speed": "1x", "error": self.error}


class FakeIngest:
    def __init__(self, root, auth_url):
        self.root, self.auth_url = Path(root), auth_url
        self.reader_user, self.reader_password = "fixture-reader", "fixture-read-password"
        self.running = False

    def start(self):
        self.running = True
        return self.status()

    def stop(self):
        self.running = False

    def status(self):
        return {"available": True, "running": self.running, "error": ""}

    def read_source(self, room_id):
        return {"url": f"http://127.0.0.1:18888/live/{room_id}/index.m3u8", "http_headers": {}}

    def publish_details(self, room_id, token, host):
        server = f"rtmp://{host}/live"
        key = f"{room_id}?user=publish-{room_id}&pass={token}"
        return {"rtmp_server": server, "stream_key": key, "rtmp_publish_url": server + "/" + key}


class LiveWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "XDOWNLOAD_INVITE_MODE": "1", "XDOWNLOAD_OBS_HOSTS": "obs.example.test",
            "XDOWNLOAD_LIVE_RELAY_HOSTS": "", "XDOWNLOAD_RTMP_PUBLIC_HOST": "publisher.example.test",
            "XDOWNLOAD_ORIGIN": ORIGIN,
        }))
        self.enterContext(patch.object(api, "ffmpeg_path", return_value=None))
        self.enterContext(patch.object(live_ingest, "IngestService", FakeIngest))
        self.enterContext(patch.object(api.socket, "getaddrinfo", side_effect=self.fake_dns))
        self.enterContext(patch.object(api.live_api, "resolve_live", side_effect=AssertionError("External resolver used")))
        self.enterContext(patch.object(api.live_api, "_safe_urlopen", side_effect=AssertionError("External HTTP used")))
        self.obs_status = self.enterContext(patch.object(live_obs, "status", return_value={"output_active": False}))
        self.obs_action = self.enterContext(patch.object(live_obs, "action", return_value={"ok": True}))
        self.resolver = FakeResolver()
        self.opener = Mock(side_effect=lambda *_args: io.BytesIO(b"local capture fixture"))
        self.captures, self.push_jobs = [], []
        self.factory_lock = threading.Lock()
        self.push_start_error = None
        self.capture_start_status = "running"
        self.capture_start_seconds = 1.0
        self.allowed_owners = {OWNER, OTHER}
        self.closed = set()
        self.manager = self.make_workspace()
        self.app = FastAPI()
        self.app.state.live_workspace = self.manager

        @self.app.middleware("http")
        async def fixture_member(request: Request, call_next):
            # Authentication is deliberately a test fixture; member(request) and
            # every real owner-scoped workspace operation remain under test.
            value = request.headers.get("X-Test-Owner")
            if value is not None:
                request.state.member_id = int(value)
            return await call_next(request)

        self.app.include_router(api.router)
        # Model the backend URL behind a proxy while retaining the public site
        # origin for CSRF decisions and persistent bearer playback addresses.
        self.client = self.enterContext(TestClient(self.app, base_url=INTERNAL_ORIGIN, headers={"X-Test-Owner": str(OWNER)}))

    @staticmethod
    def fake_dns(host, port, **_kwargs):
        if host not in {"relay.example.test", "obs.example.test", "www.twitch.tv"}:
            raise AssertionError(f"Unexpected DNS request: {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    def capture_factory(self, *args, **kwargs):
        capture = FakeCapture(*args, **kwargs)
        capture.start_status = self.capture_start_status
        capture.seconds = self.capture_start_seconds
        with self.factory_lock:
            self.captures.append(capture)
        return capture

    def push_factory(self, *args, **kwargs):
        job = FakePush(*args, **kwargs, start_error=self.push_start_error)
        with self.factory_lock:
            self.push_jobs.append(job)
        return job

    def make_workspace(self):
        manager = api.LiveWorkspace(
            self.root, shared_mode=True, resolver=self.resolver, opener=self.opener,
            capture_factory=self.capture_factory, push_factory=self.push_factory,
        )
        self.addCleanup(self.shutdown, manager)
        manager.start(owner_check=self.allowed_owners.__contains__, auth_origin="http://127.0.0.1:18113")
        return manager

    def shutdown(self, manager):
        if id(manager) not in self.closed:
            try:
                manager.stop()
            finally:
                manager.store.close()
                self.closed.add(id(manager))

    def restart(self):
        self.shutdown(self.manager)
        self.manager = self.make_workspace()
        self.app.state.live_workspace = self.manager
        return self.manager

    def eventually(self, predicate, message, *, timeout=4):
        deadline = time.monotonic() + timeout
        while True:
            value = predicate()
            if value:
                return value
            if time.monotonic() >= deadline:
                self.fail(message)
            threading.Event().wait(0.01)

    def ok(self, response):
        self.assertTrue(200 <= response.status_code < 300, f"{response.status_code}: {response.text}")
        result = response.json()
        self.assertIs(result.get("success"), True, result)
        self.assertIn("data", result)
        return result["data"]

    def post(self, path, body=None, *, owner=OWNER, **kwargs):
        headers = {"X-Test-Owner": str(owner), **kwargs.pop("headers", {})}
        return self.client.post(path, json={} if body is None else body, headers=headers, **kwargs)

    def snapshot(self, owner=OWNER):
        return self.ok(self.client.get("/api/live/workspace", headers={"X-Test-Owner": str(owner)}))

    def room(self, *, owner=OWNER, **body):
        return self.ok(self.post("/api/live/rooms", {"source": SOURCE, "name": "Fixture room", **body}, owner=owner))

    def operate(self, room, operation, body=None, *, owner=OWNER):
        return self.ok(self.post(f"/api/live/rooms/{room['id']}/{operation}", body, owner=owner))

    @staticmethod
    def target(index=0):
        return {"name": f"Output {index}", "url": f"rtmps://relay.example.test/live/private-{index}?token=target-secret-{index}"}

    def current_room(self, room):
        return self.manager.public_room(self.manager.store.get("rooms", room["id"]))

    def live_capture(self, room, *, recording=None):
        def ready():
            runtime = self.manager.rooms.get(room["id"], {})
            capture = runtime.get("capture")
            if not capture or not capture.alive or runtime.get("status") != "live":
                return None
            if recording is not None and bool(capture.record_dir) != recording:
                return None
            return capture
        return self.eventually(ready, "A running fixture capture did not start")

    def replay(self, room=None, *, owner=OWNER, status="ready"):
        # Seed download/authorization fixtures directly. Arbitrary fixture bytes
        # must never be treated as having passed real archive decode validation.
        room_id = room["id"] if room else uuid.uuid4().hex
        session_id, replay_id = uuid.uuid4().hex, uuid.uuid4().hex
        folder = self.root / "library" / str(owner) / room_id / session_id
        folder.mkdir(parents=True, mode=0o700)
        path = folder / (replay_id + ".mkv")
        path.write_bytes(REPLAY_BYTES)
        record = self.manager.store.save("replays", {
            "id": replay_id, "room_id": room_id, "room_name": "Fixture room",
            "session_id": session_id, "title": "Local replay", "path": str(path),
            "filename": path.name, "duration": 2.5, "bytes": len(REPLAY_BYTES), "status": status,
        }, owner)
        return self.manager.public_replay(record), path

    def obs(self, *, owner=OWNER):
        return self.ok(self.post("/api/live/obs/profiles", {
            "name": "Fixture OBS", "url": "ws://obs.example.test:4455", "password": "obs-private-password",
        }, owner=owner))

    def assert_denied(self, response, status=404):
        self.assertEqual(response.status_code, status, response.text)
        self.assertIs(response.json().get("success"), False, response.text)
        self.assertIsInstance(response.json().get("error"), str, response.text)

    def assert_live_unavailable(self, url):
        response = self.client.get(url)
        self.assert_denied(response, 503)
        self.assertGreater(int(response.headers["retry-after"]), 0)
        head = self.client.head(url)
        self.assertEqual(head.status_code, 503)
        self.assertEqual(head.content, b"")
        self.assertGreater(int(head.headers["retry-after"]), 0)

    def test_owners_cannot_read_or_operate_each_others_rooms(self):
        mine = self.room(targets=[self.target()])
        theirs = self.room(owner=OTHER)
        self.assertEqual([r["id"] for r in self.snapshot()["rooms"]], [mine["id"]])
        self.assertEqual([r["id"] for r in self.snapshot(OTHER)["rooms"]], [theirs["id"]])
        before = self.manager.store.get("rooms", mine["id"], OWNER)
        for operation, body in (
            ("update", {"name": "stolen"}), ("monitor", {"enabled": True}),
            ("record", {"enabled": True}), ("relay", {"enabled": True}),
            ("targets", {"targets": [self.target(1)]}), ("access", {}), ("refresh", {}), ("delete", {}),
        ):
            with self.subTest(operation=operation):
                self.assert_denied(self.post(f"/api/live/rooms/{mine['id']}/{operation}", body, owner=OTHER))
        self.assertEqual(self.manager.store.get("rooms", mine["id"], OWNER), before)
        self.assertEqual(self.captures, [])
        self.assertEqual(self.resolver.calls, [])

    def test_owners_cannot_read_repush_delete_or_stop_foreign_resources(self):
        mine, _ = self.replay()
        theirs, _ = self.replay(owner=OTHER)
        mine_push = self.ok(self.post(f"/api/live/replays/{mine['id']}/push", {"targets": [self.target()]}))[0]
        other_push = self.ok(self.post(f"/api/live/replays/{theirs['id']}/push", {"targets": [self.target(1)]}, owner=OTHER))[0]
        mine_obs, other_obs = self.obs(), self.obs(owner=OTHER)
        for owner, replay, push, profile in ((OWNER, mine, mine_push, mine_obs), (OTHER, theirs, other_push, other_obs)):
            snapshot = self.snapshot(owner)
            for collection, expected in (("replays", replay), ("pushes", push), ("obs_profiles", profile)):
                self.assertEqual([r["id"] for r in snapshot[collection]], [expected["id"]])
        for suffix in ("", "?download=1"):
            self.assert_denied(self.client.get(mine["play_url"] + suffix, headers={"X-Test-Owner": str(OTHER), "Range": "bytes=0-3"}))
        for path, body in (
            (f"/api/live/replays/{mine['id']}/delete", {}),
            (f"/api/live/replays/{mine['id']}/push", {"targets": [self.target(2)]}),
            ("/api/live/pushes", {"replay_id": mine["id"], "targets": [self.target(2)]}),
            (f"/api/live/pushes/{mine_push['id']}/stop", {}),
            ("/api/live/obs/profiles", {"id": mine_obs["id"], "name": "stolen"}),
            (f"/api/live/obs/profiles/{mine_obs['id']}/status", {}),
            (f"/api/live/obs/profiles/{mine_obs['id']}/action", {"action": "start_stream"}),
            (f"/api/live/obs/profiles/{mine_obs['id']}/delete", {}),
        ):
            with self.subTest(path=path):
                self.assert_denied(self.post(path, body, owner=OTHER))
        self.obs_status.assert_not_called()
        self.obs_action.assert_not_called()
        self.assertIsNotNone(self.manager.store.get("replays", mine["id"], OWNER))

    def test_many_targets_are_masked_and_secrets_survive_reorder_and_update(self):
        count = 129
        targets = [self.target(i) for i in range(count)]
        room = self.room(targets=targets)
        self.assertEqual(len(room["targets"]), count)
        public = json.dumps(self.snapshot())
        for forbidden in ("target-secret-", "/private-", '"play_token"', '"publish_token"'):
            self.assertNotIn(forbidden, public)
        self.assertTrue(all(t["configured"] and "url" not in t and t["masked_url"].endswith("/***") for t in room["targets"]))
        original = {t["id"]: t["url"] for t in self.manager.store.get("rooms", room["id"], OWNER)["targets"]}
        replacement = [
            {"id": t["id"], "name": "Renamed " + t["name"], **({"url": t["masked_url"]} if i % 2 else {})}
            for i, t in enumerate(reversed(room["targets"]))
        ]
        updated = self.operate(room, "targets", {"targets": replacement})
        stored = self.manager.store.get("rooms", room["id"], OWNER)["targets"]
        self.assertEqual({t["id"]: t["url"] for t in stored}, original)
        self.assertEqual([t["id"] for t in updated["targets"]], [t["id"] for t in replacement])
        self.restart()
        self.assertEqual({t["id"]: t["url"] for t in self.manager.store.get("rooms", room["id"], OWNER)["targets"]}, original)

    def test_masked_new_target_is_rejected_and_existing_secret_can_be_rotated(self):
        room = self.room(targets=[self.target()])
        before = self.manager.store.get("rooms", room["id"], OWNER)
        self.assert_denied(self.post(f"/api/live/rooms/{room['id']}/targets", {
            "targets": [{"id": uuid.uuid4().hex, "name": "Unknown", "url": room["targets"][0]["masked_url"]}],
        }), 422)
        self.assertEqual(self.manager.store.get("rooms", room["id"], OWNER), before)
        replacement = {**self.target(77), "id": room["targets"][0]["id"]}
        updated = self.operate(room, "update", {"targets": [replacement]})
        self.assertEqual(updated["targets"][0]["id"], replacement["id"])
        self.assertEqual(self.manager.store.get("rooms", room["id"], OWNER)["targets"][0]["url"], replacement["url"])
        self.assertNotIn("target-secret-77", json.dumps(updated))

    def test_monitor_record_and_relay_have_independent_outputs(self):
        room = self.room(targets=[self.target()])
        self.operate(room, "monitor", {"enabled": True})
        first = self.live_capture(room, recording=False)
        self.assertEqual(self.push_jobs, [])
        relay = self.operate(room, "relay", {"enabled": True})
        self.assertFalse(relay["record_enabled"])
        self.eventually(lambda: any(j.alive for j in self.push_jobs), "Relay did not start")
        self.assertIs(self.live_capture(room), first)
        self.assertTrue(all(j.source == first.playlist and j.realtime is False for j in self.push_jobs))
        self.operate(room, "record", {"enabled": True})
        recording = self.live_capture(room, recording=True)
        self.assertIsNot(recording, first)
        self.assertFalse(first.alive)
        self.assertTrue(self.current_room(room)["relay_enabled"])
        self.operate(room, "record", {"enabled": False})
        monitoring = self.live_capture(room, recording=False)
        self.assertFalse(recording.alive)
        self.assertTrue(self.current_room(room)["relay_enabled"])
        self.operate(room, "relay", {"enabled": False})
        self.eventually(lambda: all(not j.alive for j in self.push_jobs), "Relay did not stop")
        self.assertTrue(monitoring.alive)
        self.assertTrue(self.current_room(room)["monitor_enabled"])
        self.operate(room, "monitor", {"enabled": False})
        self.assertFalse(monitoring.alive)

    def test_record_and_relay_enable_monitoring_without_enabling_each_other(self):
        room = self.room(targets=[self.target()])
        record = self.operate(room, "record", {"enabled": True})
        self.assertTrue(record["monitor_enabled"])
        self.assertFalse(record["relay_enabled"])
        self.live_capture(room, recording=True)
        self.assertEqual(self.push_jobs, [])
        self.operate(room, "record", {"enabled": False})
        self.operate(room, "monitor", {"enabled": False})
        relay = self.operate(room, "relay", {"enabled": True})
        self.assertTrue(relay["monitor_enabled"])
        self.assertFalse(relay["record_enabled"])
        self.live_capture(room, recording=False)
        self.eventually(lambda: any(j.alive for j in self.push_jobs), "Relay did not start without recording")

    def test_relay_can_toggle_one_target_or_all_targets(self):
        room = self.room(targets=[self.target(i) for i in range(3)])
        first, second, third = [t["id"] for t in room["targets"]]
        one = self.operate(room, "relay", {"enabled": True, "target_id": first})
        self.assertEqual([t["enabled"] for t in one["targets"]], [True, False, False])
        self.operate(room, "relay", {"enabled": True, "target_id": second})
        two = self.operate(room, "relay", {"enabled": False, "target_id": first})
        self.assertEqual([t["enabled"] for t in two["targets"]], [False, True, False])
        self.assertFalse(two["record_enabled"])
        self.assert_denied(self.post(f"/api/live/rooms/{room['id']}/relay", {"enabled": True, "target_id": uuid.uuid4().hex}), 422)
        all_targets = self.operate(room, "relay", {"enabled": True})
        self.assertEqual({t["id"] for t in all_targets["targets"] if t["enabled"]}, {first, second, third})
        none = self.operate(room, "relay", {"enabled": False})
        self.assertFalse(none["relay_enabled"])

    def test_continuous_and_long_segments_are_accepted_without_old_business_limits(self):
        room = self.room(segment_seconds=7201, retention_days=0)
        self.assertEqual(room["segment_seconds"], 7201)
        changed = self.operate(room, "update", {"segment_seconds": 0, "retention_days": 0})
        self.assertEqual(changed["segment_seconds"], 0)
        self.operate(room, "record", {"enabled": True})
        self.assertEqual(self.live_capture(room, recording=True).segment_seconds, 0)

    def test_replay_multiple_downloads_head_and_byte_ranges_are_persistent(self):
        replay, path = self.replay()
        before = self.manager.store.get("replays", replay["id"], OWNER)
        for _ in range(3):
            download = self.client.get(replay["download_url"])
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.content, REPLAY_BYTES)
            self.assertIn("attachment", download.headers["content-disposition"])
            play = self.client.get(replay["play_url"])
            self.assertEqual(play.content, REPLAY_BYTES)
            self.assertTrue(path.is_file())
        head = self.client.head(replay["play_url"])
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        self.assertEqual(int(head.headers["content-length"]), len(REPLAY_BYTES))
        for header, expected, start, end in (
            ("bytes=4-11", REPLAY_BYTES[4:12], 4, 11),
            ("bytes=7-", REPLAY_BYTES[7:], 7, len(REPLAY_BYTES) - 1),
            ("bytes=-9", REPLAY_BYTES[-9:], len(REPLAY_BYTES) - 9, len(REPLAY_BYTES) - 1),
        ):
            with self.subTest(range=header):
                response = self.client.get(replay["play_url"], headers={"Range": header})
                self.assertEqual(response.status_code, 206, response.text)
                self.assertEqual(response.content, expected)
                self.assertEqual(response.headers["content-range"], f"bytes {start}-{end}/{len(REPLAY_BYTES)}")
        invalid = self.client.get(replay["play_url"], headers={"Range": f"bytes={len(REPLAY_BYTES)}-"})
        self.assertEqual(invalid.status_code, 416)
        self.assertEqual(self.manager.store.get("replays", replay["id"], OWNER), before)
        self.assertTrue(path.is_file())

    def test_room_deletion_and_restart_preserve_replay_downloads(self):
        room = self.room()
        replay, path = self.replay(room)
        self.operate(room, "delete")
        self.restart()
        self.assertEqual(self.snapshot()["rooms"], [])
        self.assertEqual([r["id"] for r in self.snapshot()["replays"]], [replay["id"]])
        for url in (replay["play_url"], replay["download_url"]):
            self.assertEqual(self.client.get(url).content, REPLAY_BYTES)
        self.assertTrue(path.is_file())

    @patch.object(api.LiveWorkspace, "_probe_media", return_value=2.5)
    def test_closed_recording_segment_is_archived_once_and_replay_is_durable(self, mock_probe):
        room = self.room()
        self.operate(room, "record", {"enabled": True})
        capture = self.live_capture(room, recording=True)
        source = capture.finish_segment()
        records = self.eventually(
            lambda: [r for r in self.manager.store.list("replays", OWNER) if r["status"] == "ready"],
            "Closed recording segment was not archived",
        )
        self.assertEqual(len(records), 1)
        archived = records[0]
        self.assertEqual((archived["room_id"], archived["duration"], archived["bytes"]), (room["id"], 2.5, len(REPLAY_BYTES)))
        self.assertFalse(source.exists())
        self.assertTrue(Path(archived["path"]).is_file())
        mock_probe.assert_called_once_with(Path(archived["path"]))
        replay = self.manager.public_replay(archived)
        self.assertNotIn("path", replay)
        self.assertNotIn("owner", replay)
        self.operate(room, "record", {"enabled": False})
        self.operate(room, "monitor", {"enabled": False})
        self.restart()
        self.assertEqual(len(self.snapshot()["replays"]), 1)
        self.assertEqual(self.client.get(replay["download_url"]).content, REPLAY_BYTES)
        self.assertEqual(self.client.get(replay["download_url"]).content, REPLAY_BYTES)

    @patch.object(api.LiveWorkspace, "_probe_media", side_effect=ValueError("Fixture decode validation failed"))
    def test_archive_probe_failure_does_not_publish_a_ready_replay(self, mock_probe):
        room = self.room()
        self.operate(room, "record", {"enabled": True})
        self.live_capture(room, recording=True).finish_segment()
        records = self.eventually(
            lambda: [r for r in self.manager.store.list("replays", OWNER) if r["status"] == "error"],
            "Archive probe failure was not persisted",
        )
        self.assertEqual(len(records), 1)
        record = records[0]
        mock_probe.assert_called_once_with(Path(record["path"]))
        replay = self.manager.public_replay(record)
        self.assertEqual(replay["play_url"], "")
        self.assertEqual(replay["download_url"], "")
        self.assertTrue(Path(record["path"]).is_file())
        self.assert_denied(self.client.get(f"/api/live/replays/{record['id']}/file"))

    def test_play_token_is_stable_and_authorizes_only_its_room_and_safe_files(self):
        room = self.room(targets=[self.target()])
        access = self.operate(room, "access")
        self.assertEqual(set(access), {"hls_url"})
        self.assertTrue(access["hls_url"].startswith(ORIGIN + "/api/live/play/"), access)
        self.assertNotIn(INTERNAL_ORIGIN, access["hls_url"])
        self.assertEqual(self.operate(room, "access"), access)
        public_request = self.post(ORIGIN + f"/api/live/rooms/{room['id']}/access", headers={"Origin": ORIGIN})
        self.assertEqual(self.ok(public_request), access)
        token = access["hls_url"].split("/")[-2]
        self.assertNotIn(token, json.dumps(self.snapshot()))
        self.assert_live_unavailable(access["hls_url"])
        self.operate(room, "update", {"name": "Renamed", "quality": "fixture-720"})
        self.operate(room, "monitor", {"enabled": True})
        capture = self.live_capture(room)
        playlist = self.client.get(access["hls_url"])
        self.assertEqual(playlist.status_code, 200)
        self.assertEqual(playlist.content, capture.playlist.read_bytes())
        segment = access["hls_url"].replace("index.m3u8", "segment-000.ts")
        segment_bytes = (capture.directory / "segment-000.ts").read_bytes()
        tail = self.client.get(segment, headers={"X-Test-Owner": str(OTHER)})
        self.assertEqual(tail.status_code, 200)
        self.assertEqual(tail.content, segment_bytes)
        wrong = ("A" if token[0] != "A" else "B") + token[1:]
        self.assertEqual(self.client.get(access["hls_url"].replace(token, wrong)).status_code, 404)
        another = self.room()
        self.assertEqual(self.client.get(access["hls_url"].replace(room["id"], another["id"])).status_code, 404)
        self.assertEqual(self.client.get(access["hls_url"].replace("index.m3u8", "context.json")).status_code, 404)
        self.operate(room, "monitor", {"enabled": False})

        def assert_stale_manifest_and_tail():
            # Stale files remain available on disk, but only the tail segment
            # may be read while there is no current live capture.
            self.assertTrue(capture.playlist.is_file())
            self.assert_live_unavailable(access["hls_url"])
            tail = self.client.get(segment, headers={"X-Test-Owner": str(OTHER)})
            self.assertEqual(tail.status_code, 200)
            self.assertEqual(tail.content, segment_bytes)
            self.assertEqual(self.client.get(segment.replace(token, wrong)).status_code, 404)

        assert_stale_manifest_and_tail()
        self.restart()
        self.assertEqual(self.operate(room, "access"), access)
        assert_stale_manifest_and_tail()
        self.operate(room, "monitor", {"enabled": True})
        self.live_capture(room)
        self.assertEqual(self.operate(room, "access"), access)
        self.assertEqual(self.client.get(access["hls_url"]).status_code, 200)

    def test_disabled_owner_loses_bearer_playback_access(self):
        room = self.room(monitor_enabled=True)
        self.live_capture(room)
        access = self.operate(room, "access")
        self.assertEqual(self.client.get(access["hls_url"]).status_code, 200)
        self.allowed_owners.remove(OWNER)
        self.assertEqual(self.client.get(access["hls_url"]).status_code, 404)
        self.manager.prune_owners({OWNER})
        self.assertTrue(all(not capture.alive for capture in self.captures))

    def test_cross_origin_writes_are_rejected_without_side_effects(self):
        room = self.room(targets=[self.target()])
        replay, path = self.replay(room)
        profile = self.obs()
        push = self.ok(self.post("/api/live/pushes", {"replay_id": replay["id"], "targets": [self.target(1)]}))[0]
        operations = [
            ("/api/live/rooms", {"source": SOURCE}),
            (f"/api/live/rooms/{room['id']}/update", {"name": "forged"}),
            (f"/api/live/rooms/{room['id']}/monitor", {"enabled": True}),
            (f"/api/live/rooms/{room['id']}/record", {"enabled": True}),
            (f"/api/live/rooms/{room['id']}/relay", {"enabled": True}),
            (f"/api/live/rooms/{room['id']}/targets", {"targets": []}),
            (f"/api/live/rooms/{room['id']}/delete", {}),
            (f"/api/live/rooms/{room['id']}/access", {}),
            (f"/api/live/rooms/{room['id']}/refresh", {}),
            (f"/api/live/replays/{replay['id']}/delete", {}),
            (f"/api/live/replays/{replay['id']}/push", {"targets": [self.target(2)]}),
            ("/api/live/pushes", {"replay_id": replay["id"], "targets": [self.target(2)]}),
            (f"/api/live/pushes/{push['id']}/stop", {}),
            ("/api/live/obs/profiles", {"id": profile["id"], "password": "forged"}),
            (f"/api/live/obs/profiles/{profile['id']}/action", {"action": "start_stream"}),
            (f"/api/live/obs/profiles/{profile['id']}/delete", {}),
        ]
        before = {c: self.manager.store.list(c, OWNER) for c in ("rooms", "replays", "obs")}
        for endpoint, body in operations:
            with self.subTest(endpoint=endpoint):
                self.assert_denied(self.post(endpoint, body, headers={"Origin": "https://foreign.example.test"}), 403)
        for origin in ("null", "http://workspace.example.test", ORIGIN + ":444", INTERNAL_ORIGIN):
            with self.subTest(origin=origin):
                self.assert_denied(self.post(f"/api/live/rooms/{room['id']}/delete", headers={"Origin": origin}), 403)
        self.assertEqual({c: self.manager.store.list(c, OWNER) for c in before}, before)
        self.assertEqual(len(self.manager.store.list("pushes", OWNER)), 1)
        self.assertEqual(self.captures, [])
        self.assertTrue(path.is_file())
        self.obs_action.assert_not_called()
        accepted = self.ok(self.post(f"/api/live/rooms/{room['id']}/update", {"name": "same origin"}, headers={"Origin": ORIGIN}))
        self.assertEqual(accepted["name"], "same origin")

    def test_offline_source_recovers_automatically_without_manual_refresh(self):
        self.resolver.offline = True
        room = self.room(monitor_enabled=True)
        self.eventually(lambda: self.current_room(room)["status"] == "offline", "Offline source was not reported")
        self.assertEqual(self.captures, [])
        self.resolver.offline = False
        self.eventually(lambda: self.current_room(room)["status"] == "live", "Source did not recover on its own retry", timeout=9)
        capture = self.live_capture(room, recording=False)
        self.assertTrue(capture.alive)
        self.assertGreaterEqual(len(self.resolver.calls), 2)
        self.assertEqual(self.current_room(room)["error"], "")
        self.opener.assert_called()
        opened_room, detail, selected = self.opener.call_args.args
        self.assertEqual(opened_room["id"], room["id"])
        self.assertEqual(selected["format_id"], "fixture-720")
        self.assertEqual(detail["platform"], "Local fixture")

    def test_disconnected_capture_is_re_resolved_and_replaced(self):
        room = self.room(monitor_enabled=True)
        first = self.live_capture(room)
        first.fail()
        self.eventually(lambda: self.current_room(room)["status"] == "error", "Capture failure was not reported")
        self.operate(room, "refresh")
        second = self.live_capture(room)
        self.assertIsNot(first, second)
        self.assertFalse(first.alive)
        self.assertGreaterEqual(len(self.resolver.calls), 3)
        self.assertTrue(self.current_room(room)["monitor_enabled"])

    def test_internal_ingest_master_opens_variant_and_preserves_authorization(self):
        session = Mock()
        session.http.trust_env = True
        reader = io.BytesIO(b"local variant media fixture")
        variant = Mock(height=720)
        variant.open.return_value = reader
        selected = {
            "internal_ingest": True,
            "url": "http://127.0.0.1:18888/live/fixture/index.m3u8",
            "http_headers": {"Authorization": "Basic fixture-authorization", "X-Fixture": "preserved"},
        }
        with (
            patch.object(api.live_api, "_new_streamlink_session", return_value=session),
            patch.object(api.live_api, "_close_streamlink_session") as close_session,
            patch("streamlink.stream.hls.HLSStream") as hls,
        ):
            hls.parse_variant_playlist.return_value = {"fixture-720": variant}
            hls.side_effect = AssertionError("The MediaMTX master must not be opened directly")
            wrapped = self.manager._open_source({"source": ""}, {}, selected)
            try:
                self.assertFalse(session.http.trust_env)
                session.http.proxies.clear.assert_called_once_with()
                session.http.cookies.clear.assert_called_once_with()
                hls.parse_variant_playlist.assert_called_once_with(
                    session, selected["url"], headers=selected["http_headers"],
                )
                self.assertEqual(
                    hls.parse_variant_playlist.call_args.kwargs["headers"]["Authorization"],
                    "Basic fixture-authorization",
                )
                hls.assert_not_called()
                variant.open.assert_called_once_with()
                self.assertEqual(wrapped.read(), b"local variant media fixture")
            finally:
                wrapped.close()
            wrapped.close()
            self.assertTrue(reader.closed)
            close_session.assert_called_once_with(session)

    def test_internal_ingest_variant_open_failure_closes_the_session(self):
        session = Mock()
        variant = Mock(height=720)
        variant.open.side_effect = OSError("Fixture variant is unavailable")
        selected = {
            "internal_ingest": True, "url": "http://127.0.0.1:18888/live/fixture/index.m3u8",
            "http_headers": {"Authorization": "Basic fixture-authorization"},
        }
        with (
            patch.object(api.live_api, "_new_streamlink_session", return_value=session),
            patch.object(api.live_api, "_close_streamlink_session") as close_session,
            patch("streamlink.stream.hls.HLSStream") as hls,
        ):
            hls.parse_variant_playlist.return_value = {"fixture": variant}
            with self.assertRaises(OSError):
                self.manager._open_source({"source": ""}, {}, selected)
            hls.assert_not_called()
            close_session.assert_called_once_with(session)

    def test_live_requires_media_progress_and_playlist_not_just_successful_start(self):
        self.capture_start_status = "starting"
        self.capture_start_seconds = 0
        room = self.room(monitor_enabled=True)
        capture = self.eventually(
            lambda: self.manager.rooms.get(room["id"], {}).get("capture"),
            "Capture factory was not called",
        )
        self.eventually(lambda: capture.alive, "Fixture capture did not start")
        runtime = self.manager.rooms[room["id"]]
        access = self.operate(room, "access")

        def stays_connecting():
            deadline = time.monotonic() + 0.12
            while time.monotonic() < deadline:
                self.assertEqual(self.snapshot()["rooms"][0]["status"], "connecting")
                threading.Event().wait(0.01)
            self.assert_live_unavailable(access["hls_url"])

        stays_connecting()
        with capture.lock:
            capture.status = "running"
        runtime["wake"].set()
        stays_connecting()
        capture.playlist.unlink()
        with capture.lock:
            capture.seconds = 1.5
        runtime["wake"].set()
        stays_connecting()
        capture.playlist.write_text("#EXTM3U\nsegment-000.ts\n", encoding="utf-8")
        runtime["wake"].set()
        self.eventually(lambda: self.current_room(room)["status"] == "live", "Media progress was not recognized")
        self.assertEqual(self.client.get(access["hls_url"]).status_code, 200)

    def test_restart_restores_enabled_rooms_and_marks_old_pushes_interrupted(self):
        enabled = self.room(monitor_enabled=True, record_enabled=True, targets=[self.target()])
        disabled = self.room()
        self.live_capture(enabled, recording=True)
        access = self.operate(enabled, "access")
        record = self.manager.store.save("pushes", {
            "name": "Interrupted fixture", "url": self.target()["url"], "source_name": "fixture",
            "source": str(self.root / "missing.mkv"), "status": "running", "loop": False,
        }, OWNER)
        before = len(self.captures)
        self.restart()
        self.live_capture(enabled, recording=True)
        self.assertEqual(len(self.captures), before + 1)
        self.assertNotIn(disabled["id"], self.manager.rooms)
        self.assertEqual(self.operate(enabled, "access"), access)
        pushes = self.snapshot()["pushes"]
        self.assertEqual(pushes[0]["id"], record["id"])
        self.assertEqual(pushes[0]["status"], "interrupted")
        self.assertEqual(self.push_jobs, [])

    @patch.object(api.LiveWorkspace, "_probe_media", return_value=2.5)
    def test_restart_recovers_closed_spool_files_after_a_crash(self, mock_probe):
        room = self.room()
        session = uuid.uuid4().hex
        self.shutdown(self.manager)
        folder = self.root / "spool" / room["id"] / session
        folder.mkdir(parents=True, mode=0o700)
        (folder / "context.json").write_text(json.dumps({
            "owner": OWNER, "room_id": room["id"], "room_name": room["name"],
            "session_id": session, "title": "Recovered fixture",
        }), encoding="utf-8")
        (folder / "closed.mkv").write_bytes(REPLAY_BYTES)
        self.restart()
        records = self.eventually(
            lambda: [r for r in self.manager.store.list("replays", OWNER) if r["status"] == "ready"],
            "Closed spool file was not recovered after restart",
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["duration"], 2.5)
        mock_probe.assert_called_once_with(Path(records[0]["path"]))
        replay = self.manager.public_replay(records[0])
        self.assertEqual(self.client.get(replay["play_url"]).content, REPLAY_BYTES)
        self.restart()
        self.assertEqual(len(self.snapshot()["replays"]), 1)

    def test_restart_skips_non_object_spool_contexts_without_aborting_service(self):
        self.shutdown(self.manager)
        for index, context in enumerate((["not-an-object"], "not-an-object", True, None, {})):
            folder = self.root / "spool" / uuid.uuid4().hex / uuid.uuid4().hex
            folder.mkdir(parents=True, mode=0o700)
            (folder / "context.json").write_text(json.dumps(context), encoding="utf-8")
            (folder / f"closed-{index}.mkv").write_bytes(REPLAY_BYTES)
        self.restart()
        self.assertEqual(self.snapshot()["rooms"], [])
        self.assertEqual(self.snapshot()["replays"], [])

    def test_obs_password_is_masked_and_preserved_when_omitted(self):
        profile = self.obs()
        self.assertEqual(set(profile), {"id", "name", "url", "configured"})
        self.assertTrue(profile["configured"])
        updated = self.ok(self.post("/api/live/obs/profiles", {"id": profile["id"], "name": "Renamed OBS"}))
        self.assertTrue(updated["configured"])
        self.assertEqual(self.manager.store.get("obs", profile["id"], OWNER)["password"], "obs-private-password")
        self.assertNotIn("obs-private-password", json.dumps(self.snapshot()))
        self.restart()
        self.ok(self.post(f"/api/live/obs/profiles/{profile['id']}/status"))
        self.obs_status.assert_called_once_with("ws://obs.example.test:4455", "obs-private-password")

    def test_push_start_errors_do_not_expose_target_credentials(self):
        replay, _ = self.replay()
        self.push_start_error = "Cannot connect rtmps://alice:private-pass@relay.example.test/live/private-0?token=target-secret-0 password=obs-private-password"
        pushes = self.ok(self.post("/api/live/pushes", {"replay_id": replay["id"], "targets": [self.target()]}))
        self.eventually(
            lambda: self.manager.store.get("pushes", pushes[0]["id"], OWNER).get("status") == "error",
            "Fixture push error was not persisted",
        )
        public = json.dumps(self.snapshot())
        for secret in ("private-pass", "target-secret-0", "obs-private-password", "/private-0"):
            self.assertNotIn(secret, public)
        self.assertEqual(self.snapshot()["pushes"][0]["status"], "error")

    def test_refresh_returns_actual_formats_without_inventing_renditions(self):
        room = self.room()
        refreshed = self.operate(room, "refresh")
        self.assertEqual([f["format_id"] for f in refreshed["detail"]["formats"]], ["fixture-720"])
        self.assertEqual(refreshed["detail"]["formats"][0]["url"], self.resolver.detail["formats"][0]["url"])
        self.assertEqual(self.resolver.calls, [SOURCE])
        self.assertEqual(self.captures, [])

    def test_web_mode_rejects_local_file_push_and_pending_replay_download(self):
        replay, path = self.replay(status="archiving")
        self.assert_denied(self.client.get(f"/api/live/replays/{replay['id']}/file"))
        self.assert_denied(self.post("/api/live/pushes", {"local_path": str(path), "targets": [self.target()]}), 422)
        self.assertEqual(self.manager.store.list("pushes", OWNER), [])
        self.assertTrue(path.is_file())

    def test_malformed_request_bodies_keep_the_documented_error_envelope(self):
        for value in ([], None, "text", 3):
            with self.subTest(value=value):
                response = self.client.post("/api/live/rooms", json=value)
                self.assert_denied(response, 400)
        response = self.client.post("/api/live/rooms", content="{broken", headers={"Content-Type": "application/json"})
        self.assert_denied(response, 400)
