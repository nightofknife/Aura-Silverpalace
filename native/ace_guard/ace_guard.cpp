// Runtime guard injected into the game process before ACE loads.
// It hooks kernelbase!LoadLibraryExW and redirects any request for
// "ACE-Base64.dll" to the local test stub next to this DLL.

#include <windows.h>
#include <tlhelp32.h>

#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cwchar>
#include <string>
#include <vector>

namespace {

using LoadLibraryExWFn = HMODULE(WINAPI*)(LPCWSTR, HANDLE, DWORD);

HMODULE WINAPI GuardLoadLibraryExW(LPCWSTR lib_file_name, HANDLE file, DWORD flags);

HMODULE g_self_module = nullptr;
HMODULE g_kernelbase = nullptr;
void* g_hook_target = nullptr;
uint8_t* g_trampoline = nullptr;
LoadLibraryExWFn g_real_LoadLibraryExW = nullptr;
wchar_t g_stub_path[MAX_PATH] = {};
wchar_t g_requested_path[MAX_PATH] = {};
bool g_hook_installed = false;

void Logf(const char* fmt, ...) {
    char path[MAX_PATH] = {};
    DWORD len = GetEnvironmentVariableA("AURA_ACE_GUARD_LOG", path, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) {
        char public_dir[MAX_PATH] = {};
        DWORD public_len = GetEnvironmentVariableA("PUBLIC", public_dir, MAX_PATH);
        if (public_len > 0 && public_len < MAX_PATH) {
            _snprintf_s(path, MAX_PATH, _TRUNCATE, "%s\\aura_ace_guard.log", public_dir);
        } else {
            strcpy_s(path, MAX_PATH, "C:\\Users\\Public\\aura_ace_guard.log");
        }
    }

    HANDLE file = CreateFileA(
        path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
        OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return;

    char message[1400] = {};
    va_list args;
    va_start(args, fmt);
    _vsnprintf_s(message, sizeof(message), _TRUNCATE, fmt, args);
    va_end(args);

    SYSTEMTIME now;
    GetLocalTime(&now);
    char line[1700] = {};
    _snprintf_s(
        line, sizeof(line), _TRUNCATE,
        "[%04u-%02u-%02u %02u:%02u:%02u.%03u pid=%lu tid=%lu] %s\r\n",
        now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute, now.wSecond,
        now.wMilliseconds, GetCurrentProcessId(), GetCurrentThreadId(), message);
    DWORD written = 0;
    WriteFile(file, line, static_cast<DWORD>(strlen(line)), &written, nullptr);
    CloseHandle(file);
}

void LogWide(const char* label, const wchar_t* text) {
    if (!text) {
        Logf("%s (null)", label);
        return;
    }
    char utf8[2048] = {};
    int n = WideCharToMultiByte(CP_UTF8, 0, text, -1, utf8, sizeof(utf8), nullptr, nullptr);
    if (n <= 0) utf8[0] = '\0';
    Logf("%s \"%s\"", label, utf8);
}

const wchar_t* BaseName(const wchar_t* path) {
    if (!path) return L"";
    const wchar_t* base = path;
    for (const wchar_t* p = path; *p; ++p) {
        if (*p == L'\\' || *p == L'/') base = p + 1;
    }
    return base;
}

bool IsAceRequest(const wchar_t* path) {
    return path && _wcsicmp(BaseName(path), L"ACE-Base64.dll") == 0;
}

void ResolveStubPath() {
    wchar_t env[MAX_PATH] = {};
    DWORD env_len = GetEnvironmentVariableW(L"AURA_ACE_STUB_PATH", env, MAX_PATH);
    if (env_len > 0 && env_len < MAX_PATH && GetFileAttributesW(env) != INVALID_FILE_ATTRIBUTES) {
        wcscpy_s(g_stub_path, env);
        return;
    }

    wchar_t self_path[MAX_PATH] = {};
    DWORD self_len = GetModuleFileNameW(g_self_module, self_path, MAX_PATH);
    if (self_len == 0 || self_len >= MAX_PATH) return;

    wchar_t* slash = wcsrchr(self_path, L'\\');
    if (!slash) return;
    *slash = L'\0';
    _snwprintf_s(g_stub_path, MAX_PATH, _TRUNCATE, L"%s\\ACE-Base64.dll", self_path);

    // Also accept the source-tree layout if the DLL was built elsewhere.
    if (GetFileAttributesW(g_stub_path) == INVALID_FILE_ATTRIBUTES) {
        _snwprintf_s(g_stub_path, MAX_PATH, _TRUNCATE, L"%s\\..\\..\\ace_stub\\build\\ACE-Base64.dll", self_path);
    }
}

// ---------------------------------------------------------------------------
// x64 instruction decoder, adapted from native/tab_hook/src/auratab.cpp
// ---------------------------------------------------------------------------

struct DecodedInstruction {
    size_t length = 0;
    bool rip_relative = false;
};

bool IsLegacyPrefix(uint8_t b) {
    switch (b) {
        case 0xF0: case 0xF2: case 0xF3:
        case 0x2E: case 0x36: case 0x3E: case 0x26:
        case 0x64: case 0x65: case 0x66: case 0x67:
            return true;
        default:
            return false;
    }
}

size_t DecodeModRm(const uint8_t* code, size_t size, size_t pos, bool* rip_relative,
                   int* reg_field) {
    if (pos >= size) return 0;
    const uint8_t modrm = code[pos++];
    const int mod = modrm >> 6;
    const int reg = (modrm >> 3) & 7;
    const int rm = modrm & 7;
    if (reg_field) *reg_field = reg;
    if (mod != 3) {
        if (rm == 4) {
            if (pos >= size) return 0;
            const uint8_t sib = code[pos++];
            const int base = sib & 7;
            if (mod == 0 && base == 5) pos += 4;
        } else if (mod == 0 && rm == 5) {
            if (rip_relative) *rip_relative = true;
            pos += 4;
        }
        if (mod == 1) pos += 1;
        else if (mod == 2) pos += 4;
    }
    return pos <= size ? pos : 0;
}

DecodedInstruction DecodeInstruction(const uint8_t* code, size_t size) {
    DecodedInstruction result;
    if (!code || size == 0) return result;
    size_t pos = 0;
    bool operand_size_16 = false;
    bool rex_w = false;
    while (pos < size) {
        const uint8_t b = code[pos];
        if (IsLegacyPrefix(b)) {
            if (b == 0x66) operand_size_16 = true;
            ++pos;
            continue;
        }
        if (b >= 0x40 && b <= 0x4F) {
            rex_w = (b & 0x08) != 0;
            ++pos;
            continue;
        }
        break;
    }
    if (pos >= size) return result;
    uint8_t op = code[pos++];
    auto modrm = [&]() -> bool {
        pos = DecodeModRm(code, size, pos, &result.rip_relative, nullptr);
        return pos != 0;
    };
    auto imm = [&](size_t n) -> bool {
        pos += n;
        return pos <= size;
    };

    if (op == 0x0F) {
        if (pos >= size) return result;
        const uint8_t op2 = code[pos++];
        if (op2 == 0x1F || (op2 >= 0x40 && op2 <= 0x4F) || op2 == 0xAF ||
            op2 == 0xB6 || op2 == 0xB7 || op2 == 0xBE || op2 == 0xBF) {
            if (!modrm()) return result;
        } else if (op2 == 0x05 || op2 == 0x0B || op2 == 0x31 || op2 == 0x34 ||
                   op2 == 0x35 || op2 == 0xA2 || op2 == 0x77) {
            // No ModRM/immediate for these forms.
        } else {
            return result;
        }
        result.length = pos;
        return result;
    }

    bool has_modrm = false;
    size_t immediate = 0;
    switch (op) {
        case 0x00: case 0x01: case 0x02: case 0x03:
        case 0x08: case 0x09: case 0x0A: case 0x0B:
        case 0x10: case 0x11: case 0x12: case 0x13:
        case 0x18: case 0x19: case 0x1A: case 0x1B:
        case 0x20: case 0x21: case 0x22: case 0x23:
        case 0x28: case 0x29: case 0x2A: case 0x2B:
        case 0x30: case 0x31: case 0x32: case 0x33:
        case 0x38: case 0x39: case 0x3A: case 0x3B:
        case 0x63: case 0x84: case 0x85: case 0x86: case 0x87:
        case 0x88: case 0x89: case 0x8A: case 0x8B:
        case 0x8D: case 0x8F: case 0xD0: case 0xD1:
        case 0xD2: case 0xD3: case 0xFE: case 0xFF:
            has_modrm = true;
            break;
        case 0xC0: case 0xC1: case 0xC6: case 0x80: case 0x82: case 0x83: case 0x6B:
            has_modrm = true;
            immediate = 1;
            break;
        case 0xC7: case 0x81: case 0x69:
            has_modrm = true;
            immediate = 4;
            break;
        case 0xF6: case 0xF7:
            has_modrm = true;
            immediate = static_cast<size_t>(-1);
            break;
        case 0x05: case 0x0D: case 0x15: case 0x1D:
        case 0x25: case 0x2D: case 0x35: case 0x3D:
        case 0x68: case 0xE8: case 0xE9: case 0xA9:
            immediate = operand_size_16 ? 2 : 4;
            break;
        case 0x6A: case 0x70: case 0x71: case 0x72: case 0x73:
        case 0x74: case 0x75: case 0x76: case 0x77:
        case 0x78: case 0x79: case 0x7A: case 0x7B:
        case 0x7C: case 0x7D: case 0x7E: case 0x7F:
        case 0xEB: case 0xE0: case 0xE1: case 0xE2: case 0xE3:
        case 0xA8: case 0xB0: case 0xB1: case 0xB2: case 0xB3:
        case 0xB4: case 0xB5: case 0xB6: case 0xB7: case 0xCD:
            immediate = 1;
            break;
        case 0xB8: case 0xB9: case 0xBA: case 0xBB:
        case 0xBC: case 0xBD: case 0xBE: case 0xBF:
            immediate = rex_w ? 8 : (operand_size_16 ? 2 : 4);
            break;
        case 0xC2: case 0xCA:
            immediate = 2;
            break;
        case 0xA0: case 0xA1: case 0xA2: case 0xA3:
            immediate = 8;
            break;
        case 0x50: case 0x51: case 0x52: case 0x53:
        case 0x54: case 0x55: case 0x56: case 0x57:
        case 0x58: case 0x59: case 0x5A: case 0x5B:
        case 0x5C: case 0x5D: case 0x5E: case 0x5F:
        case 0x90: case 0x91: case 0x92: case 0x93:
        case 0x94: case 0x95: case 0x96: case 0x97:
        case 0x98: case 0x99: case 0x9B: case 0x9C:
        case 0x9D: case 0x9E: case 0x9F:
        case 0xC3: case 0xC9: case 0xCB: case 0xCC:
        case 0xF5: case 0xF8: case 0xF9: case 0xFA:
        case 0xFB: case 0xFC: case 0xFD:
            break;
        default:
            return result;
    }
    if (has_modrm) {
        int reg = 0;
        pos = DecodeModRm(code, size, pos, &result.rip_relative, &reg);
        if (pos == 0) return result;
        if (immediate == static_cast<size_t>(-1)) {
            immediate = (reg == 0 || reg == 1) ? (op == 0xF6 ? 1 : (operand_size_16 ? 2 : 4)) : 0;
        }
    }
    if (immediate) {
        if (!imm(immediate)) return result;
    }
    result.length = pos;
    return result;
}

bool SuspendOtherThreads(std::vector<HANDLE>* threads) {
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    if (snapshot == INVALID_HANDLE_VALUE) return false;
    const DWORD pid = GetCurrentProcessId();
    const DWORD self_tid = GetCurrentThreadId();
    THREADENTRY32 entry{};
    entry.dwSize = sizeof(entry);
    bool ok = true;
    if (Thread32First(snapshot, &entry)) {
        do {
            if (entry.th32OwnerProcessID != pid || entry.th32ThreadID == self_tid) continue;
            const HANDLE thread = OpenThread(THREAD_SUSPEND_RESUME, FALSE, entry.th32ThreadID);
            if (!thread) {
                ok = false;
                break;
            }
            if (SuspendThread(thread) == static_cast<DWORD>(-1)) {
                CloseHandle(thread);
                ok = false;
                break;
            }
            threads->push_back(thread);
        } while (Thread32Next(snapshot, &entry));
    }
    CloseHandle(snapshot);
    if (!ok) {
        for (HANDLE thread : *threads) {
            ResumeThread(thread);
            CloseHandle(thread);
        }
        threads->clear();
    }
    return ok;
}

void ResumeThreads(std::vector<HANDLE>* threads) {
    for (HANDLE thread : *threads) {
        ResumeThread(thread);
        CloseHandle(thread);
    }
    threads->clear();
}

bool InstallLoadLibraryHook(std::string* detail) {
    if (!g_hook_target) {
        *detail = "LoadLibraryExW not found";
        return false;
    }

    const auto* code = reinterpret_cast<const uint8_t*>(g_hook_target);
    size_t stolen = 0;
    while (stolen < 14) {
        const DecodedInstruction decoded = DecodeInstruction(code + stolen, 64);
        if (decoded.length == 0) {
            char buffer[128];
            _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                        "unsupported instruction at LoadLibraryExW+0x%zx", stolen);
            *detail = buffer;
            return false;
        }
        if (decoded.rip_relative) {
            char buffer[128];
            _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                        "rip-relative instruction at LoadLibraryExW+0x%zx", stolen);
            *detail = buffer;
            return false;
        }
        stolen += decoded.length;
        if (stolen > 48) {
            *detail = "LoadLibraryExW prologue is unexpectedly long";
            return false;
        }
    }

    auto* trampoline = static_cast<uint8_t*>(VirtualAlloc(
        nullptr, stolen + 16, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    if (!trampoline) {
        char buffer[128];
        _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                    "VirtualAlloc failed (%lu)", GetLastError());
        *detail = buffer;
        return false;
    }
    std::memcpy(trampoline, g_hook_target, stolen);
    static constexpr uint8_t kJump[] = {0xFF, 0x25, 0x00, 0x00, 0x00, 0x00};
    std::memcpy(trampoline + stolen, kJump, sizeof(kJump));
    const auto return_address = reinterpret_cast<uintptr_t>(g_hook_target) + stolen;
    std::memcpy(trampoline + stolen + sizeof(kJump), &return_address, sizeof(return_address));
    DWORD old_protect = 0;
    if (!VirtualProtect(trampoline, stolen + 16, PAGE_EXECUTE_READ, &old_protect)) {
        char buffer[128];
        _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                    "VirtualProtect trampoline failed (%lu)", GetLastError());
        *detail = buffer;
        VirtualFree(trampoline, 0, MEM_RELEASE);
        return false;
    }

    g_trampoline = trampoline;
    g_real_LoadLibraryExW = reinterpret_cast<LoadLibraryExWFn>(trampoline);

    std::vector<HANDLE> threads;
    if (!SuspendOtherThreads(&threads)) {
        *detail = "could not suspend other target threads";
        VirtualFree(trampoline, 0, MEM_RELEASE);
        g_trampoline = nullptr;
        g_real_LoadLibraryExW = nullptr;
        return false;
    }

    bool patched = false;
    DWORD target_old = 0;
    if (VirtualProtect(g_hook_target, stolen, PAGE_EXECUTE_READWRITE, &target_old)) {
        auto* destination = reinterpret_cast<uint8_t*>(g_hook_target);
        const auto actual_hook = reinterpret_cast<uintptr_t>(&GuardLoadLibraryExW);
        std::memcpy(destination, kJump, sizeof(kJump));
        std::memcpy(destination + sizeof(kJump), &actual_hook, sizeof(actual_hook));
        if (stolen > sizeof(kJump) + sizeof(actual_hook)) {
            std::memset(destination + sizeof(kJump) + sizeof(actual_hook), 0x90,
                        stolen - sizeof(kJump) - sizeof(actual_hook));
        }
        FlushInstructionCache(GetCurrentProcess(), g_hook_target, stolen);
        const auto* probe = reinterpret_cast<const uint8_t*>(g_hook_target);
        Logf("after patch: %02X %02X %02X %02X %02X %02X %02X %02X",
             probe[0], probe[1], probe[2], probe[3], probe[4], probe[5], probe[6], probe[7]);
        DWORD ignored = 0;
        VirtualProtect(g_hook_target, stolen, target_old, &ignored);
        patched = true;
    } else {
        char buffer[128];
        _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                    "VirtualProtect target failed (%lu)", GetLastError());
        *detail = buffer;
    }

    ResumeThreads(&threads);
    if (!patched) {
        VirtualFree(trampoline, 0, MEM_RELEASE);
        g_trampoline = nullptr;
        g_real_LoadLibraryExW = nullptr;
        return false;
    }

    char buffer[160];
    _snprintf_s(buffer, sizeof(buffer), _TRUNCATE,
                "stole %zu bytes; target=%p trampoline=%p", stolen, g_hook_target, trampoline);
    *detail = buffer;
    return true;
}

HMODULE WINAPI GuardLoadLibraryExW(LPCWSTR lib_file_name, HANDLE file, DWORD flags) {
    if (IsAceRequest(lib_file_name)) {
        wcsncpy_s(g_requested_path, lib_file_name ? lib_file_name : L"", _TRUNCATE);
        LogWide("LoadLibraryExW ACE request", lib_file_name);
        if (g_stub_path[0] && GetFileAttributesW(g_stub_path) != INVALID_FILE_ATTRIBUTES) {
            LogWide("redirecting ACE load to stub", g_stub_path);
            HMODULE module = g_real_LoadLibraryExW(g_stub_path, nullptr, flags);
            if (module) return module;
            Logf("stub load failed err=%lu", GetLastError());
        } else {
            Logf("stub path missing; forwarding original request");
        }
    }
    static LONG passthrough_calls = 0;
    if (InterlockedIncrement(&passthrough_calls) <= 12) {
        LogWide("LoadLibraryExW passthrough", lib_file_name);
    }
    return g_real_LoadLibraryExW(lib_file_name, file, flags);
}

DWORD WINAPI GuardPostCheckThread(LPVOID) {
    const auto* probe = reinterpret_cast<const uint8_t*>(g_hook_target);
    for (int step = 1; step <= 4; ++step) {
        Sleep(500);
        Logf("post-check %d: %02X %02X %02X %02X %02X %02X %02X %02X",
             step, probe[0], probe[1], probe[2], probe[3], probe[4], probe[5], probe[6], probe[7]);
    }
    HMODULE probe_module = LoadLibraryW(L"kernel32.dll");
    Logf("post-check LoadLibraryW(kernel32)=%p", probe_module);
    return 0;
}

DWORD WINAPI GuardInitThread(LPVOID) {
    // Let the injector's LoadLibraryW call return before patching the loader.
    Sleep(400);
    Logf("guard init thread starting");

    ResolveStubPath();
    LogWide("stub path", g_stub_path);

    g_kernelbase = GetModuleHandleW(L"kernelbase.dll");
    if (g_kernelbase) {
        g_hook_target = reinterpret_cast<void*>(GetProcAddress(g_kernelbase, "LoadLibraryExW"));
    }
    if (!g_hook_target) {
        g_hook_target = reinterpret_cast<void*>(GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryExW"));
    }
    if (!g_hook_target) {
        Logf("LoadLibraryExW not resolved");
        return 1;
    }

    std::string detail;
    if (!InstallLoadLibraryHook(&detail)) {
        Logf("hook install failed: %s", detail.c_str());
        return 1;
    }
    g_hook_installed = true;
    Logf("hook installed: %s", detail.c_str());
    HANDLE check_thread = CreateThread(nullptr, 0, &GuardPostCheckThread, nullptr, 0, nullptr);
    if (check_thread) CloseHandle(check_thread);
    return 0;
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_self_module = module;
        DisableThreadLibraryCalls(module);
        HANDLE thread = CreateThread(nullptr, 0, &GuardInitThread, nullptr, 0, nullptr);
        if (thread) CloseHandle(thread);
    }
    return TRUE;
}
