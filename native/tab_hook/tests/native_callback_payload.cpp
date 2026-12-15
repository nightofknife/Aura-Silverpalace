// Test payload for AuraHostApiV2::run_on_game_thread.
#include "payload_api.h"

#include <cstdlib>
#include <cstring>
#include <string>

namespace {
const AuraHostApiV2* g_host = nullptr;
int32_t g_callback_value = 0;
int32_t g_callback_code = 0;

int32_t __cdecl ProbeCallback(void* user) {
  auto* value = static_cast<int32_t*>(user);
  g_callback_value = *value;
  ++(*value);
  g_callback_code = 7;
  return 11;
}

std::string Handle(const std::string& line) {
  if (line == "CALL") {
    int32_t input = 40;
    int32_t result = 0;
    const int status = g_host->run_on_game_thread(g_host->context, &ProbeCallback, &input,
                                                 1500, &result);
    return "{\"ok\":true,\"status\":" + std::to_string(status) +
           ",\"result\":" + std::to_string(result) +
           ",\"input_after\":" + std::to_string(input) +
           ",\"callback_value\":" + std::to_string(g_callback_value) +
           ",\"callback_code\":" + std::to_string(g_callback_code) + "}";
  }
  return "{\"ok\":false,\"reason\":\"unknown_command\"}";
}
}  // namespace

extern "C" __declspec(dllexport) uint32_t __cdecl aura_payload_abi_version(void) {
  return AURA_PAYLOAD_ABI_VERSION;
}

extern "C" __declspec(dllexport) int __cdecl aura_payload_init(
    const AuraHostApiV2* host, AuraPayloadInfoV1* info) {
  if (!host || !info || info->size != sizeof(AuraPayloadInfoV1) ||
      host->size < sizeof(AuraHostApiV2) || host->version != AURA_HOST_ABI_VERSION ||
      !host->run_lua || !host->free_result || !host->run_on_game_thread) {
    return 1;
  }
  g_host = host;
  info->id = "abi2_probe";
  info->version = "1";
  info->build = "test";
  info->capabilities = 0;
  return 0;
}

extern "C" __declspec(dllexport) int __cdecl aura_payload_handle(
    const char* request, uint32_t request_len, char** response, uint32_t* response_len) {
  if (!request || !response || !response_len) return 0;
  *response = nullptr;
  *response_len = 0;
  const std::string line(request, request_len);
  const std::string text = Handle(line);
  char* buffer = static_cast<char*>(std::malloc(text.size() + 1));
  if (!buffer) return 0;
  std::memcpy(buffer, text.data(), text.size());
  buffer[text.size()] = '\0';
  *response = buffer;
  *response_len = static_cast<uint32_t>(text.size());
  return 1;
}

extern "C" __declspec(dllexport) void __cdecl aura_payload_free_response(char* response) {
  std::free(response);
}
