from __future__ import annotations

from contextlib import ExitStack
import json
import threading
import time
import traceback
import unittest
from unittest.mock import patch

from backend import live_obs

try:
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import serve
except ImportError:
    serve = None
    ConnectionClosed = OSError


_PASSWORD = "OBS test password 密码"
_AUTHENTICATION = "l4I7rK7aghUW/zy8KMDimyTwTcnXjlRR32SOyOo5Yeg="
_DEFAULT = object()
_MEDIA_URL = "http://127.0.0.1/private/hls.m3u8?token=private-media-token"


class FakeObs:
    """A real local WebSocket endpoint speaking only the documented OBS RPCs."""

    def __init__(
        self, *, authenticated=False, responses=None, on_request=None,
        hello=_DEFAULT, identified=_DEFAULT, stall="",
    ):
        self.authenticated = authenticated
        self.responses = responses or {}
        self.on_request = on_request
        self.hello = {"op": 0, "d": {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1}}
        if authenticated:
            self.hello["d"]["authentication"] = {
                "salt": "b2JzLXRlc3Qtc2FsdA==",
                "challenge": "b2JzLXRlc3QtY2hhbGxlbmdl",
            }
        if hello is not _DEFAULT:
            self.hello = hello
        self.identified = {"op": 2, "d": {"negotiatedRpcVersion": 1}}
        if identified is not _DEFAULT:
            self.identified = identified
        self.stall = stall
        self.requests = []
        self.identifications = []
        self.connections = []
        self.errors = []
        self.stopping = threading.Event()
        self.disconnected = threading.Event()

    def __enter__(self):
        self.server = serve(
            self._handle, "127.0.0.1", 0, subprotocols=["obswebsocket.json"],
            compression=None, ping_interval=None, close_timeout=0.1, open_timeout=2,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}/private?token=obs-url-secret"
        return self

    def __exit__(self, exc_type, *_exc):
        self.stopping.set()
        for connection in self.connections:
            connection.close()
        self.server.shutdown()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            raise AssertionError("Fake OBS listener did not stop")
        if self.connections and not self.disconnected.wait(2):
            raise AssertionError("Fake OBS handler did not stop")
        if exc_type is None and self.errors:
            raise AssertionError(self.errors)

    @staticmethod
    def send(connection, packet):
        connection.send(packet if isinstance(packet, (str, bytes)) else json.dumps(packet))

    @staticmethod
    def response(request, data=_DEFAULT, *, result=True, code=100, comment=None):
        packet = {"op": 7, "d": {
            "requestType": request["requestType"], "requestId": request["requestId"],
            "requestStatus": {"result": result, "code": code},
        }}
        if data is not _DEFAULT:
            packet["d"]["responseData"] = data
        if comment is not None:
            packet["d"]["requestStatus"]["comment"] = comment
        return packet

    def _handle(self, connection):
        self.connections.append(connection)
        try:
            if self.stall == "hello":
                self.stopping.wait(2)
                return
            self.send(connection, self.hello)
            identify = json.loads(connection.recv(timeout=2))
            self.identifications.append(identify)
            assert identify["op"] == 1
            assert identify["d"]["rpcVersion"] == 1
            assert identify["d"]["eventSubscriptions"] == 0
            if self.authenticated and identify["d"].get("authentication") != _AUTHENTICATION:
                connection.close(code=4009, reason="password invalid ws://private/?token=close-secret")
                return
            if self.stall == "identify":
                self.stopping.wait(2)
                return
            self.send(connection, self.identified)
            while not self.stopping.is_set():
                packet = json.loads(connection.recv(timeout=2))
                assert packet["op"] == 6
                request = packet["d"]
                assert isinstance(request["requestType"], str)
                assert isinstance(request["requestId"], str) and request["requestId"]
                assert "requestData" not in request or isinstance(request["requestData"], dict)
                self.requests.append(request)
                if self.stall == "request":
                    self.stopping.wait(2)
                    return
                if self.on_request is not None:
                    self.on_request(connection, request)
                else:
                    self.send(connection, self.response(request, self.responses.get(request["requestType"], _DEFAULT)))
        except ConnectionClosed:
            pass
        except Exception as error:
            self.errors.append(repr(error))
        finally:
            self.disconnected.set()


@unittest.skipIf(serve is None, "local fake WebSocket tests need websockets >= 11")
class ObsClientTests(unittest.TestCase):
    def assert_safe_error(self, error):
        rendered = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        for secret in (_PASSWORD, "private-media-token", "obs-url-secret", "close-secret", "ws://", "http://"):
            self.assertNotIn(secret, str(error))
        # Traceback source lines can contain test URLs; exception chains must not.
        self.assertNotIn("RuntimeError: underlying-transport-secret", rendered)

    def test_authentication_and_no_plaintext_password(self):
        with FakeObs(authenticated=True, responses={"GetVersion": {"rpcVersion": 1}}) as server:
            with live_obs.ObsClient(server.url, _PASSWORD) as client:
                self.assertEqual(client.request(type="GetVersion"), {"rpcVersion": 1})
            self.assertTrue(server.disconnected.wait(1))
        identify = server.identifications[0]
        self.assertEqual(identify["d"]["authentication"], _AUTHENTICATION)
        self.assertNotIn(_PASSWORD, json.dumps(identify, ensure_ascii=False))
        self.assertEqual([r["requestType"] for r in server.requests], ["GetVersion"])

    def test_no_authentication_and_idempotent_close(self):
        with FakeObs() as server:
            client = live_obs.ObsClient(server.url, _PASSWORD)
            self.assertEqual(client.request("StartStream"), {})
            client.close()
            client.close()
            with self.assertRaisesRegex(live_obs.ObsError, "closed"):
                client.request("GetVersion")
        self.assertNotIn("authentication", server.identifications[0]["d"])
        self.assertNotIn("requestData", server.requests[0])

    def test_empty_request_data_is_transmitted_and_ids_are_unique(self):
        with FakeObs() as server, live_obs.ObsClient(server.url) as client:
            client.request("First", {})
            client.request("Second", {"nested": {"value": [1, True, "媒体"]}})
        self.assertEqual(server.requests[0]["requestData"], {})
        self.assertNotEqual(server.requests[0]["requestId"], server.requests[1]["requestId"])
        self.assertEqual(server.requests[1]["requestData"]["nested"]["value"], [1, True, "媒体"])

    def test_wrong_password_raises_without_echoing_close_reason(self):
        with FakeObs(authenticated=True) as server:
            with self.assertRaises(live_obs.ObsError) as raised:
                live_obs.ObsClient(server.url, "wrong password")
            self.assert_safe_error(raised.exception)
            self.assertTrue(server.disconnected.wait(1))
        self.assertEqual(server.requests, [])

    def test_peer_close_releases_the_underlying_socket(self):
        def respond(connection, _request):
            connection.close(code=4000, reason="ws://private/?token=close-secret")

        for fallback in (False, True):
            with self.subTest(fallback=fallback), ExitStack() as stack:
                if fallback:
                    if live_obs._sync_connect is None:
                        continue
                    stack.enter_context(patch.object(live_obs, "_websocket", None))
                server = stack.enter_context(FakeObs(on_request=respond))
                client = stack.enter_context(live_obs.ObsClient(server.url))
                sock = client._ws.sock if client._uses_websocket else client._ws.socket
                with self.assertRaises(live_obs.ObsError) as raised:
                    client.request("GetVersion")
                self.assert_safe_error(raised.exception)
                self.assertEqual(sock.fileno(), -1)

    def test_events_and_other_request_ids_do_not_replace_the_response(self):
        def respond(connection, request):
            FakeObs.send(connection, {"op": 5, "d": {"eventType": "StreamStateChanged", "eventIntent": 64}})
            unrelated = FakeObs.response(request, {"wrong": True})
            unrelated["d"]["requestId"] = "another-request"
            FakeObs.send(connection, unrelated)
            FakeObs.send(connection, FakeObs.response(request, {"outputActive": True}))

        with FakeObs(on_request=respond) as server, live_obs.ObsClient(server.url) as client:
            self.assertEqual(client.request("GetStreamStatus"), {"outputActive": True})

    def test_request_error_is_redacted_and_connection_remains_usable(self):
        def respond(connection, request):
            if request["requestType"] == "StartStream":
                packet = FakeObs.response(
                    request, result=False, code=500, comment=f"{_PASSWORD} {_MEDIA_URL}",
                )
            else:
                packet = FakeObs.response(request, {"outputActive": False})
            FakeObs.send(connection, packet)

        with FakeObs(on_request=respond) as server, live_obs.ObsClient(server.url) as client:
            with self.assertRaises(live_obs.ObsError) as raised:
                client.request("StartStream", {"value": _MEDIA_URL})
            self.assertEqual(raised.exception.code, 500)
            self.assertIn("500", str(raised.exception))
            self.assert_safe_error(raised.exception)
            self.assertEqual(client.request("GetStreamStatus"), {"outputActive": False})

    def test_malformed_handshake_is_rejected_and_closed(self):
        cases = [
            {"hello": "not JSON"}, {"hello": []}, {"hello": {"op": 0}},
            {"hello": {"op": False, "d": {}}},
            {"hello": {"op": 2, "d": {"negotiatedRpcVersion": 1}}},
            {"hello": {"op": 0, "d": {"rpcVersion": True}}},
            {"hello": {"op": 0, "d": {"rpcVersion": 0}}},
            {"hello": {"op": 0, "d": {"rpcVersion": 1, "authentication": None}}},
            {"hello": {"op": 0, "d": {"rpcVersion": 1, "authentication": {"salt": "x"}}}},
            {"identified": {"op": 2, "d": {"negotiatedRpcVersion": 2}}},
            {"identified": {"op": 2, "d": {"negotiatedRpcVersion": 1.0}}},
        ]
        for options in cases:
            with self.subTest(options=options), FakeObs(**options) as server:
                with self.assertRaises(live_obs.ObsError) as raised:
                    live_obs.ObsClient(server.url, _PASSWORD)
                self.assert_safe_error(raised.exception)
                self.assertTrue(server.disconnected.wait(1))

    def test_malformed_responses_are_rejected(self):
        def bad_type(packet):
            packet["d"]["requestType"] = "DifferentRequest"

        def bad_id(packet):
            del packet["d"]["requestId"]

        def bad_opcode(packet):
            packet["op"] = 9

        mutations = [bad_type, bad_id, bad_opcode]
        for value in (None, {}, {"result": "true", "code": 100}, {"result": True},
                      {"result": True, "code": True}, {"result": True, "code": 500},
                      {"result": False, "code": 100}, {"result": False, "code": -1}):
            mutations.append(lambda packet, value=value: packet["d"].update(requestStatus=value))
        for value in (None, [], "response URL http://private/"):
            mutations.append(lambda packet, value=value: packet["d"].update(responseData=value))
        for mutation in mutations:
            def respond(connection, request):
                packet = FakeObs.response(request)
                mutation(packet)
                FakeObs.send(connection, packet)

            with self.subTest(mutation=mutation), FakeObs(on_request=respond) as server:
                with live_obs.ObsClient(server.url) as client:
                    with self.assertRaises(live_obs.ObsError) as raised:
                        client.request("GetVersion")
                    self.assert_safe_error(raised.exception)
                    with self.assertRaisesRegex(live_obs.ObsError, "closed"):
                        client.request("GetVersion")

    def test_binary_and_invalid_json_responses_are_rejected(self):
        for value in (b"{}", "bad JSON", "[]", '{"op":7,"d":null}'):
            def respond(connection, _request):
                FakeObs.send(connection, value)

            with self.subTest(value=value), FakeObs(on_request=respond) as server:
                with live_obs.ObsClient(server.url) as client:
                    with self.assertRaises(live_obs.ObsError):
                        client.request("GetVersion")

    def test_timeouts_bound_hello_identification_and_requests(self):
        for stage in ("hello", "identify", "request"):
            with self.subTest(stage=stage), FakeObs(stall=stage) as server:
                with patch.object(live_obs, "_TIMEOUT", 0.12):
                    started = time.monotonic()
                    with self.assertRaisesRegex(live_obs.ObsError, "timed out"):
                        with live_obs.ObsClient(server.url) as client:
                            client.request("GetVersion")
                    self.assertLess(time.monotonic() - started, 1.5)

    def test_event_or_ping_flood_cannot_extend_request_deadline(self):
        for kind in ("event", "ping", "unrelated"):
            def respond(connection, request):
                while not server.stopping.wait(0.005):
                    if kind == "ping":
                        connection.ping()
                    elif kind == "event":
                        FakeObs.send(connection, {"op": 5, "d": {"eventType": "test", "eventIntent": 1}})
                    else:
                        packet = FakeObs.response(request)
                        packet["d"]["requestId"] = "not-ours"
                        FakeObs.send(connection, packet)

            with self.subTest(kind=kind), FakeObs(on_request=respond) as server:
                with patch.object(live_obs, "_TIMEOUT", 0.12):
                    with live_obs.ObsClient(server.url) as client:
                        started = time.monotonic()
                        with self.assertRaisesRegex(live_obs.ObsError, "timed out"):
                            client.request("GetVersion")
                        self.assertLess(time.monotonic() - started, 1.5)

    def test_concurrent_requests_on_one_connection_are_serialized(self):
        def respond(connection, request):
            FakeObs.send(connection, FakeObs.response(request, {"echo": request["requestData"]["number"]}))

        results = {}
        errors = []
        with FakeObs(on_request=respond) as server, live_obs.ObsClient(server.url) as client:
            def request(number):
                try:
                    results[number] = client.request("Echo", {"number": number})
                except Exception as error:
                    errors.append(error)

            threads = [threading.Thread(target=request, args=(number,)) for number in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, {number: {"echo": number} for number in range(6)})

    def test_partial_websocket_message_cannot_extend_request_deadline(self):
        def respond(connection, _request):
            def fragments():
                yield '{"op":7,'
                server.stopping.wait(2)
                yield '"d":{}}'

            connection.send(fragments())

        for fallback in (False, True):
            with self.subTest(fallback=fallback), ExitStack() as stack:
                if fallback:
                    if live_obs._sync_connect is None:
                        continue
                    stack.enter_context(patch.object(live_obs, "_websocket", None))
                server = stack.enter_context(FakeObs(on_request=respond))
                stack.enter_context(patch.object(live_obs, "_TIMEOUT", 0.12))
                client = stack.enter_context(live_obs.ObsClient(server.url))
                started = time.monotonic()
                with self.assertRaisesRegex(live_obs.ObsError, "timed out"):
                    client.request("GetVersion")
                self.assertLess(time.monotonic() - started, 1.5)

    def test_local_validation_does_not_send_malformed_requests(self):
        with FakeObs() as server, live_obs.ObsClient(server.url) as client:
            cyclic = {}
            cyclic["self"] = cyclic
            for request_type, data in ((None, None), ("", None), ("test", []),
                                       ("test", {"bad": object()}), ("test", cyclic),
                                       ("test", {"bad": float("nan")})):
                with self.subTest(request_type=request_type, data_type=type(data)):
                    with self.assertRaises(live_obs.ObsError):
                        client.request(request_type, data)
            client.request("Valid")
        self.assertEqual([item["requestType"] for item in server.requests], ["Valid"])

    def test_context_manager_closes_on_application_exception(self):
        with FakeObs() as server:
            with self.assertRaisesRegex(ValueError, "application failed"):
                with live_obs.ObsClient(server.url):
                    raise ValueError("application failed")
            self.assertTrue(server.disconnected.wait(1))

    def test_websockets_sync_fallback_authenticates_and_reads_status(self):
        if live_obs._sync_connect is None:
            self.skipTest("websockets synchronous client unavailable")
        responses = {"GetVersion": {"obsVersion": "30.2.2"},
                     "GetStreamStatus": {"outputActive": True},
                     "GetRecordStatus": {"outputActive": False}}
        with patch.object(live_obs, "_websocket", None):
            with FakeObs(authenticated=True, responses=responses) as server:
                result = live_obs.status(server.url, _PASSWORD)
                self.assertTrue(server.disconnected.wait(1))
        self.assertEqual(result, {"version": responses["GetVersion"],
                                  "stream": responses["GetStreamStatus"],
                                  "record": responses["GetRecordStatus"]})

    def test_websockets_sync_fallback_timeout_and_auth_failure_are_redacted(self):
        if live_obs._sync_connect is None:
            self.skipTest("websockets synchronous client unavailable")
        with patch.object(live_obs, "_websocket", None):
            with FakeObs(authenticated=True) as server:
                with self.assertRaises(live_obs.ObsError) as raised:
                    live_obs.ObsClient(server.url, "incorrect")
                self.assert_safe_error(raised.exception)
            with FakeObs(stall="request") as server, patch.object(live_obs, "_TIMEOUT", 0.12):
                with live_obs.ObsClient(server.url) as client:
                    started = time.monotonic()
                    with self.assertRaisesRegex(live_obs.ObsError, "timed out"):
                        client.request("GetVersion")
                    self.assertLess(time.monotonic() - started, 1.5)

    def test_missing_dependencies_report_an_actionable_error(self):
        with patch.object(live_obs, "_websocket", None), patch.object(live_obs, "_sync_connect", None):
            with self.assertRaisesRegex(live_obs.ObsError, "websocket-client or websockets") as raised:
                live_obs.ObsClient("ws://private/?token=obs-url-secret", _PASSWORD)
            self.assert_safe_error(raised.exception)

    def test_underlying_connect_error_is_not_exposed_or_chained(self):
        if live_obs._websocket is None:
            self.skipTest("websocket-client unavailable")
        with patch.object(
            live_obs._websocket, "create_connection",
            side_effect=RuntimeError(f"underlying-transport-secret {_PASSWORD} {_MEDIA_URL}"),
        ):
            with self.assertRaises(live_obs.ObsError) as raised:
                live_obs.ObsClient("ws://private/?token=obs-url-secret", _PASSWORD)
        self.assert_safe_error(raised.exception)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_status_uses_three_official_requests(self):
        responses = {"GetVersion": {"obsVersion": "30", "rpcVersion": 1},
                     "GetStreamStatus": {"outputActive": True, "outputBytes": 12},
                     "GetRecordStatus": {"outputActive": False, "outputPaused": False}}
        with FakeObs(responses=responses) as server:
            self.assertEqual(live_obs.status(server.url, ""), {
                "version": responses["GetVersion"], "stream": responses["GetStreamStatus"],
                "record": responses["GetRecordStatus"],
            })
        self.assertEqual([r["requestType"] for r in server.requests], list(responses))

    def test_output_actions_use_official_request_types(self):
        for action, request_type in (("start_stream", "StartStream"), ("stop_stream", "StopStream"),
                                     ("start_record", "StartRecord"), ("stop_record", "StopRecord")):
            response = {"outputPath": "/recording.mkv"} if action == "stop_record" else {}
            with self.subTest(action=action), FakeObs(responses={request_type: response}) as server:
                self.assertEqual(live_obs.action(server.url, "", action), response)
            self.assertEqual([r["requestType"] for r in server.requests], [request_type])

    def test_set_source_updates_existing_media_without_creating_a_scene_item(self):
        for kind in ({"inputKind": "ffmpeg_source"},
                     {"inputKind": "ffmpeg_source_v2", "unversionedInputKind": "ffmpeg_source"}):
            with self.subTest(kind=kind), FakeObs(responses={
                "GetInputList": {"inputs": [{"inputName": "直播", **kind}]},
            }) as server:
                result = live_obs.action(server.url, "", "set_source", "直播", _MEDIA_URL)
            self.assertEqual(result, {"input_name": "直播", "created": False})
            self.assertEqual([r["requestType"] for r in server.requests], ["GetInputList", "SetInputSettings"])
            self.assertEqual(server.requests[-1]["requestData"], {
                "inputName": "直播", "overlay": True, "inputSettings": {
                    "is_local_file": False, "input": _MEDIA_URL, "restart_on_activate": True,
                },
            })

    def test_set_source_creates_media_in_current_program_scene(self):
        responses = {"GetInputList": {"inputs": [{"inputName": "Camera", "inputKind": "capture"}]},
                     "GetCurrentProgramScene": {"currentProgramSceneName": "Current scene"},
                     "CreateInput": {"sceneItemId": 123}}
        with FakeObs(responses=responses) as server:
            result = live_obs.action(server.url, "", "set_source", media_url=_MEDIA_URL)
        self.assertEqual(result, {"input_name": "X-Download Live", "created": True, "sceneItemId": 123})
        self.assertEqual([r["requestType"] for r in server.requests],
                         ["GetInputList", "GetCurrentProgramScene", "CreateInput"])
        self.assertEqual(server.requests[-1]["requestData"], {
            "sceneName": "Current scene", "inputName": "X-Download Live", "inputKind": "ffmpeg_source",
            "sceneItemEnabled": True, "inputSettings": {
                "is_local_file": False, "input": _MEDIA_URL, "restart_on_activate": True,
            },
        })

    def test_set_source_rejects_conflicting_source_kind_and_bad_metadata(self):
        cases = [
            {"GetInputList": {}}, {"GetInputList": {"inputs": None}},
            {"GetInputList": {"inputs": [None]}},
            {"GetInputList": {"inputs": [{"inputName": "name", "inputKind": "browser_source"}]}},
            {"GetInputList": {"inputs": []}, "GetCurrentProgramScene": {}},
        ]
        for responses in cases:
            with self.subTest(responses=responses), FakeObs(responses=responses) as server:
                with self.assertRaises(live_obs.ObsError):
                    live_obs.action(server.url, "", "set_source", "name", _MEDIA_URL)
            self.assertFalse(any(r["requestType"] in {"CreateInput", "SetInputSettings"} for r in server.requests))

    def test_invalid_actions_are_rejected_before_connecting(self):
        cases = [("unknown", "", ""), ([], "", ""), ("set_source", "name", ""),
                 ("set_source", None, _MEDIA_URL), ("set_source", "   ", _MEDIA_URL)]
        with ExitStack() as stack:
            connect = stack.enter_context(patch.object(live_obs, "ObsClient"))
            for action, name, media_url in cases:
                with self.subTest(action=action), self.assertRaises(live_obs.ObsError):
                    live_obs.action("unused", _PASSWORD, action, name, media_url)
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
