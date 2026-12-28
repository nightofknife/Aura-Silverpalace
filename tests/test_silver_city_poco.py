import asyncio
import json
import os
import socket
import struct
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock, patch

from packages.aura_core.scheduler.operation_scope import OperationScope, OperationTimeout
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import accessible_button as buttons
from plans.silver_city.src.services import poco_button_guard as guard


def widget(center_x, center_y, width, height):
    return {"payload": {
        "type": "Button", "visible": True,
        "pos": [center_x / 1280, center_y / 720],
        "size": [width / 1280, height / 720],
    }}


def login_geometry():
    # Only geometry from the 1280x720 login screen. No UI text or player data.
    return {"children": [
        widget(640, 360, 1279.2, 720),
        widget(1241.2, 353, 60.8, 674),
        *(widget(1238, y, 48, 48) for y in (153.2, 220.8, 287.2, 353.6, 634.8)),
    ]}


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.tree = login_geometry()
        self.fetch = self.enterContext(patch.object(guard, "_read_widgets", return_value=self.tree))
        self.viewport = (0, 0, 1280, 720), (320, 156, 1280, 720)
        self.target = Mock()
        self.target.get_client_rect.return_value = self.viewport[0]
        self.target.get_client_rect_screen.return_value = self.viewport[1]
        self.control = Mock()
        self.control.accRole = {0: 43}
        self.control.accDefaultAction = {0: "Press"}
        self.control.accState = {0: 0}
        self.control.accLocation.return_value = (1534, 352, 48, 48)

    def activate(self, enabled=True):
        buttons._activate(self.target, self.viewport, 1558, 376, self.control, 0, poco_guard=enabled)

    def test_disabled_by_default(self):
        self.activate(False)
        self.fetch.assert_not_called()
        self.control.accDoDefaultAction.assert_called_once_with(0)

    def test_gear_and_duplicate_widget(self):
        self.tree["children"].append(widget(1238, 220.8, 48, 48))
        self.activate()
        self.fetch.assert_called_once_with(self.target)
        self.control.accDoDefaultAction.assert_called_once_with(0)

    def test_only_login_backdrop_under_tab_or_confirmation(self):
        for x, y in [(501, 42), (640, 480), (903, 225)]:
            with self.assertRaises(TargetRuntimeError) as error:
                guard.verify_button(self.target, self.viewport[1], (320+x, 156+y), (320+x-15, 156+y-15, 30, 30))
            self.assertEqual(error.exception.code, "poco_button_missing")

    def test_ambiguous_overlap_never_clicks(self):
        self.tree["children"].append(widget(1238, 220, 64, 64))
        with self.assertRaises(TargetRuntimeError) as error:
            self.activate()
        self.assertEqual(error.exception.code, "poco_button_conflict")
        self.control.accDoDefaultAction.assert_not_called()

    def test_geometry_changes_while_reading(self):
        self.control.accLocation.side_effect = [(1534, 352, 48, 48), (1534, 421, 48, 48)]
        with self.assertRaises(TargetRuntimeError):
            self.activate()
        self.control.accDoDefaultAction.assert_not_called()

    def test_missing_or_hidden_widget(self):
        self.tree["children"] = [{"payload": {"visible": False}, "children": [widget(1238, 220, 48, 48)]},
                                 {"payload": {"type": "Button", "pos": [0, 0], "size": [1, None]}}]
        with self.assertRaises(TargetRuntimeError):
            self.activate()
        self.control.accDoDefaultAction.assert_not_called()

    def test_no_fallback_on_read_error(self):
        self.fetch.side_effect = TargetRuntimeError("poco_read_failed", "timeout")
        with self.assertRaises(TargetRuntimeError):
            self.activate()
        self.control.accDoDefaultAction.assert_not_called()


class LocalProtocolTests(unittest.TestCase):
    """Run only against an ephemeral loopback fixture, never the game."""

    def setUp(self):
        self.sock = self.enterContext(socket.socket())
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.settimeout(3)
        self.enterContext(patch.object(guard, "_ENDPOINT", self.sock.getsockname()))
        self.target = Mock(binding=SimpleNamespace(pid=os.getpid(), hwnd=123))
        self.connect = self.enterContext(patch.object(socket, "create_connection", wraps=socket.create_connection))

    @contextmanager
    def serve(self, respond, *, once=False):
        requests = []

        def server():
            with self.sock.accept()[0] as peer:
                peer.settimeout(3)
                with peer.makefile("rb") as stream:
                    while header := stream.read(4):
                        size, = struct.unpack("<I", header)
                        body = json.loads(stream.read(size))
                        requests.append(body)
                        data = respond(body["id"])
                        if data:
                            peer.sendall(data[:2])
                            peer.sendall(data[2:])
                        if once:
                            return

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(server)
            try:
                yield requests
            finally:
                future.result()  # Also require EOF on session exit.

    def exchange(self, respond):
        with self.serve(respond, once=True) as requests:
            self.requests = requests
            return guard._read_widgets(self.target)

    @staticmethod
    def valid_reply(rid, **fields):
        data = json.dumps({"jsonrpc": "2.0", "id": rid, "result": login_geometry(), **fields}).encode()
        return struct.pack("<I", len(data)) + data

    def test_reuse_verified_connection_for_fresh_snapshots(self):
        def respond(rid):
            return self.valid_reply(rid, result={"frame": len(requests)})

        with patch.object(guard.psutil, "net_connections", wraps=guard.psutil.net_connections) as owners:
            with self.serve(respond) as requests, guard.widget_session(self.target) as read:
                for frame in range(1, 61):
                    self.assertEqual(read(), {"frame": frame})
            owners.assert_called_once_with(kind="tcp4")
        self.assertEqual(len(requests), 60)
        self.assertEqual(len({body["id"] for body in requests}), 60)
        for body in requests:
            self.assertEqual(body, {"method": "Dump", "params": [True], "jsonrpc": "2.0", "id": body["id"]})
        with self.assertRaises(TargetRuntimeError):
            read()
        self.connect.assert_called_once()

    def test_slow_second_reply_keeps_same_connection(self):
        def respond(rid):
            if len(requests) == 2:
                sleep(1)
            return self.valid_reply(rid)

        with self.serve(respond) as requests, guard.widget_session(self.target) as read:
            self.assertEqual(read(), login_geometry())
            self.assertEqual(read(), login_geometry())
        self.assertEqual(len(requests), 2)
        self.connect.assert_called_once()

    def test_stale_response_poisoned_session_never_retries(self):
        def respond(rid):
            return self.valid_reply(requests[0]["id"])

        with self.serve(respond) as requests, guard.widget_session(self.target) as read:
            read()
            with self.assertRaises(TargetRuntimeError) as error:
                read()
            self.assertEqual(error.exception.code, "poco_read_failed")
            with self.assertRaises(TargetRuntimeError) as error:
                read()
            self.assertEqual(error.exception.code, "poco_session_invalid")
        self.assertEqual(len(requests), 2)
        self.connect.assert_called_once()

    def test_binding_change_between_reads_prevents_send(self):
        with self.serve(self.valid_reply) as requests, guard.widget_session(self.target) as read:
            read()
            self.target.binding.pid += 1
            with self.assertRaises(TargetRuntimeError) as error:
                read()
            self.assertEqual(error.exception.code, "poco_target_mismatch")
        self.assertEqual(len(requests), 1)

    def test_cross_thread_reader_cannot_send(self):
        with self.serve(self.valid_reply) as requests, guard.widget_session(self.target) as read:
            with ThreadPoolExecutor(max_workers=1) as pool, self.assertRaises(TargetRuntimeError) as error:
                pool.submit(read).result()
            self.assertEqual(error.exception.code, "poco_session_invalid")
            self.assertEqual(read(), login_geometry())
        self.assertEqual(len(requests), 1)

    def test_rebound_window_during_read_discards_result(self):
        def respond(rid):
            self.target.binding.hwnd += 1
            return self.valid_reply(rid)

        with self.serve(respond), guard.widget_session(self.target) as read:
            with self.assertRaises(TargetRuntimeError) as error:
                read()
            self.assertEqual(error.exception.code, "poco_target_mismatch")

    def test_cancelled_before_connect(self):
        cancelled = Event()
        with OperationScope(cancel_check=cancelled.is_set).activate():
            cancelled.set()
            with self.assertRaises(asyncio.CancelledError):
                guard._read_widgets(self.target)
        self.connect.assert_not_called()
        self.target.ensure_alive.assert_not_called()

    def test_cancelled_between_reads_prevents_send(self):
        cancelled = Event()
        with OperationScope(cancel_check=cancelled.is_set).activate(), self.serve(self.valid_reply) as requests:
            with guard.widget_session(self.target) as read:
                read()
                cancelled.set()
                with self.assertRaises(asyncio.CancelledError):
                    read()
        self.assertEqual(len(requests), 1)

    def test_cancel_while_waiting_closes_without_retry(self):
        cancelled = Event()
        with OperationScope(cancel_check=cancelled.is_set).activate(), self.serve(lambda _: cancelled.set()) as requests:
            with guard.widget_session(self.target) as read:
                with self.assertRaises(asyncio.CancelledError):
                    read()
                with self.assertRaises(TargetRuntimeError):
                    read()
        self.assertEqual(len(requests), 1)
        self.connect.assert_called_once()

    def test_operation_timeout_preserved_while_waiting(self):
        expired = Event()
        scope = OperationScope(timeout=1, monotonic=lambda: float(expired.is_set()))
        with scope.activate(), self.serve(lambda _: expired.set()), guard.widget_session(self.target) as read:
            with self.assertRaises(OperationTimeout):
                read()

    def test_partial_frame_timeout_closes_without_retry(self):
        with patch.object(guard, "_DUMP_TIMEOUT", 0.15), self.serve(lambda _: b"xx") as requests:
            with guard.widget_session(self.target) as read:
                with self.assertRaises(TargetRuntimeError) as error:
                    read()
                self.assertEqual(error.exception.code, "poco_read_failed")
                with self.assertRaises(TargetRuntimeError):
                    read()
        self.assertEqual(len(requests), 1)
        self.connect.assert_called_once()

    def test_caller_failure_unchanged_and_socket_closed(self):
        with self.serve(self.valid_reply), self.assertRaisesRegex(ValueError, "caller"):
            with guard.widget_session(self.target) as read:
                read()
                raise ValueError("caller")

    def test_only_visible_dump(self):
        self.assertEqual(self.exchange(self.valid_reply), login_geometry())
        self.assertEqual(self.requests[0]["method"], "Dump")
        self.assertEqual(self.requests[0]["params"], [True])

    def test_wrong_owner_no_payload(self):
        self.target.binding.pid += 1
        with self.assertRaises(TargetRuntimeError) as error:
            self.exchange(self.valid_reply)
        self.assertEqual(error.exception.code, "poco_target_mismatch")
        self.assertEqual(self.requests, [])

    def test_bad_response_rejected(self):
        for response in (lambda _: self.valid_reply("different"), lambda _: struct.pack("<I", 2**31),
                         lambda rid: self.valid_reply(rid, jsonrpc="1.0"),
                         lambda rid: self.valid_reply(rid, error={"message": "private"}),
                         lambda rid: self.valid_reply(rid, result=[]),
                         lambda _: struct.pack("<I", 0),
                         lambda _: struct.pack("<I", 256) + b"partial"):
            with self.assertRaises(TargetRuntimeError) as error:
                self.exchange(response)
            self.assertEqual(error.exception.code, "poco_read_failed")
            self.assertNotIn("private", str(error.exception))
