"""Small synchronous client for the official obs-websocket 5 (RPC 1) protocol.

Uses websocket-client, falling back to websockets >= 11's synchronous client.
The workspace manager owns URL authorization, ownership and persistence.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import inspect
import json
import socket
import threading
import time
import uuid

try:
    import websocket as _websocket
except ImportError:
    _websocket = None

try:
    from websockets.sync.client import connect as _sync_connect
except ImportError:
    _sync_connect = None


_TIMEOUT = 5.0
_CLOSE_TIMEOUT = 0.25
_DEFAULT_INPUT = "X-Download Live"
_ACTIONS = {
    "start_stream": "StartStream",
    "stop_stream": "StopStream",
    "start_record": "StartRecord",
    "stop_record": "StopRecord",
}


class ObsError(RuntimeError):
    """A credential-free error; code is an OBS request status when available."""

    def __init__(self, message: str, *, code: int | None = None):
        super().__init__(message)
        self.code = code


class ObsClient:
    """Connect and identify immediately. Requests are serialized per connection."""

    def __init__(self, url: str, password: str = ""):
        self._ws = None
        self._sync_context = None
        self._uses_websocket = False
        self._lock = threading.Lock()
        if not isinstance(password, str):
            raise ObsError("OBS password must be text.")
        try:
            if _websocket is not None and callable(getattr(_websocket, "create_connection", None)):
                self._uses_websocket = True
                self._ws = _websocket.create_connection(
                    url, timeout=_TIMEOUT, subprotocols=["obswebsocket.json"],
                    enable_multithread=True,
                )
            elif _sync_connect is not None:
                options = {
                    "subprotocols": ["obswebsocket.json"],
                    "open_timeout": _TIMEOUT,
                    "close_timeout": _CLOSE_TIMEOUT,
                    "compression": None,
                }
                # proxy was added in websockets 15. OBS is a direct connection.
                if "proxy" in inspect.signature(_sync_connect).parameters:
                    options["proxy"] = None
                self._sync_context = _sync_connect(url, **options)
                self._ws = self._sync_context.__enter__()
            else:
                raise ObsError("OBS requires websocket-client or websockets >= 11.")
        except ObsError:
            raise
        except Exception:
            raise ObsError("Could not connect to OBS WebSocket.") from None

        with self._operation() as deadline:
            hello = self._receive(deadline)
            if hello["op"] != 0:
                raise ObsError("OBS did not send an obs-websocket 5 Hello.")
            rpc = hello["d"].get("rpcVersion")
            if not isinstance(rpc, int) or isinstance(rpc, bool) or rpc < 1:
                raise ObsError("OBS does not support RPC version 1.")
            identify = {"rpcVersion": 1, "eventSubscriptions": 0}
            if "authentication" in hello["d"]:
                auth = hello["d"]["authentication"]
                if not isinstance(auth, dict) or any(
                    not isinstance(auth.get(key), str) or not auth[key]
                    for key in ("salt", "challenge")
                ):
                    raise ObsError("OBS sent invalid authentication data.")
                secret = base64.b64encode(
                    hashlib.sha256((password + auth["salt"]).encode("utf-8")).digest()
                ).decode("ascii")
                identify["authentication"] = base64.b64encode(
                    hashlib.sha256((secret + auth["challenge"]).encode("utf-8")).digest()
                ).decode("ascii")
            self._send({"op": 1, "d": identify}, deadline)
            identified = self._receive(deadline)
            rpc = identified["d"].get("negotiatedRpcVersion")
            if identified["op"] != 2 or not isinstance(rpc, int) or isinstance(rpc, bool) or rpc != 1:
                raise ObsError("OBS identification failed; check the password and RPC version.")

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ObsError("OBS operation timed out.")
        return remaining

    @contextmanager
    def _operation(self):
        """A total deadline also bounds partial frames, ping floods and blocked sends."""
        connection = self._ws
        expired = threading.Event()

        def abort():
            expired.set()
            sock = getattr(connection, "sock" if self._uses_websocket else "socket", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass

        deadline = time.monotonic() + _TIMEOUT
        timer = threading.Timer(_TIMEOUT, abort)
        timer.daemon = True
        timer.start()
        try:
            yield deadline
            self._remaining(deadline)
            if expired.is_set():
                raise ObsError("OBS operation timed out.")
        except Exception as error:
            self.close()
            is_timeout = expired.is_set() or isinstance(error, TimeoutError)
            if _websocket is not None:
                is_timeout = is_timeout or isinstance(
                    error, getattr(_websocket, "WebSocketTimeoutException", TimeoutError),
                )
            if is_timeout:
                raise ObsError("OBS operation timed out.") from None
            if isinstance(error, ObsError):
                raise
            raise ObsError("OBS WebSocket communication failed.") from None
        finally:
            timer.cancel()

    def _send(self, packet: dict, deadline: float) -> None:
        if self._uses_websocket:
            self._ws.settimeout(self._remaining(deadline))
        self._ws.send(json.dumps(packet, ensure_ascii=False, allow_nan=False))

    def _receive(self, deadline: float) -> dict:
        if self._uses_websocket:
            self._ws.settimeout(self._remaining(deadline))
            raw = self._ws.recv()
        else:
            raw = self._ws.recv(timeout=self._remaining(deadline))
        if raw == "":
            raise ObsError("OBS WebSocket connection closed; check the OBS password and server.")
        if not isinstance(raw, str):
            raise ObsError("OBS sent a non-JSON WebSocket message.")
        try:
            packet = json.loads(raw)
        except (ValueError, RecursionError):
            raise ObsError("OBS sent invalid JSON.") from None
        if (
            not isinstance(packet, dict)
            or not isinstance(packet.get("op"), int)
            or isinstance(packet["op"], bool)
            or not isinstance(packet.get("d"), dict)
        ):
            raise ObsError("OBS sent an invalid protocol message.")
        return packet

    def request(self, type: str, data: dict | None = None) -> dict:
        """Return responseData (or {}); reject failed or malformed responses."""
        if not isinstance(type, str) or not type or (data is not None and not isinstance(data, dict)):
            raise ObsError("Invalid OBS request.")
        request_id = uuid.uuid4().hex
        payload = {"requestType": type, "requestId": request_id}
        if data is not None:
            payload["requestData"] = data
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ObsError("OBS request data must be JSON.") from None
        with self._lock:
            if self._ws is None:
                raise ObsError("OBS WebSocket client is closed.")
            with self._operation() as deadline:
                self._send({"op": 6, "d": payload}, deadline)
                while True:
                    packet = self._receive(deadline)
                    if packet["op"] == 5:
                        continue
                    if packet["op"] != 7:
                        raise ObsError("OBS sent an unexpected response opcode.")
                    response = packet["d"]
                    if not isinstance(response.get("requestId"), str):
                        raise ObsError("OBS response is missing its request ID.")
                    if response["requestId"] != request_id:
                        continue
                    if response.get("requestType") != type:
                        raise ObsError("OBS response type does not match the request.")
                    result = response.get("requestStatus")
                    if (
                        not isinstance(result, dict)
                        or not isinstance(result.get("result"), bool)
                        or not isinstance(result.get("code"), int)
                        or isinstance(result["code"], bool)
                        or result["code"] < 0
                        or result["result"] != (result["code"] == 100)
                    ):
                        raise ObsError("OBS sent an invalid request status.")
                    response_data = response.get("responseData", {})
                    if not isinstance(response_data, dict):
                        raise ObsError("OBS sent invalid response data.")
                    break
            if not result["result"]:
                # OBS comments and transport exceptions may echo URLs or secrets.
                raise ObsError(f"OBS request failed (code {result['code']}).", code=result["code"])
            return response_data

    def close(self) -> None:
        """Release the connection; safe to call repeatedly or after an error."""
        connection, self._ws = self._ws, None
        sync_context, self._sync_context = self._sync_context, None
        if connection is not None:
            try:
                if self._uses_websocket:
                    try:
                        connection.settimeout(_CLOSE_TIMEOUT)
                        connection.close(timeout=_CLOSE_TIMEOUT)
                    finally:
                        # websocket-client.close() returns early after a peer
                        # Close frame; shutdown still has to release the socket.
                        connection.shutdown()
                elif sync_context is not None:
                    sync_context.__exit__(None, None, None)
                else:
                    connection.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def status(url: str, password: str = "") -> dict:
    """Return version, stream and record response data from the same OBS session."""
    with ObsClient(url, password) as client:
        return {
            "version": client.request("GetVersion"),
            "stream": client.request("GetStreamStatus"),
            "record": client.request("GetRecordStatus"),
        }


def action(
    url: str, password: str, action: str, input_name: str = "", media_url: str = "",
) -> dict:
    """Run an output action, or create/update an ffmpeg_source media input."""
    if not isinstance(action, str) or action not in {*_ACTIONS, "set_source"}:
        raise ObsError("Unsupported OBS action.")
    if action == "set_source":
        if not isinstance(input_name, str) or not isinstance(media_url, str) or not media_url.strip():
            raise ObsError("OBS source requires a media address and a text input name.")
        input_name = input_name or _DEFAULT_INPUT
        if not input_name.strip():
            raise ObsError("OBS input name must not be blank.")
    with ObsClient(url, password) as client:
        if action != "set_source":
            return client.request(_ACTIONS[action])
        settings = {"is_local_file": False, "input": media_url, "restart_on_activate": True}
        inputs = client.request("GetInputList").get("inputs")
        if not isinstance(inputs, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("inputName"), str)
            for item in inputs
        ):
            raise ObsError("OBS sent an invalid input list.")
        existing = next((item for item in inputs if item["inputName"] == input_name), None)
        if existing is not None:
            if (existing.get("unversionedInputKind") or existing.get("inputKind")) != "ffmpeg_source":
                raise ObsError("The OBS input name belongs to a different source kind.")
            result = client.request("SetInputSettings", {
                "inputName": input_name, "inputSettings": settings, "overlay": True,
            })
        else:
            scene = client.request("GetCurrentProgramScene").get("currentProgramSceneName")
            if not isinstance(scene, str) or not scene:
                raise ObsError("OBS did not return a current program scene.")
            result = client.request("CreateInput", {
                "sceneName": scene, "inputName": input_name, "inputKind": "ffmpeg_source",
                "inputSettings": settings, "sceneItemEnabled": True,
            })
        return {**result, "input_name": input_name, "created": existing is None}
