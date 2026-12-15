// Resident auratab host: owns the named pipe, the single Lua hook, the
// game-thread execution queue and replaceable dev payloads. Business commands
// are forwarded to the active payload; only PING/STATUS/RELOAD are host-owned.
#include <windows.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <new>
#include <string>
#include <vector>

#include "lua_bridge_core.hpp"
#include "payload_api.h"
#include "payload_loader.hpp"

namespace {

constexpr const char* kHostVersion = "1.0.0";

struct PayloadSnapshot {
  bool loaded = false;
  std::string id;
  std::string version;
  std::string build;
  uint32_t capabilities = 0;
  std::string loader;
};

struct HostResultOwner {
  std::string text;
  std::string code;
  std::string detail;
};

PayloadSnapshot g_active_info;
LoadedPayloadModule g_active_module;
AuraPayloadHandleFn g_active_handle = nullptr;
AuraPayloadFreeResponseFn g_active_free_response = nullptr;
uint32_t g_generation = 0;
uint32_t g_loaded_payload_count = 0;
std::vector<uintptr_t> g_loaded_payload_bases;
std::wstring g_default_payload_path;
std::string g_loader_mode = "auto";
std::string g_last_payload_error_code;
std::string g_last_payload_error_detail;
HMODULE g_host_module = nullptr;
AuraHostApiV2 g_host_api{};

std::string JsonEscape(const std::string& input) {
  std::string out;
  out.reserve(input.size() + 8);
  for (unsigned char c : input) {
    switch (c) {
      case '\\': out += "\\\\"; break;
      case '"': out += "\\\""; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (c < 0x20) {
          char buffer[8] = {};
          std::snprintf(buffer, sizeof(buffer), "\\u%04x", c);
          out += buffer;
        } else {
          out.push_back(static_cast<char>(c));
        }
    }
  }
  return out;
}

std::string JsonString(const std::string& value) {
  return "\"" + JsonEscape(value) + "\"";
}

std::string TrimCopy(const std::string& text) {
  size_t first = 0;
  size_t last = text.size();
  while (first < last && (text[first] == ' ' || text[first] == '\t' ||
                          text[first] == '\r' || text[first] == '\n')) {
    ++first;
  }
  while (last > first && (text[last - 1] == ' ' || text[last - 1] == '\t' ||
                          text[last - 1] == '\r' || text[last - 1] == '\n')) {
    --last;
  }
  return text.substr(first, last - first);
}

bool StartsWithAsciiCI(const std::string& text, const std::string& prefix) {
  if (text.size() < prefix.size()) return false;
  for (size_t i = 0; i < prefix.size(); ++i) {
    char a = text[i];
    char b = prefix[i];
    if (a >= 'A' && a <= 'Z') a = static_cast<char>(a - 'A' + 'a');
    if (b >= 'A' && b <= 'Z') b = static_cast<char>(b - 'A' + 'a');
    if (a != b) return false;
  }
  return true;
}

bool IsAbsolutePath(const std::wstring& path) {
  if (path.size() >= 3 && path[1] == L':' &&
      (path[2] == L'\\' || path[2] == L'/')) {
    return true;
  }
  return path.size() >= 2 && path[0] == L'\\' && path[1] == L'\\';
}

std::wstring HostModulePath(HMODULE module) {
  std::vector<wchar_t> buffer(32768);
  const DWORD length = GetModuleFileNameW(module, buffer.data(),
                                          static_cast<DWORD>(buffer.size()));
  if (length == 0 || length >= buffer.size()) return {};
  return std::wstring(buffer.data(), length);
}

std::wstring HostDirectory() {
  const std::wstring path = HostModulePath(g_host_module);
  const size_t slash = path.find_last_of(L"\\/");
  return slash == std::wstring::npos ? std::wstring() : path.substr(0, slash);
}

std::wstring ResolvePayloadPath(const std::wstring& input) {
  std::wstring path = input;
  if (!IsAbsolutePath(path)) {
    const std::wstring directory = HostDirectory();
    if (!directory.empty()) path = directory + L"\\" + path;
  }
  std::vector<wchar_t> full(32768);
  const DWORD length = GetFullPathNameW(path.c_str(), static_cast<DWORD>(full.size()),
                                        full.data(), nullptr);
  if (length > 0 && length < full.size()) return std::wstring(full.data(), length);
  return path;
}

std::string LoaderModeFromEnvironment() {
  char value[32] = {};
  const DWORD length = GetEnvironmentVariableA("AURA_TAB_LOADER", value,
                                               static_cast<DWORD>(sizeof(value)));
  if (length == 0 || length >= sizeof(value)) return "auto";
  std::string mode = TrimCopy(value);
  if (StartsWithAsciiCI(mode, "manual") && mode.size() == 6) return "manual";
  if (StartsWithAsciiCI(mode, "loadlibrary") && mode.size() == 11) return "loadlibrary";
  if (StartsWithAsciiCI(mode, "auto") && mode.size() == 4) return "auto";
  return "auto";
}

std::wstring DefaultPayloadPath() {
  std::vector<wchar_t> env(32768);
  const DWORD length = GetEnvironmentVariableW(L"AURA_TAB_PAYLOAD", env.data(),
                                               static_cast<DWORD>(env.size()));
  if (length > 0 && length < env.size()) {
    return ResolvePayloadPath(std::wstring(env.data(), length));
  }
  const std::wstring directory = HostDirectory();
  return directory.empty() ? std::wstring(L"auratab_payload.dll")
                           : directory + L"\\auratab_payload.dll";
}

std::string PayloadInfoJson(const PayloadSnapshot& snapshot) {
  if (!snapshot.loaded) return "null";
  return "{\"id\":" + JsonString(snapshot.id) +
         ",\"version\":" + JsonString(snapshot.version) +
         ",\"build\":" + JsonString(snapshot.build) +
         ",\"capabilities\":" + std::to_string(snapshot.capabilities) +
         ",\"loader\":" + JsonString(snapshot.loader) + "}";
}

bool PayloadHasCapability(const PayloadSnapshot& snapshot, uint32_t bit) {
  return snapshot.loaded && (snapshot.capabilities & bit) != 0;
}

std::string PingResponse() {
  std::string out = "{\"bridge\":true,\"pid\":" + std::to_string(GetCurrentProcessId());
  out += ",\"protocol\":3,\"eval\":";
  out += PayloadHasCapability(g_active_info, AURA_PAYLOAD_CAP_EVAL) ? "true" : "false";
  out += ",\"input\":";
  out += PayloadHasCapability(g_active_info, AURA_PAYLOAD_CAP_INPUT) ? "true" : "false";
  out += ",\"lua_ready\":";
  out += LuaBridgeIsReady() ? "true" : "false";
  out += ",\"host_abi\":" + std::to_string(AURA_HOST_ABI_VERSION);
  out += ",\"host_version\":" + JsonString(kHostVersion);
  out += ",\"payload\":" + PayloadInfoJson(g_active_info);
  out += ",\"generation\":" + std::to_string(g_generation) + "}";
  return out;
}

std::string StatusResponse() {
  std::string out = "{\"ok\":true,\"kind\":\"status\",\"bridge\":true,\"pid\":" +
                    std::to_string(GetCurrentProcessId());
  out += ",\"protocol\":3";
  out += ",\"host_abi\":" + std::to_string(AURA_HOST_ABI_VERSION);
  out += ",\"host_version\":" + JsonString(kHostVersion);
  out += ",\"host_loader_mode\":" + JsonString(g_loader_mode);
  out += ",\"lua_ready\":";
  out += LuaBridgeIsReady() ? "true" : "false";
  out += ",\"payload\":" + PayloadInfoJson(g_active_info);
  out += ",\"generation\":" + std::to_string(g_generation);
  out += ",\"loaded_payloads\":" + std::to_string(g_loaded_payload_count);
  out += ",\"last_payload_error\":";
  if (g_last_payload_error_code.empty()) {
    out += "null";
  } else {
    out += "{\"code\":" + JsonString(g_last_payload_error_code) +
           ",\"detail\":" + JsonString(g_last_payload_error_detail) + "}";
  }
  out += "}";
  return out;
}

std::string PayloadUnavailableResponse(const std::string& code, const std::string& detail) {
  return "{\"ok\":false,\"available\":false,\"reason\":" + JsonString(code) +
         ",\"detail\":" + JsonString(detail) + "}";
}

int HostRunLua(void*, const char* source, uint32_t source_len, uint32_t timeout_ms,
               AuraHostResultV1* out) {
  if (!out) return 0;
  *out = AuraHostResultV1{};
  LuaBridgeExecution execution;
  if (!source || source_len == 0) {
    execution.status = AURA_LUA_INTERNAL;
    execution.code = "invalid_source";
    execution.detail = "empty Lua source";
  } else {
    execution = LuaBridgeRun(std::string(source, source_len),
                             std::clamp<uint32_t>(timeout_ms, 100, 30000));
  }
  auto* owner = new (std::nothrow) HostResultOwner{
      execution.text, execution.code, execution.detail};
  if (!owner) {
    out->status = AURA_LUA_INTERNAL;
    return 0;
  }
  out->status = execution.status;
  out->flags = execution.flags;
  out->text = owner->text.c_str();
  out->text_len = static_cast<uint32_t>(owner->text.size());
  out->code = owner->code.c_str();
  out->code_len = static_cast<uint32_t>(owner->code.size());
  out->detail = owner->detail.c_str();
  out->detail_len = static_cast<uint32_t>(owner->detail.size());
  out->owner = owner;
  return 1;
}

void HostFreeResult(void*, AuraHostResultV1* result) {
  if (!result) return;
  delete static_cast<HostResultOwner*>(result->owner);
  *result = AuraHostResultV1{};
}

int HostRunOnGameThread(void*, AuraHostGameThreadCallback callback, void* user,
                        uint32_t timeout_ms, int32_t* callback_result) {
  if (callback_result) *callback_result = 0;
  if (!callback) return AURA_CALL_INTERNAL;
  const LuaBridgeExecution execution =
      LuaBridgeRunNative(callback, user, std::clamp<uint32_t>(timeout_ms, 100, 30000));
  switch (execution.status) {
    case AURA_LUA_OK:
      if (callback_result) *callback_result = execution.callback_result;
      return AURA_CALL_COMPLETED;
    case AURA_LUA_TIMEOUT_NOT_STARTED:
      return AURA_CALL_TIMEOUT_NOT_STARTED;
    case AURA_LUA_TIMEOUT_RUNNING:
      return AURA_CALL_TIMEOUT_RUNNING;
    case AURA_LUA_BUSY:
      return AURA_CALL_BUSY;
    case AURA_LUA_NOT_READY:
      return AURA_CALL_NOT_READY;
    default:
      return AURA_CALL_INTERNAL;
  }
}

void HostLog(void*, int, const char* message) {
  if (!message) return;
  OutputDebugStringA("[aura_host] ");
  OutputDebugStringA(message);
  OutputDebugStringA("\n");
}

bool LoadPayloadCandidate(const std::wstring& path, const std::string& loader_mode,
                          LoadedPayloadModule* module, PayloadSnapshot* snapshot,
                          std::string* error_code, std::string* error_detail) {
  LoadedPayloadModule candidate;
  if (!LoadPayloadModule(path, loader_mode, &candidate, error_code, error_detail)) {
    return false;
  }
  for (const uintptr_t base : g_loaded_payload_bases) {
    if (base == candidate.base) {
      UnloadFailedPayloadModule(&candidate);
      *error_code = "payload_already_loaded";
      *error_detail = "this payload image is already loaded; build to a new file name";
      return false;
    }
  }
  const uint32_t abi = candidate.abi_version();
  if (abi != AURA_PAYLOAD_ABI_VERSION) {
    UnloadFailedPayloadModule(&candidate);
    *error_code = "payload_abi_mismatch";
    *error_detail = "payload ABI " + std::to_string(abi) + ", host ABI " +
                    std::to_string(AURA_PAYLOAD_ABI_VERSION);
    return false;
  }
  AuraPayloadInfoV1 info{};
  info.size = sizeof(info);
  const int init_result = candidate.init(&g_host_api, &info);
  if (init_result != 0) {
    UnloadFailedPayloadModule(&candidate);
    *error_code = "payload_init_failed";
    *error_detail = "payload init returned " + std::to_string(init_result);
    return false;
  }
  if (!info.id || !info.id[0] || !info.version || !info.version[0]) {
    UnloadFailedPayloadModule(&candidate);
    *error_code = "payload_info_invalid";
    *error_detail = "payload did not report an id and version";
    return false;
  }
  PayloadSnapshot loaded;
  loaded.loaded = true;
  loaded.id = info.id;
  loaded.version = info.version;
  loaded.build = info.build ? info.build : "";
  loaded.capabilities = info.capabilities;
  loaded.loader = candidate.loader;
  *module = candidate;
  *snapshot = loaded;
  return true;
}

void ActivatePayload(const LoadedPayloadModule& module, const PayloadSnapshot& snapshot) {
  g_loaded_payload_bases.push_back(module.base);
  g_active_module = module;
  g_active_handle = module.handle;
  g_active_free_response = module.free_response;
  g_active_info = snapshot;
  ++g_generation;
  ++g_loaded_payload_count;
  g_last_payload_error_code.clear();
  g_last_payload_error_detail.clear();
}

void LoadInitialPayload() {
  LoadedPayloadModule module;
  PayloadSnapshot snapshot;
  std::string code;
  std::string detail;
  if (LoadPayloadCandidate(g_default_payload_path, g_loader_mode, &module, &snapshot,
                           &code, &detail)) {
    ActivatePayload(module, snapshot);
  } else {
    g_last_payload_error_code = code;
    g_last_payload_error_detail = detail;
    OutputDebugStringA(("[aura_host] payload load failed: " + code + ": " + detail + "\n").c_str());
  }
}

bool ParseReloadLine(const std::string& line, std::wstring* path, std::string* loader_mode,
                     std::string* error_code, std::string* error_detail) {
  std::string rest = TrimCopy(line.substr(6));
  std::string mode = g_loader_mode;
  if (rest.empty()) {
    *path = g_default_payload_path;
    *loader_mode = mode;
    return true;
  }
  for (const char* token : {"manual", "loadlibrary", "auto"}) {
    const std::string candidate(token);
    if (rest.size() >= candidate.size() &&
        StartsWithAsciiCI(rest, candidate) &&
        (rest.size() == candidate.size() || rest[candidate.size()] == ' ' ||
         rest[candidate.size()] == '\t')) {
      if (rest.size() == candidate.size()) {
        *error_code = "invalid_args";
        *error_detail = "RELOAD <mode> requires a payload path";
        return false;
      }
      mode = candidate;
      rest = TrimCopy(rest.substr(candidate.size()));
      break;
    }
  }
  if (rest.size() >= 2 && rest.front() == '"' && rest.back() == '"') {
    rest = rest.substr(1, rest.size() - 2);
  }
  if (rest.empty()) {
    *error_code = "invalid_args";
    *error_detail = "RELOAD requires a payload path";
    return false;
  }
  const std::wstring wide = Utf8ToWide(rest);
  if (wide.empty()) {
    *error_code = "invalid_args";
    *error_detail = "payload path is not valid UTF-8";
    return false;
  }
  *path = ResolvePayloadPath(wide);
  *loader_mode = mode;
  return true;
}

std::string ReloadErrorResponse(const std::string& code, const std::string& detail) {
  return "{\"ok\":false,\"kind\":\"reload\",\"reason\":" + JsonString(code) +
         ",\"detail\":" + JsonString(detail) + ",\"payload\":" +
         PayloadInfoJson(g_active_info) + ",\"generation\":" +
         std::to_string(g_generation) + "}";
}

std::string HandleReloadLine(const std::string& line) {
  std::wstring path;
  std::string mode;
  std::string code;
  std::string detail;
  if (!ParseReloadLine(line, &path, &mode, &code, &detail)) {
    return ReloadErrorResponse(code, detail);
  }
  LoadedPayloadModule candidate;
  PayloadSnapshot snapshot;
  if (!LoadPayloadCandidate(path, mode, &candidate, &snapshot, &code, &detail)) {
    return ReloadErrorResponse(code, detail);
  }
  const std::string previous = PayloadInfoJson(g_active_info);
  ActivatePayload(candidate, snapshot);
  std::string out = "{\"ok\":true,\"kind\":\"reload\",\"previous\":";
  out += previous;
  out += ",\"payload\":" + PayloadInfoJson(g_active_info);
  out += ",\"generation\":" + std::to_string(g_generation);
  out += ",\"lua_ready\":";
  out += LuaBridgeIsReady() ? "true" : "false";
  out += "}";
  return out;
}

std::string HandlePayloadLine(const std::string& line) {
  if (!g_active_handle) {
    if (!g_last_payload_error_code.empty()) {
      return PayloadUnavailableResponse(g_last_payload_error_code,
                                        g_last_payload_error_detail);
    }
    return PayloadUnavailableResponse("payload_unavailable",
                                      "host has no active payload");
  }
  char* response = nullptr;
  uint32_t response_len = 0;
  const int handled = g_active_handle(line.data(), static_cast<uint32_t>(line.size()),
                                      &response, &response_len);
  if (!handled || !response) {
    if (response && g_active_free_response) g_active_free_response(response);
    return PayloadUnavailableResponse("payload_error",
                                      "active payload did not produce a response");
  }
  std::string out(response, response_len);
  if (g_active_free_response) g_active_free_response(response);
  return out;
}

bool ReadLine(HANDLE pipe, std::string* line) {
  line->clear();
  char ch = 0;
  for (;;) {
    DWORD read = 0;
    if (!ReadFile(pipe, &ch, 1, &read, nullptr)) return false;
    if (read == 0) return false;
    if (ch == '\n') return true;
    if (ch != '\r') line->push_back(ch);
    if (line->size() > 32768) return false;
  }
}

bool WriteLine(HANDLE pipe, const std::string& line) {
  const std::string payload = line + "\n";
  size_t sent = 0;
  while (sent < payload.size()) {
    DWORD written = 0;
    if (!WriteFile(pipe, payload.data() + sent,
                   static_cast<DWORD>(payload.size() - sent), &written, nullptr) ||
        written == 0) {
      return false;
    }
    sent += written;
  }
  FlushFileBuffers(pipe);
  return true;
}

std::string HandlePipeLine(const std::string& line) {
  if (line == "PING" || line.rfind("PING ", 0) == 0) return PingResponse();
  if (line == "STATUS" || line.rfind("STATUS ", 0) == 0) return StatusResponse();
  if (line == "RELOAD" || line.rfind("RELOAD ", 0) == 0) return HandleReloadLine(line);
  return HandlePayloadLine(line);
}

void ServePipe(HANDLE pipe) {
  for (;;) {
    const BOOL connected = ConnectNamedPipe(pipe, nullptr);
    if (!connected && GetLastError() != ERROR_PIPE_CONNECTED) {
      Sleep(20);
      continue;
    }
    std::string line;
    if (ReadLine(pipe, &line)) {
      const std::string response = HandlePipeLine(line);
      WriteLine(pipe, response);
    }
    DisconnectNamedPipe(pipe);
  }
}

DWORD WINAPI BridgeMain(void*) {
  HMODULE module = nullptr;
  if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                             GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                         reinterpret_cast<LPCWSTR>(&BridgeMain), &module)) {
    g_host_module = module;
  }
  if (!LuaBridgeInitialize(g_host_module)) return 1;
  g_host_api.size = sizeof(AuraHostApiV2);
  g_host_api.version = AURA_HOST_ABI_VERSION;
  g_host_api.context = nullptr;
  g_host_api.run_lua = &HostRunLua;
  g_host_api.free_result = &HostFreeResult;
  g_host_api.log = &HostLog;
  g_host_api.run_on_game_thread = &HostRunOnGameThread;
  g_loader_mode = LoaderModeFromEnvironment();
  g_default_payload_path = DefaultPayloadPath();
  LoadInitialPayload();

  const std::wstring pipe_name =
      L"\\\\.\\pipe\\aura_tab_bridge_" + std::to_wstring(GetCurrentProcessId());
  const HANDLE pipe = CreateNamedPipeW(
      pipe_name.c_str(), PIPE_ACCESS_DUPLEX,
      PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
      PIPE_UNLIMITED_INSTANCES, 4096, 4096, 0, nullptr);
  if (pipe == INVALID_HANDLE_VALUE) return 1;
  ServePipe(pipe);
  return 0;
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID reserved) {
  (void)reserved;
  if (reason == DLL_PROCESS_ATTACH) {
    DisableThreadLibraryCalls(module);
    g_host_module = module;
    const HANDLE thread = CreateThread(nullptr, 0, &BridgeMain, nullptr, 0, nullptr);
    if (thread) CloseHandle(thread);
  }
  return TRUE;
}
