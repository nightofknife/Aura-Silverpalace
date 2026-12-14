// Minimal ACE-Base64.dll replacement used only for local testing.
// The module exports the same seven names as the game's ACE user-mode client,
// but all anti-cheat client entry points are inert and return success.

#include <windows.h>

#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace {

void Logf(const char* fmt, ...) {
    char path[MAX_PATH] = {};
    DWORD path_len = GetEnvironmentVariableA("AURA_ACE_STUB_LOG", path, MAX_PATH);
    if (path_len == 0 || path_len >= MAX_PATH) {
        char public_dir[MAX_PATH] = {};
        DWORD public_len = GetEnvironmentVariableA("PUBLIC", public_dir, MAX_PATH);
        if (public_len > 0 && public_len < MAX_PATH) {
            _snprintf_s(path, MAX_PATH, _TRUNCATE, "%s\\aura_ace_stub.log", public_dir);
        } else {
            strcpy_s(path, MAX_PATH, "C:\\Users\\Public\\aura_ace_stub.log");
        }
    }

    HANDLE file = CreateFileA(
        path,
        FILE_APPEND_DATA,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        nullptr);
    if (file == INVALID_HANDLE_VALUE) return;

    char message[1024] = {};
    va_list args;
    va_start(args, fmt);
    _vsnprintf_s(message, sizeof(message), _TRUNCATE, fmt, args);
    va_end(args);

    SYSTEMTIME now;
    GetLocalTime(&now);
    char line[1400] = {};
    _snprintf_s(
        line,
        sizeof(line),
        _TRUNCATE,
        "[%04u-%02u-%02u %02u:%02u:%02u.%03u pid=%lu tid=%lu] %s\r\n",
        now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute, now.wSecond,
        now.wMilliseconds, GetCurrentProcessId(), GetCurrentThreadId(), message);

    DWORD written = 0;
    WriteFile(file, line, static_cast<DWORD>(strlen(line)), &written, nullptr);
    CloseHandle(file);
}

bool ShouldLog(LONG* counter, LONG limit) {
    return InterlockedIncrement(counter) <= limit;
}

// Generic x64 stub. The Windows x64 ABI passes arguments in registers and the
// caller cleans the stack, so ignoring all arguments is safe for the optional
// interface methods whose exact signatures are not needed here.
std::uintptr_t StubZero(void*, void*, void*, void*) {
    return 0;
}

struct AceClient4;
struct AceClient5;

struct AceOptional {
    std::uintptr_t opaque;
    void* (*get_tss_antibot)(void*);
    void (*set_exiting_callback)(void*, void*, void*);
    void* (*get_custom_interface)(void*, int);
    std::uintptr_t extra[8];
};

struct AceAntibot {
    std::uintptr_t opaque;
    std::uintptr_t extra[16];
};

struct AceClient4 {
    AceClient4* self;
    int (*login)(AceClient4*, void*);
    int (*tick)(AceClient4*);
    int (*logoff)(AceClient4*);
    int (*exit_fn)(AceClient4*);
    void* (*get_optional_interface)(AceClient4*);
    std::uintptr_t extra[64];
};

struct AceClient5 {
    AceClient5* self;
    std::uintptr_t unused;
    int (*logout)(AceClient5*);
    int (*cleanup)(AceClient5*);
    int (*get_packet)(AceClient5*, void*);
    int (*on_packet_rx)(AceClient5*, void*, int);
    int (*login)(AceClient5*, const char*, int, unsigned int, const char*);
    int (*get_light_packet)(AceClient5*, void*);
    int (*on_light_packet_rx)(AceClient5*, void*);
    std::uintptr_t extra[64];
};

AceAntibot g_antibot = {};
AceOptional g_optional = {};
AceClient4 g_client4 = {};
AceClient5 g_client5 = {};
bool g_initialized = false;

template <std::size_t N>
void FillExtra(std::uintptr_t (&slots)[N]) {
    for (std::size_t i = 0; i < N; ++i) {
        slots[i] = reinterpret_cast<std::uintptr_t>(&StubZero);
    }
}

int Ace4Login(AceClient4*, void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client4.login");
    return 0;
}

int Ace4Tick(AceClient4*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client4.tick");
    return 0;
}

int Ace4Logoff(AceClient4*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client4.logoff");
    return 0;
}

int Ace4Exit(AceClient4*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client4.exit");
    return 0;
}

void* Ace4GetOptional(AceClient4*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client4.get_optional_interface");
    return &g_optional;
}

void* Ace4GetTssAntibot(void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Optional.get_tss_antibot");
    return &g_antibot;
}

void Ace4SetExitingCallback(void*, void*, void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Optional.set_exiting_callback");
}

void* Ace4GetCustomInterface(void*, int type) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Optional.get_custom_interface(type=%d)", type);
    return nullptr;
}

int Ace5Logout(AceClient5*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client5.logout");
    return 0;
}

int Ace5Cleanup(AceClient5*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client5.cleanup");
    return 0;
}

int Ace5GetPacket(AceClient5*, void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client5.get_packet");
    return 0;
}

int Ace5OnPacketRx(AceClient5*, void*, int length) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client5.on_packet_rx(len=%d)", length);
    return 0;
}

int Ace5Login(AceClient5*, const char*, int type, unsigned int world_id, const char*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("Client5.login(type=%d world=%u)", type, world_id);
    return 0;
}

int Ace5GetLightPacket(AceClient5*, void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client5.get_light_packet");
    return 0;
}

int Ace5OnLightPacketRx(AceClient5*, void*) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 16)) Logf("Client5.on_light_packet_rx");
    return 0;
}

void InitializeObjects() {
    if (g_initialized) return;

    g_antibot.opaque = 0;
    FillExtra(g_antibot.extra);

    g_optional.opaque = 0;
    g_optional.get_tss_antibot = Ace4GetTssAntibot;
    g_optional.set_exiting_callback = Ace4SetExitingCallback;
    g_optional.get_custom_interface = Ace4GetCustomInterface;
    FillExtra(g_optional.extra);

    g_client4.self = &g_client4;
    g_client4.login = Ace4Login;
    g_client4.tick = Ace4Tick;
    g_client4.logoff = Ace4Logoff;
    g_client4.exit_fn = Ace4Exit;
    g_client4.get_optional_interface = Ace4GetOptional;
    FillExtra(g_client4.extra);

    g_client5.self = &g_client5;
    g_client5.unused = 0;
    g_client5.logout = Ace5Logout;
    g_client5.cleanup = Ace5Cleanup;
    g_client5.get_packet = Ace5GetPacket;
    g_client5.on_packet_rx = Ace5OnPacketRx;
    g_client5.login = Ace5Login;
    g_client5.get_light_packet = Ace5GetLightPacket;
    g_client5.on_light_packet_rx = Ace5OnLightPacketRx;
    FillExtra(g_client5.extra);

    g_initialized = true;
}

}  // namespace

extern "C" {

void* InitAceClient(void) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("InitAceClient -> %p", static_cast<void*>(&g_client4));
    return &g_client4;
}

void* InitAceClient0(void) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("InitAceClient0 -> %p", static_cast<void*>(&g_client4));
    return &g_client4;
}

std::uintptr_t InitAceClient2(void*, std::uintptr_t) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) Logf("InitAceClient2 -> 0");
    return 0;
}

int InitAceClient3(void* info, unsigned int flags, void** client) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) {
        Logf("InitAceClient3(info=%p flags=%u out=%p)", info, flags, static_cast<void*>(client));
    }
    if (client != nullptr) *client = &g_client4;
    return 0;
}

int InitAceClient4(void* info, unsigned int flags, void** client) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) {
        Logf("InitAceClient4(info=%p flags=%u out=%p)", info, flags, static_cast<void*>(client));
    }
    if (client != nullptr) *client = &g_client4;
    return 0;
}

int InitAceClient5(int version, void* optional, void** client) {
    InitializeObjects();
    static LONG calls = 0;
    if (ShouldLog(&calls, 64)) {
        Logf("InitAceClient5(version=%d optional=%p out=%p)", version, optional, static_cast<void*>(client));
    }
    if (client != nullptr) *client = &g_client5;
    return 0;
}

void NullExportFunction(void) {
    static LONG calls = 0;
    if (ShouldLog(&calls, 8)) Logf("NullExportFunction");
}

}  // extern "C"

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(module);
    }
    return TRUE;
}
