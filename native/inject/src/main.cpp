// aurainject: elevated loader for the Phase A bootstrap module.
//
// The client is started by its launcher with an elevated token, so a
// medium-integrity process cannot even read its window procedure. This tool
// carries a requireAdministrator manifest and refuses to pretend otherwise.
#include <windows.h>

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "injector.hpp"
#include "privilege.hpp"
#include "target.hpp"

namespace {

void Usage() {
    std::fwprintf(stderr,
                  L"aurainject 0.1.0 (Phase A loader)\n"
                  L"  aurainject list [needle]                  installed/eligible processes\n"
                  L"  aurainject guard                          ACE artefacts and elevation state\n"
                  L"  aurainject probe --pid N                   per-right OpenProcess diagnostic\n"
                  L"  aurainject dump --pid N [--workdir DIR] [--timeout SEC]\n"
                  L"  aurainject inject --pid N [--dll PATH]\n"
                  L"  aurainject eject  --pid N [--dll PATH]\n");
}

std::wstring ExeDirectory() {
    wchar_t path[32768] = {};
    const DWORD len = GetModuleFileNameW(nullptr, path, static_cast<DWORD>(std::size(path)));
    std::wstring text(path, len);
    const size_t slash = text.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring(L".") : text.substr(0, slash);
}

std::wstring Join(const std::wstring& dir, const std::wstring& name) {
    if (dir.empty()) return name;
    return dir + L"\\" + name;
}

bool Exists(const std::wstring& path) {
    return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
}

std::wstring ArgValue(const std::vector<std::wstring>& args, const std::wstring& flag,
                      const std::wstring& fallback) {
    for (size_t i = 0; i + 1 < args.size(); ++i) {
        if (_wcsicmp(args[i].c_str(), flag.c_str()) == 0) return args[i + 1];
    }
    return fallback;
}

// Copy the bootstrap module next to a per-run directory: the module writes its
// dump beside itself, so the work directory defines where the artefacts land.
bool StageModule(const std::wstring& source, const std::wstring& workdir,
                 const std::wstring& name, std::wstring* staged) {
    CreateDirectoryW(workdir.c_str(), nullptr);
    const std::wstring target = Join(workdir, name);
    if (!CopyFileW(source.c_str(), target.c_str(), FALSE)) {
        std::fwprintf(stderr, L"stage failed (%lu) %s\n", GetLastError(), target.c_str());
        return false;
    }
    *staged = target;
    return true;
}

int CommandList(const std::vector<std::wstring>& args) {
    const std::wstring needle = args.size() > 2 ? args[2] : L"";
    const auto targets = aura::FindTargets(needle);
    if (targets.empty()) {
        std::wprintf(L"no process matched \"%s\"\n", needle.c_str());
        return 1;
    }
    std::wprintf(L"%-7s %-38s %-9s %-9s %s\n", L"pid", L"image", L"elevated", L"vm_read", L"note");
    for (const auto& t : targets) {
        std::wprintf(L"%-7lu %-38.38s %-9s %-9s %s\n", t.pid, t.image.c_str(),
                     t.elevated ? L"yes" : L"no", t.accessible ? L"yes" : L"no", t.note.c_str());
    }
    return 0;
}

int CommandGuard() {
    std::wprintf(L"elevated: %s\n", aura::IsElevated() ? L"yes" : L"no");
    std::wstring error;
    if (!aura::EnableDebugPrivilege(&error)) {
        std::wprintf(L"SeDebugPrivilege: %s\n", error.c_str());
    } else {
        std::wprintf(L"SeDebugPrivilege: enabled\n");
    }
    struct Marker {
        const wchar_t* label;
        const wchar_t* path;
    };
    const Marker markers[] = {
        {L"ACE-BASE.sys", L"D:\\game\\SilverPalaceLauncherCN\\Silver Palace\\SilverPalace\\Binaries\\Win64\\AntiCheatExpert\\ACE-BASE.sys"},
        {L"ACE-Service64.exe", L"D:\\game\\SilverPalaceLauncherCN\\Silver Palace\\SilverPalace\\Binaries\\Win64\\AntiCheatExpert\\ACE-Service64.exe"},
        {L"ACE-Base64.dll", L"D:\\game\\SilverPalaceLauncherCN\\Silver Palace\\SilverPalace\\Binaries\\Win64\\AntiCheatExpert\\ACE-Base64.dll"},
    };
    for (const auto& m : markers) {
        std::wprintf(L"%-18s %s\n", m.label, Exists(m.path) ? L"present on disk" : L"absent");
    }
    for (const wchar_t* name : {L"ACE-Service64", L"ACE-Setup64", L"AntiCheatExpert"}) {
        const auto found = aura::FindTargets(name);
        std::wprintf(L"%-18s %s\n", name, found.empty() ? L"no process" : L"RUNNING");
    }
    // The client must be listed so the operator sees whether its guard is up.
    for (const auto& t : aura::FindTargets(L"SilverPalaceClient-Win64-Shipping")) {
        std::wprintf(L"client             pid=%lu elevated=%s vm_read=%s\n", t.pid,
                     t.elevated ? L"yes" : L"no", t.accessible ? L"yes" : L"no");
    }
    return 0;
}

std::wstring TempDirectory() {
    wchar_t temp[32768] = {};
    if (!GetTempPathW(static_cast<DWORD>(std::size(temp)), temp)) return L"C:\\Windows\\Temp";
    return temp;
}

// The injected module cannot know the work directory: LoadLibraryW carries no
// arguments. Drop it in %TEMP%\aura-inject\auradump.cfg, which the module reads
// before touching any Win32 call that could fail silently.
bool WriteDumpConfig(const std::wstring& workdir) {
    const std::wstring dir = TempDirectory() + L"aura-inject";
    CreateDirectoryW(dir.c_str(), nullptr);
    const int needed = WideCharToMultiByte(CP_UTF8, 0, workdir.c_str(),
                                           static_cast<int>(workdir.size()), nullptr, 0, nullptr,
                                           nullptr);
    std::string utf8(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, workdir.c_str(), static_cast<int>(workdir.size()), utf8.data(),
                        needed, nullptr, nullptr);
    const std::wstring path = dir + L"\\auradump.cfg";
    const HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    DWORD written = 0;
    const bool ok = WriteFile(file, utf8.data(), static_cast<DWORD>(utf8.size()), &written, nullptr);
    CloseHandle(file);
    return ok;
}

bool CopyTrace(uint32_t pid, const std::wstring& workdir) {
    const std::wstring source = TempDirectory() + L"aura-inject\\dllmain_" +
                                std::to_wstring(pid) + L".trace";
    if (GetFileAttributesW(source.c_str()) == INVALID_FILE_ATTRIBUTES) return false;
    const std::wstring target = workdir + L"\\dllmain_" + std::to_wstring(pid) + L".trace";
    return CopyFileW(source.c_str(), target.c_str(), FALSE) != FALSE;
}

int CommandThreadProbe(const std::vector<std::wstring>& args) {
    const std::wstring pid_text = ArgValue(args, L"--pid", L"");
    const std::wstring name = ArgValue(args, L"--name", L"");
    std::wstring resolved = pid_text;
    if (resolved.empty() && !name.empty()) {
        const auto targets = aura::FindTargets(name);
        if (targets.empty()) {
            std::fwprintf(stderr, L"no process matched \"%s\"\n", name.c_str());
            return 1;
        }
        resolved = std::to_wstring(targets.front().pid);
    }
    const uint32_t pid = static_cast<uint32_t>(_wtoi(resolved.c_str()));
    if (!pid) {
        std::fwprintf(stderr, L"--pid or --name is required\n");
        return 2;
    }
    const HANDLE process = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION |
            PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!process) {
        std::fwprintf(stderr, L"OpenProcess denied (%lu)\n", GetLastError());
        return 1;
    }
    // GetCurrentProcessId takes no arguments and returns the target's own pid.
    // A thread that reports -1 instead never executed the routine.
    const auto get_pid = reinterpret_cast<LPTHREAD_START_ROUTINE>(
        GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "GetCurrentProcessId"));
    const ULONGLONG started = GetTickCount64();
    const HANDLE thread = CreateRemoteThread(process, nullptr, 0, get_pid, nullptr, 0, nullptr);
    if (!thread) {
        std::fwprintf(stderr, L"CreateRemoteThread failed (%lu)\n", GetLastError());
        CloseHandle(process);
        return 1;
    }
    const DWORD wait = WaitForSingleObject(thread, 5000);
    DWORD exit_code = 0;
    GetExitCodeThread(thread, &exit_code);
    const ULONGLONG elapsed = GetTickCount64() - started;
    CloseHandle(thread);
    std::wprintf(L"GetCurrentProcessId thread: wait=%lu exit=0x%08lx (%lu) elapsed=%llums pid=%lu\n",
                 wait, static_cast<unsigned long>(exit_code), static_cast<unsigned long>(exit_code),
                 elapsed, pid);
    std::wprintf(L"verdict: %s\n",
                 exit_code == pid ? L"remote thread executes normally"
                                  : L"remote thread did not run the routine");

    // Sleep(2000) must take about two seconds if the thread is really alive.
    const auto sleep_fn = reinterpret_cast<LPTHREAD_START_ROUTINE>(
        GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "Sleep"));
    const ULONGLONG started2 = GetTickCount64();
    const HANDLE sleeper = CreateRemoteThread(process, nullptr, 0, sleep_fn,
                                              reinterpret_cast<void*>(2000), 0, nullptr);
    if (sleeper) {
        const DWORD wait2 = WaitForSingleObject(sleeper, 6000);
        DWORD code2 = 0;
        GetExitCodeThread(sleeper, &code2);
        CloseHandle(sleeper);
        std::wprintf(L"Sleep(2000) thread: wait=%lu exit=0x%08lx elapsed=%llums\n", wait2,
                     static_cast<unsigned long>(code2), GetTickCount64() - started2);
    }
    // Does LoadLibraryW itself work inside the target? A packer that wants to
    // keep foreign modules out usually hooks exactly this.
    const std::wstring probe_dll = ArgValue(args, L"--dll", L"C:\\Windows\\System32\\version.dll");
    {
        const SIZE_T bytes = (probe_dll.size() + 1) * sizeof(wchar_t);
        void* remote = VirtualAllocEx(process, nullptr, bytes, MEM_COMMIT | MEM_RESERVE,
                                      PAGE_READWRITE);
        if (remote) {
            WriteProcessMemory(process, remote, probe_dll.c_str(), bytes, nullptr);
            const auto load = reinterpret_cast<LPTHREAD_START_ROUTINE>(
                GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW"));
            const ULONGLONG t0 = GetTickCount64();
            const HANDLE h = CreateRemoteThread(process, nullptr, 0, load, remote, 0, nullptr);
            if (h) {
                WaitForSingleObject(h, 10000);
                DWORD code = 0;
                GetExitCodeThread(h, &code);
                CloseHandle(h);
                std::wprintf(L"LoadLibraryW(%s): exit=0x%08lx elapsed=%llums\n", probe_dll.c_str(),
                             static_cast<unsigned long>(code), GetTickCount64() - t0);
            } else {
                std::wprintf(L"LoadLibraryW thread failed (%lu)\n", GetLastError());
            }
            VirtualFreeEx(process, remote, 0, MEM_RELEASE);
        }
    }
    // Can the target execute code from private memory? ACG / dynamic-code
    // policy would refuse this, and manual mapping depends on it.
    {
        void* rwx = VirtualAllocEx(process, nullptr, 0x1000,
                                   MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
        if (!rwx) {
            std::wprintf(L"private RWX: refused (%lu)\n", GetLastError());
        } else {
            const unsigned char stub[] = {0x31, 0xC0, 0xC3};  // xor eax,eax; ret
            WriteProcessMemory(process, rwx, stub, sizeof(stub), nullptr);
            const HANDLE h = CreateRemoteThread(
                process, nullptr, 0, reinterpret_cast<LPTHREAD_START_ROUTINE>(rwx), nullptr, 0,
                nullptr);
            if (h) {
                WaitForSingleObject(h, 5000);
                DWORD code = 0;
                GetExitCodeThread(h, &code);
                CloseHandle(h);
                std::wprintf(L"private RWX stub: exit=0x%08lx (0 means it executed)\n",
                             static_cast<unsigned long>(code));
            } else {
                std::wprintf(L"private RWX thread failed (%lu)\n", GetLastError());
            }
            VirtualFreeEx(process, rwx, 0, MEM_RELEASE);
        }
    }

    CloseHandle(process);
    return 0;
}

int CommandProbe(const std::vector<std::wstring>& args) {
    std::wstring pid_text = ArgValue(args, L"--pid", L"");
    const std::wstring name = ArgValue(args, L"--name", L"");
    if (pid_text.empty() && !name.empty()) {
        const auto targets = aura::FindTargets(name);
        if (targets.empty()) {
            std::fwprintf(stderr, L"no process matched \"%s\"\n", name.c_str());
            return 1;
        }
        pid_text = std::to_wstring(targets.front().pid);
    }
    const uint32_t pid = static_cast<uint32_t>(_wtoi(pid_text.c_str()));
    if (!pid) {
        std::fwprintf(stderr, L"--pid or --name is required\n");
        return 2;
    }
    aura::TargetInfo info;
    aura::DescribeTarget(pid, &info);
    std::wprintf(L"pid=%lu elevated=%s image=%s\n", pid, info.elevated ? L"yes" : L"no",
                 info.image.c_str());
    struct Mask {
        const wchar_t* label;
        DWORD access;
    };
    const Mask masks[] = {
        {L"QUERY_LIMITED", PROCESS_QUERY_LIMITED_INFORMATION},
        {L"VM_READ", PROCESS_VM_READ},
        {L"VM_OPERATION", PROCESS_VM_OPERATION},
        {L"VM_WRITE", PROCESS_VM_WRITE},
        {L"CREATE_THREAD", PROCESS_CREATE_THREAD},
        {L"ALL_ACCESS", PROCESS_ALL_ACCESS},
    };
    int denied = 0;
    for (const auto& mask : masks) {
        const HANDLE process = OpenProcess(mask.access, FALSE, pid);
        if (process) {
            std::wprintf(L"  %-15s ok\n", mask.label);
            CloseHandle(process);
        } else {
            std::wprintf(L"  %-15s denied (%lu)\n", mask.label, GetLastError());
            ++denied;
        }
    }
    // A protected (PPL) target refuses even an elevated caller; error 5 on
    // CREATE_THREAD with QUERY_LIMITED granted is the usual signature.
    std::wprintf(L"verdict: %s\n", denied == 0 ? L"all rights granted" :
                 (denied >= 3 ? L"target looks protected - injection will fail" :
                                L"partial access only"));
    return denied == 0 ? 0 : 1;
}

int CommandApc(const std::vector<std::wstring>& args) {
    const std::wstring pid_text = ArgValue(args, L"--pid", L"");
    const std::wstring dll_path = ArgValue(args, L"--dll", L"");
    const uint32_t pid = static_cast<uint32_t>(_wtoi(pid_text.c_str()));
    if (!pid || dll_path.empty() || !Exists(dll_path)) {
        std::fwprintf(stderr, L"--pid and an existing --dll are required\n");
        return 2;
    }
    const auto result = aura::InjectByApc(pid, dll_path, 8000);
    std::wprintf(L"apc  %s exit=0x%08lx %s %s %s\n", result.ok ? L"ok" : L"failed",
                 static_cast<unsigned long>(result.thread_exit), result.note.c_str(),
                 result.remote_base.c_str(), result.diagnostics.c_str());
    return result.ok ? 0 : 1;
}

int CommandDump(const std::vector<std::wstring>& args) {
    std::wstring pid_text = ArgValue(args, L"--pid", L"");
    const std::wstring name = ArgValue(args, L"--name", L"");
    if (pid_text.empty() && !name.empty()) {
        const auto targets = aura::FindTargets(name);
        if (targets.empty()) {
            std::fwprintf(stderr, L"no process matched \"%s\"\n", name.c_str());
            return 1;
        }
        pid_text = std::to_wstring(targets.front().pid);
        std::wprintf(L"resolved %s -> pid %s\n", name.c_str(), pid_text.c_str());
    }
    if (pid_text.empty()) {
        std::fwprintf(stderr, L"--pid or --name is required\n");
        return 2;
    }
    const uint32_t pid = static_cast<uint32_t>(_wtoi(pid_text.c_str()));
    if (!pid) {
        std::fwprintf(stderr, L"--pid must be a process id\n");
        return 2;
    }
    const std::wstring here = ExeDirectory();
    const std::wstring dll_source = Join(here, L"auradump.dll");
    if (!Exists(dll_source)) {
        std::fwprintf(stderr, L"auradump.dll missing beside the loader: %s\n", dll_source.c_str());
        return 2;
    }
    wchar_t temp[32768] = {};
    GetTempPathW(static_cast<DWORD>(std::size(temp)), temp);
    const std::wstring default_dir =
        Join(temp, L"aura-inject\\" + std::to_wstring(pid));
    const std::wstring workdir = ArgValue(args, L"--workdir", default_dir);
    const long timeout = _wtoi(ArgValue(args, L"--timeout", L"60").c_str());

    // Stage under a unique name: a module left loaded by an earlier attempt
    // keeps the previous file locked, and CopyFile over it would fail.
    std::wstring staged;
    const std::wstring staged_name =
        L"auradump_" + std::to_wstring(pid) + L"_" + std::to_wstring(GetTickCount64()) + L".dll";
    if (!StageModule(dll_source, workdir, staged_name, &staged)) return 1;
    if (!WriteDumpConfig(workdir)) {
        std::fwprintf(stderr, L"warning: could not write %s\n",
                      (TempDirectory() + L"aura-inject\\auradump.cfg").c_str());
    }
    // Remove a trace from an earlier run so the next one is unambiguous.
    DeleteFileW((TempDirectory() + L"aura-inject\\dllmain_" + std::to_wstring(pid) +
                 L".trace").c_str());

    aura::TargetInfo info;
    aura::DescribeTarget(pid, &info);
    std::wprintf(L"target  pid=%lu elevated=%s vm_read=%s\n", pid, info.elevated ? L"yes" : L"no",
                 info.accessible ? L"yes" : L"no");

    const auto result = aura::InjectLibrary(pid, staged, 15000);
    std::wprintf(L"inject  %s exit=0x%08lx %s %s %s\n", result.ok ? L"ok" : L"failed", static_cast<unsigned long>(result.thread_exit), result.note.c_str(), result.diagnostics.c_str(),
                 result.remote_base.c_str());
    if (!result.ok) {
        std::fwprintf(stderr, L"Win32 error %lu\n", result.last_error);
        return 1;
    }

    const std::wstring base_name = L"dump_" + std::to_wstring(pid);
    const std::wstring json_path = Join(workdir, base_name + L".json");
    const std::wstring bin_path = Join(workdir, base_name + L".bin");
    const ULONGLONG deadline = GetTickCount64() + static_cast<ULONGLONG>(timeout) * 1000;
    while (GetTickCount64() < deadline) {
        if (Exists(json_path) && Exists(bin_path)) break;
        Sleep(250);
    }
    const bool json_ok = Exists(json_path);
    const bool bin_ok = Exists(bin_path);
    if (bin_ok) {
        WIN32_FILE_ATTRIBUTE_DATA data{};
        if (GetFileAttributesExW(bin_path.c_str(), GetFileExInfoStandard, &data)) {
            const ULONGLONG size =
                (static_cast<ULONGLONG>(data.nFileSizeHigh) << 32) | data.nFileSizeLow;
            std::wprintf(L"dump    %s (%llu bytes)\n", bin_path.c_str(), size);
        }
    }
    if (json_ok) std::wprintf(L"meta    %s\n", json_path.c_str());
    if (CopyTrace(pid, workdir)) {
        std::wprintf(L"trace   %s\n",
                     (workdir + L"\\dllmain_" + std::to_wstring(pid) + L".trace").c_str());
    }
    if (!bin_ok || !json_ok) {
        std::fwprintf(stderr, L"artefacts incomplete, see the trace above; check %s\n",
                      workdir.c_str());
        return 1;
    }
    uint32_t eject_error = 0;
    if (aura::EjectLibrary(pid, staged, &eject_error)) {
        std::wprintf(L"eject   ok\n");
    } else {
        std::wprintf(L"eject   skipped (module already unloaded or error %lu)\n", eject_error);
    }
    return 0;
}

int CommandInject(const std::vector<std::wstring>& args, bool eject) {
    const std::wstring pid_text = ArgValue(args, L"--pid", L"");
    if (pid_text.empty()) {
        std::fwprintf(stderr, L"--pid is required\n");
        return 2;
    }
    const uint32_t pid = static_cast<uint32_t>(_wtoi(pid_text.c_str()));
    const std::wstring dll_path = ArgValue(args, L"--dll", Join(ExeDirectory(), L"auradump.dll"));
    if (!pid || !Exists(dll_path)) {
        std::fwprintf(stderr, L"--pid and an existing --dll are required\n");
        return 2;
    }
    if (eject) {
        uint32_t error = 0;
        const bool ok = aura::EjectLibrary(pid, dll_path, &error);
        std::wprintf(L"eject %s (%lu)\n", ok ? L"ok" : L"failed", error);
        return ok ? 0 : 1;
    }
    const auto result = aura::InjectLibrary(pid, dll_path, 15000);
    std::wprintf(L"inject %s note=%s base=%s err=%lu\n", result.ok ? L"ok" : L"failed",
                 result.note.c_str(), result.remote_base.c_str(), result.last_error);
    return result.ok ? 0 : 1;
}

}  // namespace

int wmain(int argc, wchar_t** argv) {
    std::vector<std::wstring> args(argv, argv + argc);
    if (argc < 2) {
        Usage();
        return 2;
    }
    const std::wstring command = args[1];
    if (!aura::IsElevated()) {
        std::fwprintf(stderr,
                      L"warning: this loader is not elevated; the client runs elevated and will "
                      L"reject reading and injection\n");
    }
    std::wstring privilege_error;
    if (!aura::EnableDebugPrivilege(&privilege_error)) {
        std::fwprintf(stderr, L"warning: %s\n", privilege_error.c_str());
    }
    if (_wcsicmp(command.c_str(), L"list") == 0) return CommandList(args);
    if (_wcsicmp(command.c_str(), L"guard") == 0) return CommandGuard();
    if (_wcsicmp(command.c_str(), L"apc") == 0) return CommandApc(args);
    if (_wcsicmp(command.c_str(), L"threadprobe") == 0) return CommandThreadProbe(args);
    if (_wcsicmp(command.c_str(), L"probe") == 0) return CommandProbe(args);
    if (_wcsicmp(command.c_str(), L"dump") == 0) return CommandDump(args);
    if (_wcsicmp(command.c_str(), L"inject") == 0) return CommandInject(args, false);
    if (_wcsicmp(command.c_str(), L"eject") == 0) return CommandInject(args, true);
    Usage();
    return 2;
}



