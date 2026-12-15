#pragma once

#include <windows.h>

#include <cstdint>
#include <string>

#include "payload_api.h"

struct LoadedPayloadModule {
  HMODULE module = nullptr;
  uintptr_t base = 0;
  bool manual = false;
  std::string loader;
  std::wstring path;

  AuraPayloadAbiVersionFn abi_version = nullptr;
  AuraPayloadInitFn init = nullptr;
  AuraPayloadHandleFn handle = nullptr;
  AuraPayloadFreeResponseFn free_response = nullptr;
};

// loader_mode: "auto", "loadlibrary" or "manual". Auto tries the Windows loader
// first, then a private image mapping for environments that reject unsigned
// LoadLibrary calls. The returned module is either fully mapped or untouched.
bool LoadPayloadModule(const std::wstring& path, const std::string& loader_mode,
                       LoadedPayloadModule* out, std::string* error_code,
                       std::string* error_detail);

// Releases a module only before it has been activated (failed/duplicate load).
// Active payloads stay mapped until process exit in this version.
void UnloadFailedPayloadModule(LoadedPayloadModule* module);

std::wstring Utf8ToWide(const std::string& text);
std::string WideToUtf8(const std::wstring& text);
