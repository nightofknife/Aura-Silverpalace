#pragma once
#include <windows.h>

#include <cstdint>
#include <string>

namespace aura {

// Classic remote LoadLibraryW. It leaves a visible module in the target and a
// thread that CreateRemoteThread started; both are exactly what a kernel
// anti-cheat looks for, so the caller verifies the guard state first.
struct InjectResult {
    bool ok = false;
    uint32_t last_error = 0;
    uint32_t thread_exit = 0;   // raw remote-thread exit code, HMODULE or STATUS_*
    std::wstring module;        // absolute path that was requested
    std::wstring remote_base;   // resolved remote module base, when found
    std::wstring note;
    std::wstring diagnostics;
};

InjectResult InjectLibrary(uint32_t pid, const std::wstring& dll_path, DWORD timeout_ms);

InjectResult InjectByApc(uint32_t pid, const std::wstring& dll_path, DWORD timeout_ms);

// Best effort: unload a module that was injected with InjectLibrary.
bool EjectLibrary(uint32_t pid, const std::wstring& dll_path, uint32_t* last_error);

}  // namespace aura

