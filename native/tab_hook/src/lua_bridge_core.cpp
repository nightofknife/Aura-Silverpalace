// Resident Lua bridge core: resolves Lua 5.4, installs one lua_pcallk hook,
// and executes queued source snippets on the game thread. Business commands
// live in replaceable payloads and call this core through the host API.
#include <windows.h>
#include <tlhelp32.h>

#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "lua_bridge_core.hpp"

namespace {

using LuaPcallkFn = int (*)(void*, int, int, int, long long, void*);
using LuaLoadBufferFn = int (*)(void*, const char*, size_t, const char*, const char*);
using LuaToStringFn = const char* (*)(void*, int, size_t*);
using LuaSettopFn = void (*)(void*, int);

struct LuaApi {
  LuaPcallkFn pcallk = nullptr;
  LuaLoadBufferFn loadbufferx = nullptr;
  LuaToStringFn tolstring = nullptr;
  LuaSettopFn settop = nullptr;
};

LuaApi g_api;
LuaPcallkFn g_real_pcallk = nullptr;
void* g_trampoline = nullptr;
HMODULE g_self_module = nullptr;
bool g_lua_ready = false;
std::string g_bridge_error_code = "bridge_initializing";
std::string g_bridge_error_detail = "Hook initialization has not completed.";

CRITICAL_SECTION g_lock;
bool g_lock_ready = false;
HANDLE g_done_event = nullptr;
thread_local bool t_in_hook = false;

// 0 idle, 1 pending, 2 taken by the game thread, 3 completed, 5 completed after
// the caller already timed out.
enum RequestKind {
  kRequestNone = 0,
  kRequestLua = 1,
  kRequestNative = 2,
};
int g_state = 0;
int g_request_kind = kRequestNone;
std::string g_request_source;
std::string g_lua_text;
std::string g_lua_error;
bool g_lua_ok = false;
AuraHostGameThreadCallback g_native_callback = nullptr;
void* g_native_user = nullptr;
int32_t g_native_result = 0;

std::string Format(const char* fmt, ...) {
  char buffer[1024] = {};
  va_list args;
  va_start(args, fmt);
  std::vsnprintf(buffer, sizeof(buffer), fmt, args);
  va_end(args);
  return buffer;
}

struct Pattern {
  std::vector<int> bytes;  // -1 is a wildcard nibble/byte pair wildcard byte
};

bool ParsePattern(const char* text, Pattern* pattern) {
  pattern->bytes.clear();
  const char* p = text;
  while (*p) {
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
    if (!*p) break;
    if (p[0] == '?' && p[1] == '?') {
      pattern->bytes.push_back(-1);
      p += 2;
    } else {
      char* end = nullptr;
      const long value = std::strtol(p, &end, 16);
      if (end != p + 2 || value < 0 || value > 0xFF) return false;
      pattern->bytes.push_back(static_cast<int>(value));
      p += 2;
    }
    if (*p && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') return false;
  }
  return !pattern->bytes.empty();
}

bool MatchPattern(const uint8_t* data, const Pattern& pattern) {
  for (size_t i = 0; i < pattern.bytes.size(); ++i) {
    if (pattern.bytes[i] >= 0 && data[i] != static_cast<uint8_t>(pattern.bytes[i])) {
      return false;
    }
  }
  return true;
}

std::vector<void*> ScanPattern(const uint8_t* start, size_t size, const Pattern& pattern) {
  std::vector<void*> hits;
  if (!start || size < pattern.bytes.size() || pattern.bytes.empty()) return hits;
  const int first = pattern.bytes[0];
  const uint8_t first_byte = static_cast<uint8_t>(first < 0 ? 0 : first);
  const size_t limit = size - pattern.bytes.size() + 1;
  if (first >= 0) {
    size_t offset = 0;
    while (offset < limit) {
      const void* found = std::memchr(start + offset, first_byte, limit - offset);
      if (!found) break;
      const size_t pos = static_cast<const uint8_t*>(found) - start;
      if (MatchPattern(start + pos, pattern)) hits.push_back(
          const_cast<uint8_t*>(start + pos));
      offset = pos + 1;
      if (hits.size() >= 4) break;
    }
  } else {
    for (size_t pos = 0; pos < limit; ++pos) {
      if (MatchPattern(start + pos, pattern)) hits.push_back(
          const_cast<uint8_t*>(start + pos));
      if (hits.size() >= 4) break;
    }
  }
  return hits;
}

struct ModuleInfo {
  uintptr_t base = 0;
  size_t size = 0;
};

std::vector<ModuleInfo> CurrentModules() {
  std::vector<ModuleInfo> modules;
  const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32,
                                                   GetCurrentProcessId());
  if (snapshot == INVALID_HANDLE_VALUE) return modules;
  MODULEENTRY32W entry{};
  entry.dwSize = sizeof(entry);
  if (Module32FirstW(snapshot, &entry)) {
    do {
      ModuleInfo info;
      info.base = reinterpret_cast<uintptr_t>(entry.modBaseAddr);
      info.size = entry.modBaseSize;
      modules.push_back(info);
    } while (Module32NextW(snapshot, &entry));
  }
  CloseHandle(snapshot);
  // Prefer the host image: the shipping client statically links Lua 5.4.
  const uintptr_t host = reinterpret_cast<uintptr_t>(GetModuleHandleW(nullptr));
  std::stable_sort(modules.begin(), modules.end(),
                   [host](const ModuleInfo& a, const ModuleInfo& b) {
                     return (a.base == host) > (b.base == host);
                   });
  return modules;
}

std::vector<void*> FindPatternsInModule(const ModuleInfo& module, const Pattern& pattern) {
  std::vector<void*> all;
  const auto* base = reinterpret_cast<const uint8_t*>(module.base);
  if (!base) return all;
  const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
  if (dos->e_magic != IMAGE_DOS_SIGNATURE) return all;
  const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
  if (nt->Signature != IMAGE_NT_SIGNATURE) return all;
  const IMAGE_SECTION_HEADER* section = IMAGE_FIRST_SECTION(nt);
  for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i, ++section) {
    if (!(section->Characteristics & IMAGE_SCN_MEM_EXECUTE)) continue;
    const DWORD span = section->Misc.VirtualSize ? section->Misc.VirtualSize
                                                 : section->SizeOfRawData;
    if (span < pattern.bytes.size()) continue;
    const uint8_t* start = base + section->VirtualAddress;
    const uint8_t* end = start + span;
    if (end < base || end > base + module.size) continue;
    const auto hits = ScanPattern(start, span, pattern);
    all.insert(all.end(), hits.begin(), hits.end());
    if (all.size() > 1) break;
  }
  return all;
}

bool ResolveFromExports(LuaApi* api) {
  for (const ModuleInfo& module : CurrentModules()) {
    const auto handle = reinterpret_cast<HMODULE>(module.base);
    const auto pcallk = reinterpret_cast<LuaPcallkFn>(GetProcAddress(handle, "lua_pcallk"));
    const auto loadbuffer =
        reinterpret_cast<LuaLoadBufferFn>(GetProcAddress(handle, "luaL_loadbufferx"));
    const auto tolstring = reinterpret_cast<LuaToStringFn>(GetProcAddress(handle, "lua_tolstring"));
    const auto settop = reinterpret_cast<LuaSettopFn>(GetProcAddress(handle, "lua_settop"));
    if (pcallk && loadbuffer && tolstring && settop) {
      api->pcallk = pcallk;
      api->loadbufferx = loadbuffer;
      api->tolstring = tolstring;
      api->settop = settop;
      return true;
    }
  }
  return false;
}

bool ResolveFromPatterns(LuaApi* api, std::string* detail) {
  struct Entry {
    const char* name;
    const char* patterns[3];
    size_t pattern_count;
    void** target;
  };
  // Variant 1 is taken from the local 1.0.0.17 runtime dump. Variant 2 is from
  // Lua 5.4.6 compiled with the current MSVC toolchain. A candidate must have
  // exactly one hit in the preferred module, then fall back to exactly one hit
  // across all executable sections before it is used.
  const Entry entries[] = {
      {"lua_pcallk",
       {"48 89 74 24 18 57 48 83 ec 40 33 f6 48 89 6c 24 58 49 63 c1 41 8b e8 48 8b f9 45 85 c9",
        "48 89 74 24 18 48 89 7c 24 20 41 56 48 83 ec 40 33 f6 48 89 6c 24 58 4c 8d 71 10",
        nullptr},
       2, reinterpret_cast<void**>(&api->pcallk)},
      {"luaL_loadbufferx",
       {"48 83 ec 48 48 8b 44 24 70 48 89 54 24 30 48 8d 15 ?? ?? ?? ?? 4c 89 44 24 38 4c 8d 44 24 30 48 89 44 24 20 e8",
        nullptr, nullptr},
       1, reinterpret_cast<void**>(&api->loadbufferx)},
      {"lua_tolstring",
       {"48 89 5c 24 08 48 89 74 24 10 57 48 83 ec 20 49 8b d8 8b f2 48 8b f9",
        nullptr, nullptr},
       1, reinterpret_cast<void**>(&api->tolstring)},
      {"lua_settop",
       {"48 89 5c 24 08 57 48 83 ec 20 48 63 c2 48 8b d9 48 ff c0 85 d2",
        "40 53 48 83 ec 20 48 63 c2 48 8b d9 48 ff c0 85 d2",
        nullptr},
       2, reinterpret_cast<void**>(&api->settop)},
  };
  const auto modules = CurrentModules();
  const auto self_base = reinterpret_cast<uintptr_t>(g_self_module);
  const auto host_base = reinterpret_cast<uintptr_t>(GetModuleHandleW(nullptr));
  auto module_for_address = [&modules](const void* address) -> const ModuleInfo* {
    const auto value = reinterpret_cast<uintptr_t>(address);
    for (const ModuleInfo& module : modules) {
      if (value >= module.base && value < module.base + module.size) return &module;
    }
    return nullptr;
  };
  // Prefer the module that owns lua_pcallk. The host image statically links
  // Lua, and some larger game DLLs ship a second Lua copy with identical
  // function prologues. Restricting the remaining lookups to that module
  // resolves those duplicates without weakening the uniqueness check inside
  // the owner.
  uintptr_t lua_module = host_base;
  std::string counts;
  for (const Entry& entry : entries) {
    bool resolved = false;
    bool ambiguous = false;
    std::string variants;
    for (size_t variant = 0; variant < entry.pattern_count; ++variant) {
      Pattern pattern;
      if (!ParsePattern(entry.patterns[variant], &pattern)) {
        *detail = std::string("invalid built-in Lua pattern for ") + entry.name;
        return false;
      }
      std::vector<void*> hits;
      const ModuleInfo* preferred = nullptr;
      for (const ModuleInfo& module : modules) {
        if (module.base == lua_module) {
          preferred = &module;
          break;
        }
      }
      if (preferred) {
        hits = FindPatternsInModule(*preferred, pattern);
      }
      if (hits.empty()) {
        for (const ModuleInfo& module : modules) {
          if (module.base == self_base || module.base == lua_module) continue;
          const auto module_hits = FindPatternsInModule(module, pattern);
          hits.insert(hits.end(), module_hits.begin(), module_hits.end());
          if (hits.size() > 1) break;
        }
      }
      variants += Format(" v%zu=%zu", variant + 1, hits.size());
      if (hits.size() > 1) {
        ambiguous = true;
        break;
      }
      if (hits.size() == 1) {
        *entry.target = hits.front();
        resolved = true;
        if (std::strcmp(entry.name, "lua_pcallk") == 0) {
          const ModuleInfo* owner = module_for_address(hits.front());
          if (owner) lua_module = owner->base;
        }
        break;
      }
    }
    counts += std::string(" ") + entry.name + variants;
    if (!resolved || ambiguous) {
      *detail = std::string("Lua pattern candidates") + counts;
      return false;
    }
  }
  *detail = std::string("matched") + counts;
  return true;
}

struct DecodedInstruction {
  size_t length = 0;
  bool rip_relative = false;
};

bool IsLegacyPrefix(uint8_t b) {
  switch (b) {
    case 0xF0: case 0xF2: case 0xF3:
    case 0x2E: case 0x36: case 0x3E: case 0x26:
    case 0x64: case 0x65: case 0x66: case 0x67:
      return true;
    default:
      return false;
  }
}

// Decodes only the common integer/control instructions found in function
// prologues. Encountering an unsupported form aborts the hook installation
// instead of guessing an instruction boundary.
size_t DecodeModRm(const uint8_t* code, size_t size, size_t pos, bool* rip_relative,
                   int* reg_field) {
  if (pos >= size) return 0;
  const uint8_t modrm = code[pos++];
  const int mod = modrm >> 6;
  const int reg = (modrm >> 3) & 7;
  const int rm = modrm & 7;
  if (reg_field) *reg_field = reg;
  if (mod != 3) {
    if (rm == 4) {
      if (pos >= size) return 0;
      const uint8_t sib = code[pos++];
      const int base = sib & 7;
      if (mod == 0 && base == 5) pos += 4;
    } else if (mod == 0 && rm == 5) {
      if (rip_relative) *rip_relative = true;
      pos += 4;
    }
    if (mod == 1) pos += 1;
    else if (mod == 2) pos += 4;
  }
  return pos <= size ? pos : 0;
}

DecodedInstruction DecodeInstruction(const uint8_t* code, size_t size) {
  DecodedInstruction result;
  if (!code || size == 0) return result;
  size_t pos = 0;
  bool operand_size_16 = false;
  bool rex_w = false;
  while (pos < size) {
    const uint8_t b = code[pos];
    if (IsLegacyPrefix(b)) {
      if (b == 0x66) operand_size_16 = true;
      ++pos;
      continue;
    }
    if (b >= 0x40 && b <= 0x4F) {
      rex_w = (b & 0x08) != 0;
      ++pos;
      continue;
    }
    break;
  }
  if (pos >= size) return result;
  uint8_t op = code[pos++];
  auto modrm = [&]() -> bool {
    pos = DecodeModRm(code, size, pos, &result.rip_relative, nullptr);
    return pos != 0;
  };
  auto imm = [&](size_t n) -> bool {
    pos += n;
    return pos <= size;
  };

  if (op == 0x0F) {
    if (pos >= size) return result;
    const uint8_t op2 = code[pos++];
    if (op2 == 0x1F || (op2 >= 0x40 && op2 <= 0x4F) || op2 == 0xAF ||
        op2 == 0xB6 || op2 == 0xB7 || op2 == 0xBE || op2 == 0xBF) {
      if (!modrm()) return result;
    } else if (op2 == 0x05 || op2 == 0x0B || op2 == 0x31 || op2 == 0x34 ||
               op2 == 0x35 || op2 == 0xA2 || op2 == 0x77) {
      // No ModRM/immediate for these syscall/rdtsc forms.
    } else {
      return result;
    }
    result.length = pos;
    return result;
  }

  bool has_modrm = false;
  size_t immediate = 0;
  switch (op) {
    case 0x00: case 0x01: case 0x02: case 0x03:
    case 0x08: case 0x09: case 0x0A: case 0x0B:
    case 0x10: case 0x11: case 0x12: case 0x13:
    case 0x18: case 0x19: case 0x1A: case 0x1B:
    case 0x20: case 0x21: case 0x22: case 0x23:
    case 0x28: case 0x29: case 0x2A: case 0x2B:
    case 0x30: case 0x31: case 0x32: case 0x33:
    case 0x38: case 0x39: case 0x3A: case 0x3B:
    case 0x63: case 0x84: case 0x85: case 0x86: case 0x87:
    case 0x88: case 0x89: case 0x8A: case 0x8B:
    case 0x8D: case 0x8F: case 0xD0: case 0xD1:
    case 0xD2: case 0xD3: case 0xFE: case 0xFF:
      has_modrm = true;
      break;
    case 0xC0: case 0xC1: case 0xC6: case 0x80: case 0x82: case 0x83: case 0x6B:
      has_modrm = true;
      immediate = 1;
      break;
    case 0xC7: case 0x81: case 0x69:
      has_modrm = true;
      immediate = 4;
      break;
    case 0xF6: case 0xF7:
      has_modrm = true;
      immediate = static_cast<size_t>(-1);  // decoded using the ModRM reg field
      break;
    case 0x05: case 0x0D: case 0x15: case 0x1D:
    case 0x25: case 0x2D: case 0x35: case 0x3D:
    case 0x68: case 0xE8: case 0xE9: case 0xA9:
      immediate = operand_size_16 ? 2 : 4;
      break;
    case 0x6A: case 0x70: case 0x71: case 0x72: case 0x73:
    case 0x74: case 0x75: case 0x76: case 0x77:
    case 0x78: case 0x79: case 0x7A: case 0x7B:
    case 0x7C: case 0x7D: case 0x7E: case 0x7F:
    case 0xEB: case 0xE0: case 0xE1: case 0xE2: case 0xE3:
    case 0xA8: case 0xB0: case 0xB1: case 0xB2: case 0xB3:
    case 0xB4: case 0xB5: case 0xB6: case 0xB7: case 0xCD:
      immediate = 1;
      break;
    case 0xB8: case 0xB9: case 0xBA: case 0xBB:
    case 0xBC: case 0xBD: case 0xBE: case 0xBF:
      immediate = rex_w ? 8 : (operand_size_16 ? 2 : 4);
      break;
    case 0xC2: case 0xCA:
      immediate = 2;
      break;
    case 0xA0: case 0xA1: case 0xA2: case 0xA3:
      immediate = 8;  // moffs64; address-size prefix is not used in prologues
      break;
    case 0x50: case 0x51: case 0x52: case 0x53:
    case 0x54: case 0x55: case 0x56: case 0x57:
    case 0x58: case 0x59: case 0x5A: case 0x5B:
    case 0x5C: case 0x5D: case 0x5E: case 0x5F:
    case 0x90: case 0x91: case 0x92: case 0x93:
    case 0x94: case 0x95: case 0x96: case 0x97:
    case 0x98: case 0x99: case 0x9B: case 0x9C:
    case 0x9D: case 0x9E: case 0x9F:
    case 0xC3: case 0xC9: case 0xCB: case 0xCC:
    case 0xF5: case 0xF8: case 0xF9: case 0xFA:
    case 0xFB: case 0xFC: case 0xFD:
      break;
    default:
      return result;
  }
  if (has_modrm) {
    int reg = 0;
    pos = DecodeModRm(code, size, pos, &result.rip_relative, &reg);
    if (pos == 0) return result;
    if (immediate == static_cast<size_t>(-1)) {
      immediate = (reg == 0 || reg == 1) ? (op == 0xF6 ? 1 : (operand_size_16 ? 2 : 4)) : 0;
    }
  }
  if (immediate) {
    if (!imm(immediate)) return result;
  }
  result.length = pos;
  return result;
}

// ---------------------------------------------------------------------------
// Inline trampoline hook
// ---------------------------------------------------------------------------

bool SuspendOtherThreads(std::vector<HANDLE>* threads) {
  const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
  if (snapshot == INVALID_HANDLE_VALUE) return false;
  const DWORD pid = GetCurrentProcessId();
  const DWORD self_tid = GetCurrentThreadId();
  THREADENTRY32 entry{};
  entry.dwSize = sizeof(entry);
  bool ok = true;
  if (Thread32First(snapshot, &entry)) {
    do {
      if (entry.th32OwnerProcessID != pid || entry.th32ThreadID == self_tid) continue;
      const HANDLE thread = OpenThread(THREAD_SUSPEND_RESUME, FALSE, entry.th32ThreadID);
      if (!thread) {
        ok = false;
        break;
      }
      if (SuspendThread(thread) == static_cast<DWORD>(-1)) {
        CloseHandle(thread);
        ok = false;
        break;
      }
      threads->push_back(thread);
    } while (Thread32Next(snapshot, &entry));
  }
  CloseHandle(snapshot);
  if (!ok) {
    for (HANDLE thread : *threads) {
      ResumeThread(thread);
      CloseHandle(thread);
    }
    threads->clear();
  }
  return ok;
}

void ResumeThreads(std::vector<HANDLE>* threads) {
  for (HANDLE thread : *threads) {
    ResumeThread(thread);
    CloseHandle(thread);
  }
  threads->clear();
}

bool InstallHook(LuaPcallkFn target, LuaPcallkFn hook, std::string* detail) {
  if (!target || !hook) {
    *detail = "missing hook target";
    return false;
  }
  const auto* code = reinterpret_cast<const uint8_t*>(target);
  size_t stolen = 0;
  while (stolen < 14) {
    const DecodedInstruction decoded = DecodeInstruction(code + stolen, 64);
    if (decoded.length == 0) {
      *detail = Format("unsupported instruction at lua_pcallk+0x%zx", stolen);
      return false;
    }
    if (decoded.rip_relative) {
      *detail = Format("rip-relative instruction at lua_pcallk+0x%zx", stolen);
      return false;
    }
    stolen += decoded.length;
    if (stolen > 48) {
      *detail = "lua_pcallk prologue is unexpectedly long";
      return false;
    }
  }
  auto* trampoline = static_cast<uint8_t*>(VirtualAlloc(
      nullptr, stolen + 16, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
  if (!trampoline) {
    *detail = Format("VirtualAlloc for trampoline failed (%lu)", GetLastError());
    return false;
  }
  std::memcpy(trampoline, reinterpret_cast<const void*>(target), stolen);
  // jmp qword ptr [rip + 0]
  static constexpr uint8_t kJump[] = {0xFF, 0x25, 0x00, 0x00, 0x00, 0x00};
  std::memcpy(trampoline + stolen, kJump, sizeof(kJump));
  const auto return_address = reinterpret_cast<uintptr_t>(target) + stolen;
  std::memcpy(trampoline + stolen + sizeof(kJump), &return_address, sizeof(return_address));
  DWORD old_protect = 0;
  if (!VirtualProtect(trampoline, stolen + 16, PAGE_EXECUTE_READ, &old_protect)) {
    *detail = Format("VirtualProtect trampoline failed (%lu)", GetLastError());
    VirtualFree(trampoline, 0, MEM_RELEASE);
    return false;
  }

  std::vector<HANDLE> threads;
  if (!SuspendOtherThreads(&threads)) {
    *detail = "could not suspend all target threads for the hook patch";
    VirtualFree(trampoline, 0, MEM_RELEASE);
    return false;
  }
  DWORD target_old = 0;
  bool patched = false;
  if (VirtualProtect(reinterpret_cast<void*>(target), stolen, PAGE_EXECUTE_READWRITE, &target_old)) {
    auto* destination = reinterpret_cast<uint8_t*>(target);
    const auto hook_address = reinterpret_cast<uintptr_t>(hook);
    std::memcpy(destination, kJump, sizeof(kJump));
    std::memcpy(destination + sizeof(kJump), &hook_address, sizeof(hook_address));
    if (stolen > sizeof(kJump) + sizeof(hook_address)) {
      std::memset(destination + sizeof(kJump) + sizeof(hook_address), 0x90,
                  stolen - sizeof(kJump) - sizeof(hook_address));
    }
    FlushInstructionCache(GetCurrentProcess(), reinterpret_cast<LPCVOID>(target), stolen);
    DWORD ignored = 0;
    VirtualProtect(reinterpret_cast<void*>(target), stolen, target_old, &ignored);
    patched = true;
  } else {
    *detail = Format("VirtualProtect lua_pcallk failed (%lu)", GetLastError());
  }
  ResumeThreads(&threads);
  if (!patched) {
    VirtualFree(trampoline, 0, MEM_RELEASE);
    return false;
  }
  g_trampoline = trampoline;
  g_real_pcallk = reinterpret_cast<LuaPcallkFn>(trampoline);
  *detail = Format("stole %zu bytes from lua_pcallk", stolen);
  return true;
}
// ---------------------------------------------------------------------------
// Structured execution for the host API
// ---------------------------------------------------------------------------

struct LuaChunkResult {
  bool ok = false;
  std::string text;
  std::string error;
};

std::string ReadTopString(void* state) {
  size_t length = 0;
  const char* text = g_api.tolstring(state, -1, &length);
  if (!text) return {};
  return std::string(text, length);
}

LuaChunkResult RunLuaChunk(void* state, const std::string& source) {
  LuaChunkResult result;
  const int load = g_api.loadbufferx(state, source.data(), source.size(), "=aura_tab", "t");
  if (load != 0) {
    result.error = ReadTopString(state);
    g_api.settop(state, -2);
    return result;
  }
  const int call = g_real_pcallk(state, 0, 1, 0, 0, nullptr);
  if (call != 0) {
    result.error = ReadTopString(state);
    g_api.settop(state, -2);
    return result;
  }
  result.ok = true;
  result.text = ReadTopString(state);
  g_api.settop(state, -2);
  return result;
}

int HookedLuaPcallk(void* state, int nargs, int nresults, int errfunc, long long ctx, void* k);

bool EnsureLuaHook() {
  if (g_lua_ready) return true;
  std::string resolve_detail;
  LuaApi api;
  bool resolved = ResolveFromExports(&api);
  if (!resolved) {
    resolved = ResolveFromPatterns(&api, &resolve_detail);
  } else {
    resolve_detail = "resolved Lua API from module exports";
  }
  if (!resolved) {
    g_bridge_error_code = "lua_runtime_unavailable";
    g_bridge_error_detail = resolve_detail;
    return false;
  }
  g_api = api;
  std::string hook_detail;
  if (InstallHook(api.pcallk, reinterpret_cast<LuaPcallkFn>(&HookedLuaPcallk), &hook_detail)) {
    g_lua_ready = true;
    g_bridge_error_code.clear();
    g_bridge_error_detail.clear();
    return true;
  }
  g_bridge_error_code = "hook_install_failed";
  g_bridge_error_detail = hook_detail;
  return false;
}

int HookedLuaPcallk(void* state, int nargs, int nresults, int errfunc, long long ctx, void* k) {
  if (!g_real_pcallk) return 0;
  if (t_in_hook) return g_real_pcallk(state, nargs, nresults, errfunc, ctx, k);
  t_in_hook = true;
  struct Reset {
    ~Reset() { t_in_hook = false; }
  } reset;

  std::string source;
  bool claimed = false;
  int request_kind = kRequestNone;
  AuraHostGameThreadCallback native_callback = nullptr;
  void* native_user = nullptr;
  if (g_lock_ready) {
    EnterCriticalSection(&g_lock);
    if (g_state == 1) {
      g_state = 2;
      request_kind = g_request_kind;
      if (request_kind == kRequestNative) {
        native_callback = g_native_callback;
        native_user = g_native_user;
      } else {
        source = g_request_source;
      }
      claimed = true;
    }
    LeaveCriticalSection(&g_lock);
  }
  if (claimed) {
    if (request_kind == kRequestNative) {
      int32_t native_result = -1;
      if (native_callback) native_result = native_callback(native_user);
      EnterCriticalSection(&g_lock);
      if (g_state == 2) {
        g_native_result = native_result;
        g_state = 3;
        if (g_done_event) SetEvent(g_done_event);
      } else if (g_state == 5) {
        // The caller already timed out and discarded this late result.
        g_native_result = 0;
        g_state = 0;
        g_request_kind = kRequestNone;
        g_native_callback = nullptr;
        g_native_user = nullptr;
      }
      LeaveCriticalSection(&g_lock);
    } else {
      const LuaChunkResult chunk = RunLuaChunk(state, source);
      EnterCriticalSection(&g_lock);
      if (g_state == 2) {
        g_lua_ok = chunk.ok;
        g_lua_text = chunk.text;
        g_lua_error = chunk.error;
        g_state = 3;
        if (g_done_event) SetEvent(g_done_event);
      } else if (g_state == 5) {
        // The caller already timed out and discarded this late result.
        g_lua_ok = false;
        g_lua_text.clear();
        g_lua_error.clear();
        g_state = 0;
        g_request_kind = kRequestNone;
        g_native_callback = nullptr;
        g_native_user = nullptr;
        g_native_result = 0;
      }
      LeaveCriticalSection(&g_lock);
    }
  }
  return g_real_pcallk(state, nargs, nresults, errfunc, ctx, k);
}

bool QueueGameThreadRequest(bool native, const std::string& source,
                            AuraHostGameThreadCallback callback, void* user,
                            uint32_t timeout_ms, LuaBridgeExecution* failure) {
  const ULONGLONG idle_deadline =
      GetTickCount64() + static_cast<ULONGLONG>(timeout_ms) + 2000ULL;
  for (;;) {
    EnterCriticalSection(&g_lock);
    if (g_state == 0) {
      g_request_kind = native ? kRequestNative : kRequestLua;
      g_request_source = native ? std::string() : source;
      g_native_callback = native ? callback : nullptr;
      g_native_user = native ? user : nullptr;
      g_native_result = 0;
      g_lua_text.clear();
      g_lua_error.clear();
      g_lua_ok = false;
      g_state = 1;
      if (g_done_event) ResetEvent(g_done_event);
      LeaveCriticalSection(&g_lock);
      return true;
    }
    LeaveCriticalSection(&g_lock);
    if (GetTickCount64() >= idle_deadline) {
      failure->status = AURA_LUA_BUSY;
      failure->code = "bridge_busy";
      failure->detail = "previous Lua request is still active";
      return false;
    }
    Sleep(2);
  }
}

LuaBridgeExecution WaitForGameThreadRequest(uint32_t timeout_ms) {
  LuaBridgeExecution result;
  const DWORD wait =
      g_done_event ? WaitForSingleObject(g_done_event, timeout_ms) : WAIT_TIMEOUT;
  EnterCriticalSection(&g_lock);
  const int kind = g_request_kind;
  if (g_state == 3) {
    if (kind == kRequestNative) {
      result.status = AURA_LUA_OK;
      result.callback_result = g_native_result;
    } else {
      result.status = g_lua_ok ? AURA_LUA_OK : AURA_LUA_ERROR;
      result.text = g_lua_ok ? g_lua_text : g_lua_error;
    }
    result.flags = AURA_HOST_RESULT_PROCESSED | AURA_HOST_RESULT_TAKEN;
    g_state = 0;
    g_request_kind = kRequestNone;
    g_native_callback = nullptr;
    g_native_user = nullptr;
    g_native_result = 0;
  } else if (wait == WAIT_TIMEOUT && g_state == 1) {
    g_state = 0;
    g_request_kind = kRequestNone;
    g_native_callback = nullptr;
    g_native_user = nullptr;
    g_native_result = 0;
    result.status = AURA_LUA_TIMEOUT_NOT_STARTED;
  } else if (wait == WAIT_TIMEOUT && g_state == 2) {
    g_state = 5;
    result.status = AURA_LUA_TIMEOUT_RUNNING;
    result.flags = AURA_HOST_RESULT_TAKEN;
  } else {
    result.status = AURA_LUA_INTERNAL;
    result.code = "bridge_state_invalid";
    result.detail = "unexpected bridge state";
  }
  LeaveCriticalSection(&g_lock);
  return result;
}

}  // namespace

bool LuaBridgeInitialize(HMODULE self_module) {
  g_self_module = self_module;
  if (g_lock_ready) return true;
  InitializeCriticalSection(&g_lock);
  g_lock_ready = true;
  g_done_event = CreateEventW(nullptr, TRUE, FALSE, nullptr);
  return g_done_event != nullptr;
}

bool LuaBridgeIsReady() { return g_lua_ready; }

bool LuaBridgeEnsureHook(std::string* code, std::string* detail) {
  if (EnsureLuaHook()) return true;
  if (code) *code = g_bridge_error_code;
  if (detail) *detail = g_bridge_error_detail;
  return false;
}

LuaBridgeExecution LuaBridgeRun(const std::string& source, uint32_t timeout_ms) {
  LuaBridgeExecution result;
  if (!g_lock_ready) {
    result.status = AURA_LUA_NOT_READY;
    result.code = "bridge_not_ready";
    result.detail = "bridge synchronization is not initialized";
    return result;
  }
  if (!EnsureLuaHook()) {
    result.status = AURA_LUA_UNAVAILABLE;
    result.code = g_bridge_error_code;
    result.detail = g_bridge_error_detail;
    return result;
  }
  LuaBridgeExecution failure;
  if (!QueueGameThreadRequest(false, source, nullptr, nullptr, timeout_ms, &failure)) {
    return failure;
  }
  return WaitForGameThreadRequest(timeout_ms);
}

LuaBridgeExecution LuaBridgeRunNative(AuraHostGameThreadCallback callback, void* user,
                                      uint32_t timeout_ms) {
  LuaBridgeExecution result;
  if (!callback) {
    result.status = AURA_LUA_INTERNAL;
    result.code = "callback_missing";
    result.detail = "run_on_game_thread callback is null";
    return result;
  }
  if (!g_lock_ready) {
    result.status = AURA_LUA_NOT_READY;
    result.code = "bridge_not_ready";
    result.detail = "bridge synchronization is not initialized";
    return result;
  }
  if (!EnsureLuaHook()) {
    result.status = AURA_LUA_UNAVAILABLE;
    result.code = g_bridge_error_code;
    result.detail = g_bridge_error_detail;
    return result;
  }
  LuaBridgeExecution failure;
  if (!QueueGameThreadRequest(true, {}, callback, user, timeout_ms, &failure)) {
    return failure;
  }
  return WaitForGameThreadRequest(timeout_ms);
}
