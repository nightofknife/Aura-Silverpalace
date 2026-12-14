#include "injector.hpp"

#include <windows.h>
#include <tlhelp32.h>

#include <vector>

namespace aura {
namespace {

constexpr SIZE_T kPathBytes = 32768 * sizeof(wchar_t);

void* RemoteModuleBase(HANDLE process, const std::wstring& dll_path) {
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32,
                                                     GetProcessId(process));
    if (snapshot == INVALID_HANDLE_VALUE) {
        return nullptr;
    }
    const size_t slash = dll_path.find_last_of(L"\\/");
    const std::wstring leaf =
        slash == std::wstring::npos ? dll_path : dll_path.substr(slash + 1);
    void* base = nullptr;
    MODULEENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (Module32FirstW(snapshot, &entry)) {
        do {
            if (_wcsicmp(entry.szModule, leaf.c_str()) == 0) {
                base = entry.modBaseAddr;
                break;
            }
        } while (Module32NextW(snapshot, &entry));
    }
    CloseHandle(snapshot);
    return base;
}

// A module address is only valid inside the process that owns it. kernel32 is
// normally mapped at the same base in every process of a session, but an
// elevated target with its own loader can differ, and then CreateRemoteThread
// starts the thread at a bogus address and the failure looks like success
// because the thread's exit code is a STATUS_* value rather than zero.
uintptr_t RemoteLoadLibrary(HANDLE process) {
    const HMODULE local_kernel = GetModuleHandleW(L"kernel32.dll");
    const auto local_load = reinterpret_cast<uintptr_t>(GetProcAddress(local_kernel, "LoadLibraryW"));
    if (!local_kernel || !local_load) return 0;
    uintptr_t remote_kernel = 0;
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32,
                                                     GetProcessId(process));
    if (snapshot != INVALID_HANDLE_VALUE) {
        MODULEENTRY32W entry{};
        entry.dwSize = sizeof(entry);
        if (Module32FirstW(snapshot, &entry)) {
            do {
                if (_wcsicmp(entry.szModule, L"kernel32.dll") == 0) {
                    remote_kernel = reinterpret_cast<uintptr_t>(entry.modBaseAddr);
                    break;
                }
            } while (Module32NextW(snapshot, &entry));
        }
        CloseHandle(snapshot);
    }
    if (!remote_kernel) return local_load;
    return remote_kernel + (local_load - reinterpret_cast<uintptr_t>(local_kernel));
}

}  // namespace

InjectResult InjectLibrary(uint32_t pid, const std::wstring& dll_path, DWORD timeout_ms) {
    InjectResult result;
    result.module = dll_path;
    if (GetFileAttributesW(dll_path.c_str()) == INVALID_FILE_ATTRIBUTES) {
        result.note = L"dll not found";
        result.last_error = ERROR_FILE_NOT_FOUND;
        return result;
    }
    const HANDLE process = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION |
            PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!process) {
        result.last_error = GetLastError();
        result.note = L"OpenProcess(PROCESS_CREATE_THREAD|VM_*) denied";
        return result;
    }
    const SIZE_T bytes = (dll_path.size() + 1) * sizeof(wchar_t);
    if (bytes > kPathBytes) {
        CloseHandle(process);
        result.note = L"path too long";
        return result;
    }
    void* remote = VirtualAllocEx(process, nullptr, bytes, MEM_COMMIT | MEM_RESERVE,
                                  PAGE_READWRITE);
    if (!remote) {
        result.last_error = GetLastError();
        result.note = L"VirtualAllocEx failed";
        CloseHandle(process);
        return result;
    }
    bool ok = false;
    do {
        if (!WriteProcessMemory(process, remote, dll_path.c_str(), bytes, nullptr)) {
            result.last_error = GetLastError();
            result.note = L"WriteProcessMemory failed";
            break;
        }
        const HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
        const auto local_load = reinterpret_cast<LPTHREAD_START_ROUTINE>(
            GetProcAddress(kernel, "LoadLibraryW"));
        if (!local_load) {
            result.note = L"LoadLibraryW not found";
            break;
        }
        const uintptr_t remote_load = RemoteLoadLibrary(process);
        if (!remote_load) {
            result.note = L"cannot resolve remote LoadLibraryW";
            break;
        }
        {
            wchar_t buffer[256] = {};
            swprintf_s(buffer,
                       L"local_kernel=0x%llx local_load=0x%llx remote_start=0x%llx param=0x%llx",
                       static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(kernel)),
                       static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(local_load)),
                       static_cast<unsigned long long>(remote_load),
                       static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(remote)));
            result.diagnostics = buffer;
        }
        const auto start = reinterpret_cast<LPTHREAD_START_ROUTINE>(remote_load);
        const HANDLE thread =
            CreateRemoteThread(process, nullptr, 0, start, remote, 0, nullptr);
        if (!thread) {
            result.last_error = GetLastError();
            result.note = L"CreateRemoteThread failed";
            break;
        }
        const DWORD wait = WaitForSingleObject(thread, timeout_ms);
        DWORD exit_code = 0;
        if (wait == WAIT_OBJECT_0) {
            GetExitCodeThread(thread, &exit_code);
        } else {
            result.note = L"loader thread did not finish in time";
        }
        CloseHandle(thread);
        result.thread_exit = exit_code;
        if (!result.note.empty()) {
            break;
        }
        // A STATUS_* code means the remote thread faulted instead of returning
        // HMODULE; treating it as success hid exactly that in the client.
        if (exit_code == 0) {
            result.note = L"LoadLibraryW returned 0 (load refused inside target)";
            break;
        }
        if (exit_code >= 0xC0000000u) {
            result.last_error = exit_code;
            result.note = L"loader thread faulted";
            break;
        }
        ok = true;
        if (void* base = RemoteModuleBase(process, dll_path)) {
            wchar_t text[32] = {};
            swprintf_s(text, L"0x%llx", reinterpret_cast<unsigned long long>(base));
            result.remote_base = text;
        }
    } while (false);
    VirtualFreeEx(process, remote, 0, MEM_RELEASE);
    CloseHandle(process);
    result.ok = ok;
    return result;
}

// APC delivery: no new thread and no private-memory entry point, so a guard
// that inspects thread start addresses never sees us. It needs one alertable
// thread in the target, which UE's worker threads usually provide.
InjectResult InjectByApc(uint32_t pid, const std::wstring& dll_path, DWORD timeout_ms) {
    InjectResult result;
    result.module = dll_path;
    if (GetFileAttributesW(dll_path.c_str()) == INVALID_FILE_ATTRIBUTES) {
        result.note = L"dll not found";
        return result;
    }
    const HANDLE process = OpenProcess(
        PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
        FALSE, pid);
    if (!process) {
        result.last_error = GetLastError();
        result.note = L"OpenProcess denied";
        return result;
    }
    const SIZE_T bytes = (dll_path.size() + 1) * sizeof(wchar_t);
    void* remote = VirtualAllocEx(process, nullptr, bytes, MEM_COMMIT | MEM_RESERVE,
                                  PAGE_READWRITE);
    if (!remote) {
        result.last_error = GetLastError();
        result.note = L"VirtualAllocEx failed";
        CloseHandle(process);
        return result;
    }
    WriteProcessMemory(process, remote, dll_path.c_str(), bytes, nullptr);
    const uintptr_t remote_load = RemoteLoadLibrary(process);

    // Queue on every thread of the target: only alertable waits will deliver.
    uint32_t queued = 0;
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    if (snapshot != INVALID_HANDLE_VALUE) {
        THREADENTRY32 entry{};
        entry.dwSize = sizeof(entry);
        if (Thread32First(snapshot, &entry)) {
            do {
                if (entry.th32OwnerProcessID != pid) continue;
                const HANDLE thread =
                    OpenThread(THREAD_SET_CONTEXT | THREAD_QUERY_INFORMATION, FALSE,
                               entry.th32ThreadID);
                if (!thread) continue;
                if (QueueUserAPC(reinterpret_cast<PAPCFUNC>(remote_load), thread,
                                 reinterpret_cast<ULONG_PTR>(remote))) {
                    ++queued;
                }
                CloseHandle(thread);
            } while (Thread32Next(snapshot, &entry));
        }
        CloseHandle(snapshot);
    }
    {
        wchar_t buffer[128] = {};
        swprintf_s(buffer, L"apc queued on %u thread(s)", queued);
        result.diagnostics = buffer;
    }
    // Give an alertable wait a chance to pick the APC up.
    const ULONGLONG deadline = GetTickCount64() + timeout_ms;
    void* base = nullptr;
    while (GetTickCount64() < deadline) {
        base = RemoteModuleBase(process, dll_path);
        if (base) break;
        Sleep(200);
    }
    if (base) {
        result.ok = true;
        wchar_t text[32] = {};
        swprintf_s(text, L"0x%llx", reinterpret_cast<unsigned long long>(base));
        result.remote_base = text;
    } else {
        result.note = L"apc not delivered";
    }
    VirtualFreeEx(process, remote, 0, MEM_RELEASE);
    CloseHandle(process);
    return result;
}

bool EjectLibrary(uint32_t pid, const std::wstring& dll_path, uint32_t* last_error) {    if (last_error) *last_error = 0;
    const HANDLE process = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION |
            PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!process) {
        if (last_error) *last_error = GetLastError();
        return false;
    }
    bool ok = false;
    void* base = RemoteModuleBase(process, dll_path);
    do {
        if (!base) {
            if (last_error) *last_error = ERROR_MOD_NOT_FOUND;
            break;
        }
        const HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
        const auto free_library = reinterpret_cast<LPTHREAD_START_ROUTINE>(
            GetProcAddress(kernel, "FreeLibrary"));
        if (!free_library) {
            break;
        }
        const HANDLE thread =
            CreateRemoteThread(process, nullptr, 0, free_library, base, 0, nullptr);
        if (!thread) {
            if (last_error) *last_error = GetLastError();
            break;
        }
        WaitForSingleObject(thread, 5000);
        CloseHandle(thread);
        ok = true;
    } while (false);
    CloseHandle(process);
    return ok;
}

}  // namespace aura
