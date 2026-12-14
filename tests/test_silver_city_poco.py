import json
import os
import socket
import struct
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
        self.target = Mock(binding=SimpleNamespace(pid=os.getpid()))

    def exchange(self, respond):
        def server():
            with self.sock.accept()[0] as peer:
                peer.settimeout(3)
                with peer.makefile("rb") as stream:
                    header = stream.read(4)
                    if not header:
                        return None
                    size, = struct.unpack("<I", header)
                    body = json.loads(stream.read(size))
                    data = respond(body["id"])
                    peer.sendall(data[:2])
                    peer.sendall(data[2:])
                    return body
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(server)
            try:
                return guard._read_widgets(self.target)
            finally:
                self.request = future.result()

    @staticmethod
    def valid_reply(rid):
        data = json.dumps({"jsonrpc": "2.0", "id": rid, "result": login_geometry()}).encode()
        return struct.pack("<I", len(data)) + data

    def test_only_visible_dump(self):
        self.assertEqual(self.exchange(self.valid_reply), login_geometry())
        self.assertEqual(self.request["method"], "Dump")
        self.assertEqual(self.request["params"], [True])

    def test_wrong_owner_no_payload(self):
        self.target.binding.pid += 1
        with self.assertRaises(TargetRuntimeError) as error:
            self.exchange(self.valid_reply)
        self.assertEqual(error.exception.code, "poco_target_mismatch")
        self.assertIsNone(self.request)

    def test_bad_response_rejected(self):
        for response in (lambda _: self.valid_reply("different"), lambda _: struct.pack("<I", 2**31),
                         lambda _: struct.pack("<I", 256) + b"partial"):
            with self.assertRaises(TargetRuntimeError) as error:
                self.exchange(response)
            self.assertEqual(error.exception.code, "poco_read_failed")
