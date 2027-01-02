from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from backend.live_store import LiveStore


_REPO = Path(__file__).resolve().parents[1]
_COLLECTIONS = ("rooms", "replays", "pushes", "obs", "settings")


class LiveStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "nested" / "live"
        self.store = self.open_store()

    def open_store(self):
        store = LiveStore(self.root)
        self.addCleanup(store.close)
        return store

    def run_python(self, script: str, *args: str):
        return subprocess.run(
            [sys.executable, "-c", script, str(self.root), *args],
            cwd=_REPO, capture_output=True, text=True, check=True, timeout=30,
        )

    def test_collections_crud_and_independent_namespaces(self):
        for collection in _COLLECTIONS:
            with self.subTest(collection=collection):
                self.assertEqual(self.store.list(collection, owner=0), [])
                self.assertIsNone(self.store.get(collection, "missing", owner=0))
                saved = self.store.save(collection, {"id": "shared-id", "name": collection}, owner=0)
                self.assertEqual(self.store.get(collection, "shared-id", owner=0), saved)
                self.assertEqual(self.store.list(collection, owner=0), [saved])
                generated = self.store.save(collection, {"name": "allocated"}, owner=0)
                self.assertIsInstance(generated["id"], str)
                self.assertTrue(generated["id"])
                self.assertNotEqual(generated["id"], saved["id"])
                self.assertEqual(self.store.delete(collection, generated["id"], owner=0), generated)
                self.assertIsNone(self.store.delete(collection, generated["id"], owner=0))
        self.assertEqual(sum(len(self.store.list(c)) for c in _COLLECTIONS), len(_COLLECTIONS))

    def test_merge_preserves_fields_and_protects_metadata(self):
        with patch("backend.live_store.time.time", return_value=1000.25):
            saved = self.store.save("rooms", {
                "id": "room", "owner": {"forged": True},
                "created_at": ["bad"], "updated_at": object(),
                "name": "直播间", "record_enabled": True,
                "detail": {"title": "old", "formats": ["hd"]},
            }, owner=7)
        self.assertEqual((saved["owner"], saved["created_at"], saved["updated_at"]), (7, 1000.25, 1000.25))
        with patch("backend.live_store.time.time", return_value=1010.75):
            merged = self.store.save("rooms", {
                "id": saved["id"], "owner": -1, "created_at": None,
                "updated_at": "fake", "detail": {"title": "new"}, "error": None,
            }, owner=7)
        self.assertEqual(merged, {
            **saved, "detail": {"title": "new"}, "error": None, "updated_at": 1010.75,
        })
        self.assertEqual(self.store.get("rooms", "room", owner=7), merged)

    def test_account_isolation_and_internal_maintenance(self):
        zero = self.store.save("rooms", {"id": "zero", "token": "zero-private"}, owner=0)
        other = self.store.save("rooms", {"id": "other", "token": "other-private"}, owner=9)
        self.assertEqual(self.store.list("rooms", owner=0), [zero])
        self.assertEqual(self.store.list("rooms", owner=9), [other])
        self.assertEqual(self.store.list("rooms", owner=8), [])
        self.assertIsNone(self.store.get("rooms", "other", owner=0))
        self.assertIsNone(self.store.delete("rooms", "other", owner=0))
        for claimed_owner in (0, 9, None, {"id": 0}):
            with self.subTest(claimed_owner=claimed_owner), self.assertRaises(PermissionError):
                self.store.save("rooms", {"id": "other", "owner": claimed_owner, "token": "stolen"}, owner=0)
        self.assertEqual(self.store.get("rooms", "other", owner=9), other)
        self.assertEqual(self.store.list("rooms"), [zero, other])
        self.assertEqual(self.store.get("rooms", "other"), other)
        self.assertEqual(self.store.delete("rooms", "other"), other)
        self.assertEqual(self.store.list("rooms"), [zero])

    def test_persistence_after_close_and_restart(self):
        saved = [self.store.save(c, {"name": c, "targets": [{"url": "rtmps://example.test/private"}]}, owner=i)
                 for i, c in enumerate(_COLLECTIONS)]
        removed = self.store.save("rooms", {"name": "deleted"}, owner=0)
        self.store.delete("rooms", removed["id"], owner=0)
        self.store.close()
        reopened = self.open_store()
        self.assertEqual(reopened.root, self.root)
        for i, (collection, expected) in enumerate(zip(_COLLECTIONS, saved)):
            with self.subTest(collection=collection):
                self.assertEqual(reopened.list(collection, owner=i), [expected])
                self.assertIsNone(reopened.get(collection, expected["id"], owner=i + 1))
        reopened.close()
        result = self.run_python(
            "from backend.live_store import LiveStore\n"
            "from pathlib import Path\nimport json, sys\n"
            "store = LiveStore(Path(sys.argv[1]))\n"
            "print(json.dumps({c: store.list(c) for c in " + repr(_COLLECTIONS) + "}))\n"
            "store.close()\n"
        )
        self.assertEqual(json.loads(result.stdout), {c: [d] for c, d in zip(_COLLECTIONS, saved)})

    def test_committed_write_survives_abrupt_process_exit(self):
        self.store.close()
        self.run_python(
            "from backend.live_store import LiveStore\n"
            "from pathlib import Path\nimport os, sys\n"
            "store = LiveStore(Path(sys.argv[1]))\n"
            "store.save('replays', {'id': 'finished', 'bytes': 1234}, owner=6)\n"
            "os._exit(0)\n"
        )
        reopened = self.open_store()
        self.assertEqual(reopened.get("replays", "finished", owner=6)["bytes"], 1234)
        self.assertIsNone(reopened.get("replays", "finished", owner=0))

    def test_returned_documents_and_input_do_not_alias_storage(self):
        source = {"detail": {"formats": [{"name": "original"}]}}
        saved = self.store.save("rooms", source, owner=1)
        self.assertNotIn("id", source)
        source["detail"]["formats"][0]["name"] = "input mutation"
        saved["detail"]["formats"][0]["name"] = "save result mutation"
        fetched = self.store.get("rooms", saved["id"], owner=1)
        fetched["detail"]["formats"][0]["name"] = "get result mutation"
        listed = self.store.list("rooms", owner=1)
        self.assertEqual(listed[0]["detail"]["formats"][0]["name"], "original")
        listed[0]["detail"] = None
        self.assertEqual(self.store.get("rooms", saved["id"], owner=1)["detail"],
                         {"formats": [{"name": "original"}]})

    def test_invalid_owners_never_become_unscoped(self):
        saved = self.store.save("settings", {"id": "private"}, owner=0)
        for owner in (-1, True, False, 0.0, "0", [], {}):
            operations = (
                lambda: self.store.list("settings", owner=owner),
                lambda: self.store.get("settings", "private", owner=owner),
                lambda: self.store.delete("settings", "private", owner=owner),
                lambda: self.store.save("settings", {"id": "private"}, owner=owner),
            )
            for operation in operations:
                with self.subTest(owner=owner, operation=operation), self.assertRaises(ValueError):
                    operation()
        with self.assertRaises(ValueError):
            self.store.save("settings", {}, owner=None)
        self.assertEqual(self.store.list("settings", owner=0), [saved])
        large_owner = 2 ** 80
        large = self.store.save("settings", {}, owner=large_owner)
        self.assertEqual(self.store.list("settings", owner=large_owner), [large])
        self.assertEqual(large["owner"], large_owner)

    def test_collection_allowlist_and_sql_values(self):
        for collection in ("", "Rooms", "sqlite_master", "rooms; DROP TABLE documents; --", None, [], {}):
            operations = (
                lambda: self.store.list(collection),
                lambda: self.store.get(collection, "id"),
                lambda: self.store.delete(collection, "id"),
                lambda: self.store.save(collection, {}, owner=0),
            )
            for operation in operations:
                with self.subTest(collection=collection, operation=operation), self.assertRaises(ValueError):
                    operation()
        id = "'; DROP TABLE documents; --"
        saved = self.store.save("rooms", {"id": id, "name": "? ' Unicode 房间"}, owner=0)
        self.assertEqual(self.store.get("rooms", id, owner=0), saved)
        self.assertEqual(self.store.delete("rooms", id, owner=0), saved)
        self.assertTrue(self.store.save("rooms", {}, owner=0)["id"])

    def test_rejects_non_objects_and_invalid_ids_without_changes(self):
        saved = self.store.save("obs", {"id": "profile", "password": "private"}, owner=5)
        for document in (None, [], [["id", "profile"]], "profile", 1, True):
            with self.subTest(document=document), self.assertRaises(ValueError):
                self.store.save("obs", document, owner=5)
        for id in (True, 0, [], {}, ["profile"]):
            for operation in (
                lambda: self.store.save("obs", {"id": id}, owner=5),
                lambda: self.store.get("obs", id, owner=5),
                lambda: self.store.delete("obs", id, owner=5),
            ):
                with self.subTest(id=id), self.assertRaises(ValueError):
                    operation()
        self.assertEqual(self.store.list("obs", owner=5), [saved])
        for missing_id in (None, ""):
            allocated = self.store.save("obs", {"id": missing_id}, owner=5)
            self.assertIsInstance(allocated["id"], str)
            self.assertTrue(allocated["id"])

    def test_bad_json_update_rolls_back_and_does_not_poison_connection(self):
        saved = self.store.save("pushes", {"id": "push", "name": "kept"}, owner=1)
        circular = []
        circular.append(circular)
        for value in (object(), float("nan"), float("inf"), circular):
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                self.store.save("pushes", {"id": "push", "name": "lost", "bad": value}, owner=1)
            self.assertEqual(self.store.get("pushes", "push", owner=1), saved)
        self.assertEqual(self.store.save("pushes", {"id": "push", "name": "changed"}, owner=1)["name"],
                         "changed")

    def test_damaged_payloads_keep_trusted_identity_and_can_be_repaired(self):
        saved = self.store.save("rooms", {"id": "room", "name": "original"}, owner=3)
        for raw in ("{broken", "null", "[]", '"text"', "3", "true",
                    '{"owner":0,"id":"forged","created_at":{},"updated_at":[],"kept":true}'):
            with self.subTest(raw=raw):
                with sqlite3.connect(self.store.path) as db:
                    db.execute("UPDATE documents SET document=? WHERE collection=? AND id=?", (raw, "rooms", "room"))
                fetched = self.store.get("rooms", "room", owner=3)
                for key in ("id", "owner", "created_at", "updated_at"):
                    self.assertEqual(fetched[key], saved[key])
                self.assertIsNone(self.store.get("rooms", "room", owner=0))
                self.assertEqual(self.store.list("rooms", owner=3), [fetched])
                repaired = self.store.save("rooms", {"id": "room", "name": "repaired"}, owner=3)
                self.assertEqual(repaired["name"], "repaired")
                self.assertEqual(repaired["owner"], 3)
                saved = repaired

    def test_concurrent_thread_merges_on_shared_connection(self):
        saved = self.store.save("rooms", {"id": "shared", "name": "kept"}, owner=4)
        count = 12
        barrier = threading.Barrier(count, timeout=10)

        def update(index):
            barrier.wait()
            return self.store.save("rooms", {"id": "shared", f"field_{index}": index}, owner=4)

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(update, range(count)))
        final = self.store.get("rooms", "shared", owner=4)
        self.assertEqual(final, {**saved, **{f"field_{i}": i for i in range(count)},
                                 "updated_at": final["updated_at"]})
        self.assertTrue(all(result["owner"] == 4 for result in results))

    def test_concurrent_process_merges_and_owner_conflicts(self):
        self.store.save("rooms", {"id": "shared", "name": "kept"}, owner=2)
        self.store.save("rooms", {"id": "private", "secret": "owner-only"}, owner=0)
        script = (
            "from backend.live_store import LiveStore\n"
            "from pathlib import Path\nimport sys\n"
            "store = LiveStore(Path(sys.argv[1]))\n"
            "for n in range(12):\n"
            "    store.save('rooms', {'id': 'shared', 'worker_' + sys.argv[2] + '_' + str(n): n}, owner=2)\n"
            "try:\n"
            "    store.save('rooms', {'id': 'private', 'secret': 'stolen'}, owner=2)\n"
            "except PermissionError:\n    pass\n"
            "else:\n    raise AssertionError('cross-owner write accepted')\n"
            "store.close()\n"
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: self.run_python(script, str(i)), range(4)))
        final = self.store.get("rooms", "shared", owner=2)
        for worker in range(4):
            for n in range(12):
                self.assertEqual(final[f"worker_{worker}_{n}"], n)
        self.assertEqual(final["name"], "kept")
        self.assertEqual(self.store.get("rooms", "private", owner=0)["secret"], "owner-only")

    def test_concurrent_first_open_and_account_claim_have_one_winner(self):
        root = self.root / "fresh"
        count = 8
        barrier = threading.Barrier(count, timeout=10)

        def claim(owner):
            barrier.wait()
            store = LiveStore(root)
            try:
                try:
                    return store.save("rooms", {"id": "claimed", "name": f"owner-{owner}"}, owner=owner)
                except PermissionError:
                    return None
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(claim, range(count)))
        winners = [document for document in results if document is not None]
        self.assertEqual(len(winners), 1)
        store = LiveStore(root)
        self.addCleanup(store.close)
        self.assertEqual(store.list("rooms"), winners)
        for owner in range(count):
            self.assertEqual(store.list("rooms", owner=owner), winners if owner == winners[0]["owner"] else [])

    def test_concurrent_delete_returns_the_document_exactly_once(self):
        saved = self.store.save("replays", {"id": "finished", "filename": "safe.mkv"}, owner=1)
        stores = [self.open_store() for _ in range(6)]
        barrier = threading.Barrier(len(stores), timeout=10)

        def remove(store):
            barrier.wait()
            return store.delete("replays", "finished", owner=1)

        with ThreadPoolExecutor(max_workers=len(stores)) as pool:
            results = list(pool.map(remove, stores))
        self.assertEqual([document for document in results if document is not None], [saved])
        self.assertEqual(self.store.list("replays", owner=1), [])

    def test_list_returns_all_documents_without_a_business_cap(self):
        for n in range(125):
            self.store.save("replays", {"id": str(n), "sequence": n}, owner=n % 2)
        self.assertEqual(len(self.store.list("replays")), 125)
        self.assertEqual({d["sequence"] for d in self.store.list("replays", owner=0)}, set(range(0, 125, 2)))

    @unittest.skipUnless(os.name == "posix", "POSIX permission modes")
    def test_private_modes_and_reopen_hardening(self):
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.store.save("obs", {"id": "secret", "password": "private"}, owner=0)
        for path in self.root.glob("live.sqlite3*"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, str(path))
        self.store.close()
        self.root.chmod(0o777)
        (self.root / "live.sqlite3").chmod(0o666)
        reopened = self.open_store()
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(reopened.path.stat().st_mode), 0o600)
        self.assertEqual(reopened.get("obs", "secret", owner=0)["password"], "private")

    @unittest.skipUnless(os.name == "posix", "POSIX permission modes")
    def test_new_files_are_private_even_with_permissive_umask(self):
        self.store.close()
        result = self.run_python(
            "from backend.live_store import LiveStore\n"
            "from pathlib import Path\nimport json, os, stat, sys\n"
            "os.umask(0)\nroot = Path(sys.argv[1]) / 'new'\nstore = LiveStore(root)\n"
            "store.save('settings', {'secret': 'private'}, owner=0)\n"
            "print(json.dumps([stat.S_IMODE(root.stat().st_mode), "
            "*[stat.S_IMODE(p.stat().st_mode) for p in root.glob('live.sqlite3*')]]))\n"
            "store.close()\n"
        )
        modes = json.loads(result.stdout)
        self.assertEqual(modes[0], 0o700)
        self.assertGreater(len(modes), 1)
        self.assertTrue(all(mode == 0o600 for mode in modes[1:]), modes)

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "Symbolic links")
    def test_storage_symlinks_are_not_followed_or_chmodded(self):
        self.store.close()
        target = self.tmp / "target"
        target.mkdir(mode=0o755)
        link = self.tmp / "directory-link"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            LiveStore(link)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        target_file = target / "untouched"
        target_file.write_text("keep")
        target_file.chmod(0o644)
        db_path = self.root / "live.sqlite3"
        db_path.unlink()
        db_path.symlink_to(target_file)
        with self.assertRaises(ValueError):
            LiveStore(self.root)
        self.assertEqual(target_file.read_text(), "keep")
        self.assertEqual(stat.S_IMODE(target_file.stat().st_mode), 0o644)

    def test_close_is_idempotent_and_fails_closed(self):
        self.store.close()
        self.store.close()
        for operation in (
            lambda: self.store.list("rooms"),
            lambda: self.store.get("rooms", "id", owner=0),
            lambda: self.store.save("rooms", {}, owner=0),
            lambda: self.store.delete("rooms", "id", owner=0),
        ):
            with self.assertRaises(RuntimeError):
                operation()
        self.assertEqual(self.open_store().list("rooms"), [])
