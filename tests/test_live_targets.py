"""Target HTTP APIs with real SQLite and deterministic overlapping requests.

Authentication and DNS are local fixtures. Media scheduling is stubbed because
these tests exercise configuration, privacy and atomic edits, not RTMP output.
"""
from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend import live_workspace as api


ORIGIN = "https://workspace.example.test"
OWNER, OTHER = 101, 202
BODY_LIMIT = 32 * 1024


class LiveTargetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "XDOWNLOAD_INVITE_MODE": "1", "XDOWNLOAD_ORIGIN": ORIGIN,
            "XDOWNLOAD_LIVE_RELAY_HOSTS": "",
        }))
        self.enterContext(patch.object(api, "ffmpeg_path", return_value=None))
        self.enterContext(patch.object(api.socket, "getaddrinfo", side_effect=self.fake_dns))
        self.app = FastAPI()
        self.reopen()

        @self.app.middleware("http")
        async def fixture_owner(request: Request, call_next):
            request.state.member_id = int(request.headers.get("X-Test-Owner", "0"))
            return await call_next(request)

        self.app.include_router(api.router)
        self.client = self.enterContext(TestClient(self.app, base_url=ORIGIN))

    @staticmethod
    def fake_dns(host, port, **_kwargs):
        if host not in {"relay.example.test", "www.twitch.tv"}:
            raise AssertionError(f"Unexpected DNS request: {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    def reopen(self):
        if hasattr(self, "manager"):
            self.manager.store.close()
        forbidden = Mock(side_effect=AssertionError("Media output is outside this configuration test"))
        self.manager = api.LiveWorkspace(
            self.root, shared_mode=True, resolver=forbidden, opener=forbidden,
            capture_factory=forbidden, push_factory=forbidden,
        )
        self.addCleanup(self.manager.store.close)
        self.enterContext(patch.object(self.manager, "_ensure_room"))
        self.app.state.live_workspace = self.manager

    @staticmethod
    def target(index=0, *, padding=0):
        return {
            "name": f"Output {index}",
            "url": f"rtmps://user-{index}:password-{index}@relay.example.test/live/private-stream-{index}"
                   f"?token=target-secret-{index}-" + "x" * padding,
        }

    @staticmethod
    def endpoint(room, suffix):
        return f"/api/live/rooms/{room['id']}/{suffix}"

    def post(self, path, body, *, owner=OWNER, client=None, **kwargs):
        headers = {"X-Test-Owner": str(owner), **kwargs.pop("headers", {})}
        response = (client or self.client).post(path, json=body, headers=headers, **kwargs)
        self.assertLess(len(response.request.content), BODY_LIMIT)
        return response

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIs(payload.get("success"), True, payload)
        return payload["data"]

    def denied(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        payload = response.json()
        self.assertIs(payload.get("success"), False, payload)
        self.assertIsInstance(payload.get("error"), str, payload)
        self.assertTrue(payload["error"])
        self.assertNotIn("data", payload)

    def room(self, *, owner=OWNER):
        return self.ok(self.post("/api/live/rooms", {
            "source": "https://www.twitch.tv/local_fixture", "name": "Fixture room",
        }, owner=owner))

    def upsert(self, room, body, *, owner=OWNER):
        result = self.ok(self.post(self.endpoint(room, "targets/upsert"), body, owner=owner))
        self.assert_public_room(result)
        return result

    def relay(self, room, enabled, target_id=None):
        body = {"enabled": enabled}
        if target_id is not None:
            body["target_id"] = target_id
        return self.ok(self.post(self.endpoint(room, "relay"), body))

    def raw(self, room, owner=OWNER):
        return self.manager.store.get("rooms", room["id"], owner)

    def targets(self, room):
        return {target["id"]: target for target in self.raw(room)["targets"]}

    def assert_public_room(self, room):
        self.assertIn("source_kind", room)
        self.assertIn("monitor_enabled", room)
        self.assertIn("relay_enabled", room)
        for key in ("owner", "play_token", "publish_token"):
            self.assertNotIn(key, room)
        for target in room["targets"]:
            self.assertEqual(set(target), {"id", "name", "masked_url", "configured", "enabled"})
            self.assertIs(target["configured"], True)
            self.assertIsInstance(target["enabled"], bool)
            self.assertEqual(target["masked_url"], "rtmps://relay.example.test/***")
        private = self.manager.store.get("rooms", room["id"])
        text = json.dumps(room)
        for key in ("play_token", "publish_token"):
            self.assertNotIn(private[key], text)
        for target in private["targets"]:
            self.assert_secret_absent(text, target["url"])

    def assert_secret_absent(self, text, url):
        parsed = urlsplit(url)
        for secret in (url, parsed.username, parsed.password, parsed.path, parsed.query):
            if secret:
                self.assertNotIn(secret, text)

    def overlap(self, room, first, second):
        """Pause the first durable read until the other request contends.

        The real RLock is retained. Observing its acquisition avoids sleeps and
        barriers inside a held lock. If a mutation loses its lock, the second
        request can save/finish first and final-state assertions expose the loss.
        """
        read_ready, release, contending = threading.Event(), threading.Event(), threading.Event()
        paused_thread = []
        real_get, real_lock = self.manager.store.get, self.manager.lock

        def paused_get(collection, document_id, owner=None):
            value = real_get(collection, document_id, owner)
            if collection == "rooms" and document_id == room["id"] and not read_ready.is_set():
                paused_thread.append(threading.get_ident())
                read_ready.set()
                if not release.wait(5):
                    raise TimeoutError("Test did not release the paused room read")
            return value

        class ObservedLock:
            def __enter__(self):
                if read_ready.is_set() and threading.get_ident() != paused_thread[0]:
                    contending.set()
                return real_lock.__enter__()

            def __exit__(self, *args):
                return real_lock.__exit__(*args)

        def send(operation):
            suffix, body = operation
            with TestClient(self.app, base_url=ORIGIN) as client:
                return self.post(self.endpoint(room, suffix), body, client=client)

        with (
            patch.object(self.manager.store, "get", side_effect=paused_get),
            patch.object(self.manager, "lock", ObservedLock()),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first_job = pool.submit(send, first)
            try:
                self.assertTrue(read_ready.wait(5), "First request did not read the room")
                second_job = pool.submit(send, second)
                second_job.add_done_callback(lambda _job: contending.set())
                self.assertTrue(contending.wait(5), "Second request did not overlap the paused edit")
            finally:
                release.set()
            results = [self.ok(job.result(timeout=5)) for job in (first_job, second_job)]
        for result in results:
            self.assert_public_room(result)
        return results

    def test_upsert_and_delete_are_owner_scoped_and_return_no_foreign_secrets(self):
        mine, theirs = self.room(), self.room(owner=OTHER)
        mine = self.upsert(mine, self.target(1))
        theirs = self.upsert(theirs, self.target(2), owner=OTHER)
        before = self.manager.store.list("rooms")
        for room, owner in ((mine, OTHER), (theirs, OWNER)):
            target_id = room["targets"][0]["id"]
            for suffix, body in (
                ("targets/upsert", self.target(3)),
                ("targets/upsert", {"id": target_id, **self.target(4), "owner": owner}),
                (f"targets/{target_id}/delete", {}),
            ):
                with self.subTest(owner=owner, suffix=suffix):
                    response = self.post(self.endpoint(room, suffix), body, owner=owner)
                    self.denied(response, 404)
                    for private in (self.target(1), self.target(2)):
                        self.assert_secret_absent(response.text, private["url"])
        self.assertEqual(self.manager.store.list("rooms"), before)
        for owner, expected in ((OWNER, mine), (OTHER, theirs)):
            snapshot = self.ok(self.client.get("/api/live/workspace", headers={"X-Test-Owner": str(owner)}))
            self.assertEqual([room["id"] for room in snapshot["rooms"]], [expected["id"]])
            self.assert_public_room(snapshot["rooms"][0])

    def test_target_ids_cannot_move_or_delete_targets_from_another_room(self):
        first, second = self.room(), self.upsert(self.room(), self.target())
        target_id = second["targets"][0]["id"]
        before = self.manager.store.list("rooms")
        for suffix, body in (
            ("targets/upsert", {"id": target_id, **self.target(1)}),
            (f"targets/{target_id}/delete", {}),
        ):
            self.denied(self.post(self.endpoint(first, suffix), body), 404)
        self.assertEqual(self.manager.store.list("rooms"), before)

    def test_target_mutations_require_authentication_and_same_origin(self):
        room = self.upsert(self.room(), self.target())
        target_id = room["targets"][0]["id"]
        before = self.raw(room)
        for suffix, body in (
            ("targets/upsert", {"id": target_id, "name": "Forged"}),
            (f"targets/{target_id}/delete", {}),
        ):
            path = self.endpoint(room, suffix)
            self.denied(self.client.post(path, json=body), 401)
            self.denied(self.post(path, body, headers={"Origin": "https://foreign.example.test"}), 403)
        self.assertEqual(self.raw(room), before)
        accepted = self.ok(self.post(self.endpoint(room, "targets/upsert"),
                                     {"id": target_id, "name": "Same origin"}, headers={"Origin": ORIGIN}))
        self.assertEqual(accepted["targets"][0]["name"], "Same origin")
        self.assert_public_room(accepted)

    def test_omitted_empty_and_masked_urls_preserve_secret_and_enabled_by_id(self):
        room = self.upsert(self.upsert(self.room(), self.target()), self.target(1))
        target_id, untouched_id = [target["id"] for target in room["targets"]]
        original_url = self.target()["url"]
        untouched = self.targets(room)[untouched_id]
        for enabled in (True, False):
            self.relay(room, enabled, target_id)
            for index, url_fields in enumerate(({}, {"url": ""}, {"url": None}, {"url": room["targets"][0]["masked_url"]})):
                with self.subTest(enabled=enabled, url_fields=url_fields):
                    name = f"Renamed {enabled} {index}"
                    result = self.upsert(room, {"id": target_id, "name": name, **url_fields})
                    saved = self.targets(room)
                    self.assertEqual(list(saved), [target_id, untouched_id])
                    self.assertEqual(saved[target_id], {"id": target_id, "name": name, "url": original_url, "enabled": enabled})
                    self.assertEqual(saved[untouched_id], untouched)
                    self.assertIs(result["relay_enabled"], enabled)

    def test_rotating_one_url_and_adding_a_target_preserve_other_fields_and_relay(self):
        room = self.upsert(self.upsert(self.room(), self.target()), self.target(1))
        first_id, second_id = [target["id"] for target in room["targets"]]
        self.relay(room, True, first_id)
        before = self.raw(room)
        replacement = self.target(9)["url"]
        result = self.upsert(room, {"id": first_id, "url": replacement})
        saved = self.targets(room)
        self.assertEqual(saved[first_id], {**before["targets"][0], "url": replacement})
        self.assertEqual(saved[second_id], before["targets"][1])
        added = self.upsert(room, self.target(2))
        self.assertEqual([target["id"] for target in added["targets"][:2]], [first_id, second_id])
        self.assertEqual([target["enabled"] for target in added["targets"]], [True, False, False])
        for key in ("owner", "play_token", "publish_token", "created_at", "monitor_enabled", "record_enabled", "quality"):
            self.assertEqual(self.raw(room)[key], before[key])
        self.assert_secret_absent(json.dumps(result), self.target()["url"])

    def test_delete_returns_public_room_and_preserves_survivor_credentials_and_enabled(self):
        room = self.upsert(self.upsert(self.room(), self.target()), self.target(1))
        first_id, survivor_id = [target["id"] for target in room["targets"]]
        self.relay(room, True)
        before = self.raw(room)
        result = self.ok(self.post(self.endpoint(room, f"targets/{first_id}/delete"), {}))
        self.assert_public_room(result)
        self.assertEqual(result["id"], room["id"])
        self.assertEqual(self.raw(room)["targets"], [before["targets"][1]])
        self.assertIs(result["relay_enabled"], True)
        self.assert_secret_absent(json.dumps(result), self.target()["url"])
        empty = self.ok(self.post(self.endpoint(room, f"targets/{survivor_id}/delete"), {}))
        self.assert_public_room(empty)
        self.assertEqual(empty["targets"], [])
        self.assertIs(empty["relay_enabled"], False)
        self.assertIs(empty["monitor_enabled"], True)
        self.assertIs(empty["record_enabled"], False)
        self.denied(self.post(self.endpoint(room, f"targets/{first_id}/delete"), {}), 404)
        self.reopen()
        self.assertEqual(self.raw(room)["targets"], [])

    def test_129_targets_are_added_individually_below_32kib_and_persist(self):
        room = self.room()
        expected, request_sizes = {}, []
        for index in range(129):
            body = self.target(index, padding=400)
            response = self.post(self.endpoint(room, "targets/upsert"), body)
            request_sizes.append(len(response.request.content))
            self.assertEqual(json.loads(response.request.content), body)
            result = self.ok(response)
            self.assertEqual(len(result["targets"]), index + 1)
            self.assert_public_room(result)
            target_id = result["targets"][-1]["id"]
            self.assertNotIn(target_id, expected)
            expected[target_id] = {"id": target_id, **body, "enabled": False}
        self.assertGreater(sum(request_sizes), BODY_LIMIT)
        self.assertLess(max(request_sizes), BODY_LIMIT)
        self.assertEqual(self.targets(room), expected)
        enabled_id = next(iter(expected))
        self.relay(room, True, enabled_id)
        self.upsert(room, {"id": enabled_id, "name": "Persisted rename"})
        expected[enabled_id].update(name="Persisted rename", enabled=True)
        self.reopen()
        self.assertEqual(self.targets(room), expected)
        snapshot = self.ok(self.client.get("/api/live/workspace", headers={"X-Test-Owner": str(OWNER)}))
        self.assertEqual(len(snapshot["rooms"][0]["targets"]), 129)
        self.assert_public_room(snapshot["rooms"][0])

    def test_invalid_upserts_and_missing_deletes_leave_the_room_unchanged(self):
        room = self.upsert(self.room(), self.target())
        target_id = room["targets"][0]["id"]
        before = self.raw(room)
        cases = (
            ({"name": "Missing URL"}, 422),
            ({"name": "Masked new target", "url": room["targets"][0]["masked_url"]}, 422),
            ({"name": "Invalid", "url": "https://relay.example.test/secret"}, 422),
            ({"id": "invalid-id", **self.target(1)}, 422),
            ({"id": uuid.uuid4().hex, **self.target(1)}, 404),
            ({"id": target_id, "name": "x" * 201}, 422),
            ({"id": target_id, "url": "rtmps://relay.example.test/secret token=private"}, 422),
        )
        for body, status in cases:
            with self.subTest(body=body):
                self.denied(self.post(self.endpoint(room, "targets/upsert"), body), status)
                self.assertEqual(self.raw(room), before)
        self.denied(self.post(self.endpoint(room, f"targets/{uuid.uuid4().hex}/delete"), {}), 404)
        self.assertEqual(self.raw(room), before)

    def test_non_object_and_malformed_json_keep_error_envelopes_on_both_routes(self):
        room = self.upsert(self.room(), self.target())
        before = self.raw(room)
        for suffix in ("targets/upsert", f"targets/{room['targets'][0]['id']}/delete"):
            path = self.endpoint(room, suffix)
            for body in ([], True, None, "text"):
                with self.subTest(suffix=suffix, body=body):
                    self.denied(self.post(path, body), 400)
            response = self.client.post(path, content="{broken", headers={"Content-Type": "application/json", "X-Test-Owner": str(OWNER)})
            self.denied(response, 400)
        self.assertEqual(self.raw(room), before)

    def test_concurrent_additions_keep_both_targets(self):
        room = self.room()
        self.overlap(room, ("targets/upsert", self.target(1)), ("targets/upsert", self.target(2)))
        saved = self.raw(room)["targets"]
        self.assertEqual([target["url"] for target in saved], [self.target(1)["url"], self.target(2)["url"]])
        self.assertEqual(len({target["id"] for target in saved}), 2)

    def test_concurrent_add_and_relay_keep_new_target_and_enabled_in_both_orders(self):
        for relay_first in (False, True):
            with self.subTest(relay_first=relay_first):
                room = self.upsert(self.room(), self.target())
                target_id = room["targets"][0]["id"]
                operations = [("targets/upsert", self.target(1)), ("relay", {"enabled": True, "target_id": target_id})]
                self.overlap(room, *(reversed(operations) if relay_first else operations))
                saved = self.targets(room)
                self.assertEqual(len(saved), 2)
                self.assertIs(saved[target_id]["enabled"], True)
                self.assertEqual(saved[target_id]["url"], self.target()["url"])
                added = [target for key, target in saved.items() if key != target_id][0]
                self.assertEqual(added["url"], self.target(1)["url"])
                self.assertIs(added["enabled"], False)
                self.assertIs(self.raw(room)["monitor_enabled"], True)
                self.assertIs(self.raw(room)["record_enabled"], False)

    def test_concurrent_edit_and_relay_preserve_new_secret_name_and_enabled(self):
        for relay_first in (False, True):
            with self.subTest(relay_first=relay_first):
                room = self.upsert(self.room(), self.target())
                target_id = room["targets"][0]["id"]
                updated = {"id": target_id, **self.target(9)}
                operations = [("targets/upsert", updated), ("relay", {"enabled": True, "target_id": target_id})]
                self.overlap(room, *(reversed(operations) if relay_first else operations))
                self.assertEqual(self.targets(room), {target_id: {**updated, "enabled": True}})

    def test_concurrent_delete_and_relay_do_not_resurrect_removed_target_or_reset_survivor(self):
        for relay_first in (False, True):
            with self.subTest(relay_first=relay_first):
                room = self.upsert(self.upsert(self.room(), self.target()), self.target(1))
                removed_id, survivor_id = [target["id"] for target in room["targets"]]
                operations = [(f"targets/{removed_id}/delete", {}), ("relay", {"enabled": True, "target_id": survivor_id})]
                self.overlap(room, *(reversed(operations) if relay_first else operations))
                self.assertEqual(self.targets(room), {survivor_id: {"id": survivor_id, **self.target(1), "enabled": True}})

    def test_concurrent_bulk_targets_and_relay_preserve_renames_and_enabled(self):
        for relay_first in (False, True):
            with self.subTest(relay_first=relay_first):
                room = self.upsert(self.room(), self.target())
                target_id = room["targets"][0]["id"]
                operations = [
                    ("targets", {"targets": [{"id": target_id, "name": "Bulk rename"}]}),
                    ("relay", {"enabled": True, "target_id": target_id}),
                ]
                self.overlap(room, *(reversed(operations) if relay_first else operations))
                self.assertEqual(self.targets(room), {target_id: {"id": target_id, "name": "Bulk rename",
                                                                 "url": self.target()["url"], "enabled": True}})


if __name__ == "__main__":
    unittest.main()
