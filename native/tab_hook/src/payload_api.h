#pragma once

// Stable C ABI shared by the resident host (auratab.dll) and dev payloads.
// A payload must not install hooks or spawn permanent threads in this version.
// The host owns the Lua hook, named pipe, game-thread queue and payload life.
// init/handle/free are invoked on the single bridge thread; the manual loader
// initializes static TLS for that thread. Game-thread work goes through
// AuraHostApiV1::run_lua.

#include <stdint.h>

#define AURA_HOST_ABI_VERSION 1u
#define AURA_PAYLOAD_ABI_VERSION 1u
#define AURA_PAYLOAD_CAP_EVAL (1u << 0)
#define AURA_PAYLOAD_CAP_INPUT (1u << 1)

#define AURA_HOST_RESULT_PROCESSED (1u << 0)
#define AURA_HOST_RESULT_TAKEN (1u << 1)

// Values for AuraHostResultV1::status.
enum AuraLuaStatus {
  AURA_LUA_OK = 0,
  AURA_LUA_ERROR = 1,             // text contains the Lua load/call error
  AURA_LUA_UNAVAILABLE = 2,       // code/detail describe why the hook is unavailable
  AURA_LUA_TIMEOUT_NOT_STARTED = 3,
  AURA_LUA_TIMEOUT_RUNNING = 4,   // the game thread claimed the request
  AURA_LUA_BUSY = 5,
  AURA_LUA_NOT_READY = 6,
  AURA_LUA_INTERNAL = 7,
};

#ifdef __cplusplus
extern "C" {
#endif

// Host-owned result. Call free_result(host, &result) once pointers are copied.
typedef struct AuraHostResultV1 {
  int32_t status;
  uint32_t flags;
  const char* text;
  uint32_t text_len;
  const char* code;
  uint32_t code_len;
  const char* detail;
  uint32_t detail_len;
  void* owner;
} AuraHostResultV1;

// Services offered to the active payload. size/version are initialized by the
// host. Pointers stay valid for the lifetime of the process.
typedef struct AuraHostApiV1 {
  uint32_t size;
  uint32_t version;
  void* context;
  int (__cdecl* run_lua)(void* context, const char* source, uint32_t source_len,
                         uint32_t timeout_ms, AuraHostResultV1* out);
  void (__cdecl* free_result)(void* context, AuraHostResultV1* result);
  void (__cdecl* log)(void* context, int level, const char* message);
} AuraHostApiV1;

typedef struct AuraPayloadInfoV1 {
  uint32_t size;
  const char* id;
  const char* version;
  const char* build;
  uint32_t capabilities;
} AuraPayloadInfoV1;

typedef uint32_t (__cdecl* AuraPayloadAbiVersionFn)(void);
typedef int (__cdecl* AuraPayloadInitFn)(const AuraHostApiV1* host, AuraPayloadInfoV1* info);
typedef int (__cdecl* AuraPayloadHandleFn)(const char* request, uint32_t request_len,
                                            char** response, uint32_t* response_len);
typedef void (__cdecl* AuraPayloadFreeResponseFn)(char* response);

#define AURA_PAYLOAD_EXPORT_ABI "aura_payload_abi_version"
#define AURA_PAYLOAD_EXPORT_INIT "aura_payload_init"
#define AURA_PAYLOAD_EXPORT_HANDLE "aura_payload_handle"
#define AURA_PAYLOAD_EXPORT_FREE "aura_payload_free_response"

#ifdef __cplusplus
}
#endif
