#include "privilege.hpp"

#include <windows.h>

#include <cstdio>

namespace aura {
namespace {

std::wstring FormatError(DWORD code) {
    wchar_t buffer[512] = {};
    const DWORD written = FormatMessageW(
        FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, nullptr, code, 0,
        buffer, static_cast<DWORD>(std::size(buffer)), nullptr);
    if (!written) {
        return L"error " + std::to_wstring(code);
    }
    std::wstring text(buffer, written);
    while (!text.empty() && (text.back() == L'\r' || text.back() == L'\n' || text.back() == L' ')) {
        text.pop_back();
    }
    return text + L" (" + std::to_wstring(code) + L")";
}

}  // namespace

bool IsElevated() {
    HANDLE token = nullptr;
    // Pseudo handles are supported since Vista for the current process.
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
        return false;
    }
    TOKEN_ELEVATION elevation{};
    DWORD size = sizeof(elevation);
    const bool ok = GetTokenInformation(token, TokenElevation, &elevation, size, &size) != FALSE;
    CloseHandle(token);
    return ok && elevation.TokenIsElevated != 0;
}

bool EnableDebugPrivilege(std::wstring* error) {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &token)) {
        if (error) *error = L"OpenProcessToken: " + FormatError(GetLastError());
        return false;
    }
    LUID luid{};
    if (!LookupPrivilegeValueW(nullptr, SE_DEBUG_NAME, &luid)) {
        if (error) *error = L"LookupPrivilegeValue: " + FormatError(GetLastError());
        CloseHandle(token);
        return false;
    }
    TOKEN_PRIVILEGES privileges{};
    privileges.PrivilegeCount = 1;
    privileges.Privileges[0].Luid = luid;
    privileges.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
    const BOOL adjusted = AdjustTokenPrivileges(token, FALSE, &privileges, sizeof(privileges), nullptr, nullptr);
    const DWORD last = GetLastError();
    CloseHandle(token);
    if (!adjusted) {
        if (error) *error = L"AdjustTokenPrivileges: " + FormatError(last);
        return false;
    }
    if (last == ERROR_NOT_ALL_ASSIGNED) {
        if (error) *error = L"SeDebugPrivilege is not assigned to this token";
        return false;
    }
    return true;
}

}  // namespace aura
