"""Load the local ACE-Base64.dll stub and exercise all exported entry points."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from pathlib import Path


class AceClient4(ctypes.Structure):
    pass


class AceClient5(ctypes.Structure):
    pass


class AceOptional(ctypes.Structure):
    pass


LOGIN4 = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
TICK4 = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
OPTIONAL_GET = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
TSS_GET = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
SET_EXIT = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
CUSTOM_GET = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)

AceClient4._fields_ = [
    ("self_ptr", ctypes.c_void_p),
    ("login", LOGIN4),
    ("tick", TICK4),
    ("logoff", TICK4),
    ("exit_fn", TICK4),
    ("get_optional_interface", OPTIONAL_GET),
]

AceOptional._fields_ = [
    ("opaque", ctypes.c_void_p),
    ("get_tss_antibot", TSS_GET),
    ("set_exiting_callback", SET_EXIT),
    ("get_custom_interface", CUSTOM_GET),
]

LOGOUT5 = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
PACKET_GET = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
PACKET_RX = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
LOGIN5 = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_char_p)

AceClient5._fields_ = [
    ("self_ptr", ctypes.c_void_p),
    ("unused", ctypes.c_void_p),
    ("logout", LOGOUT5),
    ("cleanup", LOGOUT5),
    ("get_packet", PACKET_GET),
    ("on_packet_rx", PACKET_RX),
    ("login", LOGIN5),
    ("get_light_packet", PACKET_GET),
    ("on_light_packet_rx", PACKET_GET),
]


def main(dll_path: str) -> int:
    log_path = Path(tempfile.gettempdir()) / "aura_ace_stub_selftest.log"
    log_path.unlink(missing_ok=True)
    os.environ["AURA_ACE_STUB_LOG"] = str(log_path)

    dll = ctypes.WinDLL(dll_path)
    for name in (
        "InitAceClient",
        "InitAceClient0",
        "InitAceClient2",
        "InitAceClient3",
        "InitAceClient4",
        "InitAceClient5",
        "NullExportFunction",
    ):
        if not hasattr(dll, name):
            raise AssertionError(f"missing export: {name}")

    dll.InitAceClient.restype = ctypes.c_void_p
    dll.InitAceClient0.restype = ctypes.c_void_p
    dll.InitAceClient2.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    dll.InitAceClient2.restype = ctypes.c_size_t
    dll.InitAceClient3.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
    dll.InitAceClient3.restype = ctypes.c_int
    dll.InitAceClient4.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
    dll.InitAceClient4.restype = ctypes.c_int
    dll.InitAceClient5.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    dll.InitAceClient5.restype = ctypes.c_int
    dll.NullExportFunction.argtypes = []
    dll.NullExportFunction.restype = None

    assert dll.InitAceClient() == dll.InitAceClient0()
    assert dll.InitAceClient2(None, 0) == 0
    dll.NullExportFunction()

    client4 = ctypes.c_void_p()
    assert dll.InitAceClient4(None, 0, ctypes.byref(client4)) == 0
    assert client4.value
    v4 = ctypes.cast(client4, ctypes.POINTER(AceClient4)).contents
    assert v4.self_ptr == client4.value
    assert v4.login(client4, None) == 0
    assert v4.tick(client4) == 0
    assert v4.logoff(client4) == 0
    assert v4.exit_fn(client4) == 0
    optional_ptr = v4.get_optional_interface(client4)
    assert optional_ptr
    optional = ctypes.cast(optional_ptr, ctypes.POINTER(AceOptional)).contents
    assert optional.get_tss_antibot(optional_ptr)
    optional.set_exiting_callback(optional_ptr, None, None)
    assert optional.get_custom_interface(optional_ptr, 0) is None

    client3 = ctypes.c_void_p()
    assert dll.InitAceClient3(None, 0, ctypes.byref(client3)) == 0
    assert client3.value

    client5 = ctypes.c_void_p()
    assert dll.InitAceClient5(1, None, ctypes.byref(client5)) == 0
    assert client5.value
    v5 = ctypes.cast(client5, ctypes.POINTER(AceClient5)).contents
    assert v5.self_ptr == client5.value
    assert v5.login(client5, b"test", 0, 0, b"ticket") == 0
    assert v5.logout(client5) == 0
    assert v5.cleanup(client5) == 0
    assert v5.get_packet(client5, None) == 0
    assert v5.on_packet_rx(client5, None, 0) == 0
    assert v5.get_light_packet(client5, None) == 0
    assert v5.on_light_packet_rx(client5, None) == 0

    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    for expected in (
        "InitAceClient4",
        "InitAceClient5",
        "Client4.login",
        "Client5.login",
        "Client5.get_packet",
    ):
        if expected not in log_text:
            raise AssertionError(f"missing log entry: {expected}")

    print("stub self-test passed")
    print(f"log: {log_path}")
    print(log_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
