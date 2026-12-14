// Phase A bootstrap module.
//
// The shipped client keeps its code section encrypted on disk (entropy 8.000,
// imports stripped, every section renamed ".std"), so offline disassembly of the
// installed file is useless. This module is injected once, reconstructs the
// already-decrypted image the loader mapped in this process, and records the
// game window procedure as address plus raw bytes. Everything else can then be
// resolved offline against a real image.
//
// It writes a line-by-line trace so a failure inside the target process is not
// silent: the loader redirects stdout to a file, and a crashed worker thread
// would otherwise leave no evidence at all.
#include <windows.h>
#include <tlhelp32.h>

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

namespace {

constexpr DWORD kMaxImage = 1200u * 1024u * 1024u;
constexpr size_t kWindowProcBytes = 512;

HANDLE g_trace = INVALID_HANDLE_VALUE;

void TraceOpen(const std::wstring& path) {
    g_trace = CreateFileW(path.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ, nullptr,
                          OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
}

void Trace(const char* text) {
    if (g_trace == INVALID_HANDLE_VALUE) return;
    SYSTEMTIME now{};
    GetLocalTime(&now);
    char line[1024] = {};
    const int head = std::snprintf(line, sizeof(line), "[%02u:%02u:%02u.%03u] ", now.wHour,
                                   now.wMinute, now.wSecond, now.wMilliseconds);
    const int tail = std::snprintf(line + head, sizeof(line) - head, "%s\r\n", text);
    DWORD written = 0;
    WriteFile(g_trace, line, static_cast<DWORD>(head + tail), &written, nullptr);
    FlushFileBuffers(g_trace);
}

void TraceFormat(const char* format, ...) {
    char buffer[1024] = {};
    va_list args;
    va_start(args, format);
    std::vsnprintf(buffer, sizeof(buffer), format, args);
    va_end(args);
    Trace(buffer);
}

std::wstring SelfDirectory(HMODULE module) {
    wchar_t path[32768] = {};
    const DWORD len = GetModuleFileNameW(module, path, static_cast<DWORD>(std::size(path)));
    if (!len) return {};
    std::wstring text(path, len);
    const size_t slash = text.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring() : text.substr(0, slash);
}

// The loader drops a config file here before injecting. Reading the intended
// output directory instead of guessing from the module path removes one whole
// class of silent failure.
std::wstring ReadWorkDirectory() {
    wchar_t temp[32768] = {};
    if (!GetTempPathW(static_cast<DWORD>(std::size(temp)), temp)) return {};
    const std::wstring cfg = std::wstring(temp) + L"aura-inject\\auradump.cfg";
    const HANDLE file = CreateFileW(cfg.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                    nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return {};
    char raw[1024] = {};
    DWORD read = 0;
    const bool ok = ReadFile(file, raw, sizeof(raw) - 1, &read, nullptr) != FALSE;
    CloseHandle(file);
    if (!ok || !read) return {};
    const int needed = MultiByteToWideChar(CP_UTF8, 0, raw, static_cast<int>(read), nullptr, 0);
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, raw, static_cast<int>(read), out.data(), needed);
    while (!out.empty() && (out.back() == L'\n' || out.back() == L'\r' || out.back() == L' ')) {
        out.pop_back();
    }
    return out;
}

std::string Narrow(const std::wstring& text) {
    if (text.empty()) return {};
    const int needed = WideCharToMultiByte(CP_UTF8, 0, text.c_str(), static_cast<int>(text.size()),
                                           nullptr, 0, nullptr, nullptr);
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.c_str(), static_cast<int>(text.size()), out.data(), needed,
                        nullptr, nullptr);
    return out;
}

std::string JsonEscape(const std::string& text) {
    std::string out;
    out.reserve(text.size() + 8);
    for (char c : text) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (static_cast<unsigned char>(c) < 0x20) {
                    char buf[8] = {};
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned char>(c));
                    out += buf;
                } else {
                    out += c;
                }
        }
    }
    return out;
}

std::string Hex(const uint8_t* data, size_t size) {
    static const char digits[] = "0123456789abcdef";
    std::string out;
    out.resize(size * 2);
    for (size_t i = 0; i < size; ++i) {
        out[i * 2] = digits[data[i] >> 4];
        out[i * 2 + 1] = digits[data[i] & 0x0F];
    }
    return out;
}

struct WindowRecord {
    HWND hwnd = nullptr;
    std::wstring class_name;
    uint64_t wndproc = 0;
    std::string wndproc_bytes;
};

BOOL CALLBACK CollectWindow(HWND hwnd, LPARAM param) {
    auto* records = reinterpret_cast<std::vector<WindowRecord>*>(param);
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid != GetCurrentProcessId()) return TRUE;
    wchar_t cls[256] = {};
    GetClassNameW(hwnd, cls, static_cast<int>(std::size(cls)));
    if (wcscmp(cls, L"UnrealWindow") != 0) return TRUE;
    WindowRecord record;
    record.hwnd = hwnd;
    record.class_name = cls;
    const LONG_PTR proc = GetWindowLongPtrW(hwnd, GWLP_WNDPROC);
    record.wndproc = static_cast<uint64_t>(proc);
    if (proc) {
        uint8_t bytes[kWindowProcBytes] = {};
        SIZE_T read = 0;
        if (ReadProcessMemory(GetCurrentProcess(), reinterpret_cast<const void*>(proc), bytes,
                              sizeof(bytes), &read) && read) {
            record.wndproc_bytes = Hex(bytes, read);
        }
    }
    records->push_back(std::move(record));
    return TRUE;
}

struct ModuleRecord {
    std::wstring name;
    uint64_t base = 0;
    uint32_t size = 0;
};

std::vector<ModuleRecord> LoadedModules() {
    std::vector<ModuleRecord> out;
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32,
                                                     GetCurrentProcessId());
    if (snapshot == INVALID_HANDLE_VALUE) return out;
    MODULEENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (Module32FirstW(snapshot, &entry)) {
        do {
            out.push_back({entry.szModule, reinterpret_cast<uint64_t>(entry.modBaseAddr),
                           entry.modBaseSize});
        } while (Module32NextW(snapshot, &entry));
    }
    CloseHandle(snapshot);
    return out;
}

bool WriteAll(HANDLE file, const void* data, DWORD size) {
    const auto* p = static_cast<const uint8_t*>(data);
    DWORD remaining = size;
    while (remaining) {
        DWORD written = 0;
        if (!WriteFile(file, p, remaining, &written, nullptr) || written == 0) return false;
        p += written;
        remaining -= written;
    }
    return true;
}

bool DumpImage(HMODULE module, const std::wstring& out_path, std::string* error) {
    const auto* base = reinterpret_cast<const uint8_t*>(module);
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        *error = "not a PE image";
        return false;
    }
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) {
        *error = "missing NT signature";
        return false;
    }
    const DWORD image_size = nt->OptionalHeader.SizeOfImage;
    const DWORD header_size = nt->OptionalHeader.SizeOfHeaders;
    TraceFormat("image base=%p size=%u headers=%u entry=%x sections=%u", base, image_size,
                header_size, nt->OptionalHeader.AddressOfEntryPoint,
                nt->FileHeader.NumberOfSections);
    if (!image_size || image_size > kMaxImage || header_size > image_size) {
        *error = "implausible image geometry";
        return false;
    }
    const HANDLE file = CreateFileW(out_path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        *error = "CreateFile failed (" + std::to_string(GetLastError()) + ")";
        return false;
    }
    bool ok = false;
    do {
        if (!WriteAll(file, base, header_size)) {
            *error = "header write failed";
            break;
        }
        LARGE_INTEGER end{};
        end.QuadPart = static_cast<LONGLONG>(image_size);
        if (SetFilePointerEx(file, end, nullptr, FILE_BEGIN) == FALSE) {
            *error = "seek failed";
            break;
        }
        if (!SetEndOfFile(file)) {
            *error = "SetEndOfFile failed";
            break;
        }
        const auto* section = IMAGE_FIRST_SECTION(nt);
        for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i) {
            const auto& s = section[i];
            const DWORD span = s.Misc.VirtualSize ? s.Misc.VirtualSize : s.SizeOfRawData;
            if (!span || s.VirtualAddress + span > image_size) {
                TraceFormat("section %u skipped va=%x span=%x", i, s.VirtualAddress, span);
                continue;
            }
            LARGE_INTEGER pos{};
            pos.QuadPart = s.VirtualAddress;
            if (SetFilePointerEx(file, pos, nullptr, FILE_BEGIN) == FALSE) continue;
            if (!WriteAll(file, base + s.VirtualAddress, span)) {
                *error = "section write failed";
                break;
            }
            TraceFormat("section %u written va=%x span=%x", i, s.VirtualAddress, span);
        }
        ok = true;
    } while (false);
    CloseHandle(file);
    return ok;
}

bool WriteRecord(const std::wstring& path, const std::string& body) {
    const HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    const bool ok = WriteAll(file, body.data(), static_cast<DWORD>(body.size()));
    CloseHandle(file);
    return ok;
}

void WorkerBody(HMODULE module) {
    Trace("worker start");
    std::wstring dir = ReadWorkDirectory();
    TraceFormat("config dir: %s", Narrow(dir).c_str());
    if (dir.empty()) {
        dir = SelfDirectory(module);
        TraceFormat("fallback dir: %s", Narrow(dir).c_str());
    }
    if (dir.empty()) {
        Trace("no output directory, abort");
        return;
    }
    const HMODULE host = GetModuleHandleW(nullptr);
    TraceFormat("host module: %p", host);
    if (!host) return;
    std::wstring host_path;
    {
        wchar_t path[32768] = {};
        const DWORD len = GetModuleFileNameW(host, path, static_cast<DWORD>(std::size(path)));
        if (len) host_path.assign(path, len);
    }
    TraceFormat("host path: %s", Narrow(host_path).c_str());

    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(host);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        Trace("host does not start with MZ");
        return;
    }
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(
        reinterpret_cast<const uint8_t*>(host) + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) {
        Trace("host has no NT signature");
        return;
    }

    std::string section_json;
    const auto* section = IMAGE_FIRST_SECTION(nt);
    for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i) {
        const auto& s = section[i];
        char raw_name[9] = {};
        for (int c = 0; c < 8 && s.Name[c]; ++c) raw_name[c] = static_cast<char>(s.Name[c]);
        char buf[512] = {};
        std::snprintf(buf, sizeof(buf),
                      "%s{\"index\":%u,\"name\":\"%s\",\"va\":\"0x%llx\",\"vsize\":%u,"
                      "\"raw\":%u,\"rawsize\":%u,\"flags\":\"0x%x\"}",
                      i ? "," : "", static_cast<unsigned>(i), JsonEscape(raw_name).c_str(),
                      static_cast<unsigned long long>(reinterpret_cast<uint64_t>(host) +
                                                      s.VirtualAddress),
                      s.Misc.VirtualSize, s.PointerToRawData, s.SizeOfRawData, s.Characteristics);
        section_json += buf;
    }

    std::vector<WindowRecord> windows;
    EnumWindows(&CollectWindow, reinterpret_cast<LPARAM>(&windows));
    TraceFormat("windows matching UnrealWindow: %zu", windows.size());
    std::string window_json;
    for (size_t i = 0; i < windows.size(); ++i) {
        char buf[256] = {};
        std::snprintf(buf, sizeof(buf),
                      "%s{\"hwnd\":%llu,\"class\":\"%s\",\"wndproc\":\"0x%llx\"",
                      i ? "," : "",
                      static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(windows[i].hwnd)),
                      JsonEscape(Narrow(windows[i].class_name)).c_str(),
                      static_cast<unsigned long long>(windows[i].wndproc));
        window_json += buf;
        if (!windows[i].wndproc_bytes.empty()) {
            window_json += ",\"wndproc_bytes\":\"" + windows[i].wndproc_bytes + "\"";
        }
        window_json += "}";
    }

    const auto modules = LoadedModules();
    std::string module_json;
    for (size_t i = 0; i < modules.size(); ++i) {
        char buf[512] = {};
        std::snprintf(buf, sizeof(buf), "%s{\"name\":\"%s\",\"base\":\"0x%llx\",\"size\":%u}",
                      i ? "," : "", JsonEscape(Narrow(modules[i].name)).c_str(),
                      static_cast<unsigned long long>(modules[i].base), modules[i].size);
        module_json += buf;
    }
    TraceFormat("loaded modules: %zu", modules.size());

    const DWORD pid = GetCurrentProcessId();
    const std::wstring image_path = dir + L"\\dump_" + std::to_wstring(pid) + L".bin";
    std::string error;
    const bool image_ok = DumpImage(host, image_path, &error);
    TraceFormat("image dump %s: %s", image_ok ? "ok" : "failed", error.c_str());

    char head[4096] = {};
    std::snprintf(head, sizeof(head),
                  "{\"schema\":\"aura.dump/1\",\"pid\":%lu,\"tool\":\"auradump\","
                  "\"module_base\":\"0x%llx\",\"size_of_image\":%u,\"size_of_headers\":%u,"
                  "\"entry\":\"0x%llx\",\"timestamp\":%u,\"checksum\":%u,"
                  "\"image\":\"%.300s\",\"image_written\":%s,\"image_error\":\"%s\","
                  "\"trace\":\"auradump_%lu.trace\",\"elevated\":%s,",
                  pid, static_cast<unsigned long long>(reinterpret_cast<uint64_t>(host)),
                  nt->OptionalHeader.SizeOfImage, nt->OptionalHeader.SizeOfHeaders,
                  static_cast<unsigned long long>(reinterpret_cast<uint64_t>(host)) +
                      nt->OptionalHeader.AddressOfEntryPoint,
                  nt->FileHeader.TimeDateStamp, nt->OptionalHeader.CheckSum,
                  JsonEscape(Narrow(host_path)).c_str(), image_ok ? "true" : "false",
                  JsonEscape(error).c_str(), pid,
                  [] {
                      HANDLE token = nullptr;
                      if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return "false";
                      TOKEN_ELEVATION e{};
                      DWORD n = sizeof(e);
                      const bool ok =
                          GetTokenInformation(token, TokenElevation, &e, n, &n) != 0;
                      CloseHandle(token);
                      return ok && e.TokenIsElevated ? "true" : "false";
                  }());
    std::string body = head;
    body += "\"sections\":[" + section_json + "],";
    body += "\"windows\":[" + window_json + "],";
    body += "\"modules\":[" + module_json + "]}";

    const std::wstring json_path = dir + L"\\dump_" + std::to_wstring(pid) + L".json";
    const bool json_ok = WriteRecord(json_path, body);
    TraceFormat("metadata %s: %s", json_ok ? "ok" : "failed", Narrow(json_path).c_str());
    return;
}

DWORD WINAPI Worker(void* param) {
    const auto module = static_cast<HMODULE>(param);
    Trace("thread alive");
    __try {
        WorkerBody(module);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        TraceFormat("structured exception 0x%08lx inside worker",
                    static_cast<unsigned long>(GetExceptionCode()));
    }
    Trace("worker exit");
    if (g_trace != INVALID_HANDLE_VALUE) CloseHandle(g_trace);
    FreeLibraryAndExitThread(module, 0);
    return 0;
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(module);
        // Work never runs inside the loader lock. The trace opens before the
        // thread so even a failed CreateThread leaves evidence.
        wchar_t temp[32768] = {};
        std::wstring trace_path = L"auradump-dlmain.trace";
        if (GetTempPathW(static_cast<DWORD>(std::size(temp)), temp)) {
            CreateDirectoryW((std::wstring(temp) + L"aura-inject").c_str(), nullptr);
            trace_path = std::wstring(temp) + L"aura-inject\\dllmain_" +
                         std::to_wstring(GetCurrentProcessId()) + L".trace";
        }
        TraceOpen(trace_path);
        Trace("DllMain attach");
        const HANDLE thread = CreateThread(nullptr, 0, &Worker, module, 0, nullptr);
        if (thread) {
            CloseHandle(thread);
        } else {
            TraceFormat("CreateThread failed: %lu", GetLastError());
            return FALSE;
        }
    }
    return TRUE;
}
