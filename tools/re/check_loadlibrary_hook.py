"""Compare LoadLibraryW bytes in our process and in the game process."""
import ctypes
import ctypes.wintypes as w

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = w.HANDLE
k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k32.ReadProcessMemory.restype = w.BOOL
k32.ReadProcessMemory.argtypes = [w.HANDLE, w.LPCVOID, w.LPVOID, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]

PID = 32648
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

k32.GetModuleHandleW.restype = w.HMODULE
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [w.HMODULE, w.LPCSTR]

kernel = k32.GetModuleHandleW("kernel32.dll")
addr = k32.GetProcAddress(kernel, b"LoadLibraryW")
print(f"kernel32 base = {kernel:#x}  LoadLibraryW = {addr:#x}")

buf = (ctypes.c_char * 32)()
read = ctypes.c_size_t(0)
k32.ReadProcessMemory(k32.GetCurrentProcess(), ctypes.c_void_p(addr), buf, 32,
                      ctypes.byref(read))
local = bytes(buf.raw[:read.value])
print("local :", local.hex())

handle = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, PID)
if not handle:
    raise SystemExit(f"OpenProcess failed {ctypes.get_last_error()}")
buf2 = (ctypes.c_char * 32)()
read2 = ctypes.c_size_t(0)
ok = k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf2, 32, ctypes.byref(read2))
remote = bytes(buf2.raw[:read2.value])
print("remote:", remote.hex())
print("identical" if local == remote else "DIFFERENT")
if local != remote:
    for i, (a, b) in enumerate(zip(local, remote)):
        if a != b:
            print(f"first difference at +{i}: local {a:02x} remote {b:02x}")
            break
    # a relative jmp at the entry usually means an inline hook
    if remote[0] in (0xE9, 0xEB):
        disp = int.from_bytes(remote[1:5], "little", signed=True)
        target = addr + 5 + disp
        print(f"remote entry is a relative jmp -> {target:#x}")
    elif remote[:2] == b"\x48\xb8":
        print(f"remote entry is mov rax, imm64 -> {int.from_bytes(remote[2:10], 'little'):#x}")

