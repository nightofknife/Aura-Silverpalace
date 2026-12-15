#pragma once

#include <windows.h>

#include <cstdint>
#include <string>

#include "payload_api.h"

struct LuaBridgeExecution {
  int status = AURA_LUA_NOT_READY;
  uint32_t flags = 0;
  std::string text;
  std::string code;
  std::string detail;
  int32_t callback_result = 0;
};

// Owns the one lua_pcallk trampoline and the game-thread execution queue.
bool LuaBridgeInitialize(HMODULE self_module);
bool LuaBridgeEnsureHook(std::string* code, std::string* detail);
bool LuaBridgeIsReady();
LuaBridgeExecution LuaBridgeRun(const std::string& source, uint32_t timeout_ms);
LuaBridgeExecution LuaBridgeRunNative(AuraHostGameThreadCallback callback, void* user,
                                      uint32_t timeout_ms);
