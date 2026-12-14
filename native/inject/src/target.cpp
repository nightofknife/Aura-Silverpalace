#include "target.hpp"

#include <windows.h>
#include <tlhelp32.h>

#include <algorithm>

namespace aura {
namespace {

std::wstring Lower(std::wstring text) {
    std::transform(text.begin(), text.end(), text.begin(),
                   [](wchar_t c) { return static_cast<wchar_t>(towlower(c)); });
    return text;
}

bool ProcessElevated(HANDLE process) {
    HANDLE token = nullptr;
    if (!OpenProcessToken(process, TOKEN_QUERY, &token)) {
        return false;
    }
    TOKEN_ELEVATION elevation{};
    DWORD size = sizeof(elevation);
    const bool ok = GetTokenInformation(token, TokenElevation, &elevation, size, &size) != FALSE;
    CloseHandle(token);
    return ok && elevation.TokenIsElevated != 0;
}

std::wstring QueryImagePath(HANDLE process) {
    wchar_t buffer[32768] = {};
    DWORD size = static_cast<DWORD>(std::size(buffer));
    if (!QueryFullProcessImageNameW(process, 0, buffer, &size)) {
        return {};
    }
    return std::wstring(buffer, size);
}

}  // namespace

std::vector<TargetInfo> FindTargets(const std::wstring& needle) {
    const std::wstring lowered = Lower(needle);
    std::vector<TargetInfo> found;
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) {
        return found;
    }
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (Process32FirstW(snapshot, &entry)) {
        do {
            const std::wstring name = entry.szExeFile;
            if (!lowered.empty() && Lower(name).find(lowered) == std::wstring::npos) {
                continue;
            }
            TargetInfo info;
            if (DescribeTarget(entry.th32ProcessID, &info)) {
                found.push_back(std::move(info));
            }
        } while (Process32NextW(snapshot, &entry));
    }
    CloseHandle(snapshot);
    return found;
}

bool DescribeTarget(uint32_t pid, TargetInfo* out) {
    if (!out || !pid) {
        return false;
    }
    TargetInfo info;
    info.pid = pid;
    // Query rights only: this succeeds on the protected client even when the
    // higher-integrity token still forbids VM_READ.
    const HANDLE process = OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION, FALSE, pid);
    if (process) {
        info.image = QueryImagePath(process);
        info.elevated = ProcessElevated(process);
        CloseHandle(process);
        const size_t slash = info.image.find_last_of(L"\\/");
        info.name = slash == std::wstring::npos ? info.image : info.image.substr(slash + 1);
    }
    const HANDLE probe = OpenProcess(PROCESS_VM_READ, FALSE, pid);
    if (probe) {
        info.accessible = true;
        CloseHandle(probe);
    } else {
        info.note = L"PROCESS_VM_READ denied (" + std::to_wstring(GetLastError()) + L")";
    }
    *out = std::move(info);
    return true;
}

}  // namespace aura
