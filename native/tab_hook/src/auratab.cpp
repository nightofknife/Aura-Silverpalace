// aura_tab_bridge: process-local Lua 5.4 hook for Silver Palace tab control.
//
// Loaded into a target through the ordinary LoadLibraryW injection path, this
// DLL resolves Lua's C API (module exports first, then known code signatures),
// installs one trampoline on lua_pcallk, and executes a small Lua command on
// the game thread at the next lua_pcallk entry. No system mouse/keyboard input,
// foreground activation, process memory patching of game data, or protection
// bypass is performed.
#include <windows.h>
#include <tlhelp32.h>

#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <string>
#include <vector>

#include "input_script.hpp"
#include "lua_script.hpp"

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

enum class Op { None, Status, Tabs, Click, Eval, Input };

// 0 idle, 1 pending, 2 taken by the Lua thread, 3 completed, 5 completed after
// the caller already timed out.
int g_state = 0;
Op g_op = Op::None;
int g_index = 0;
std::string g_response;
std::string g_request_source;

struct RequestResult {
  std::string response;
  bool processed = false;
  bool taken = false;
};

std::string Format(const char* fmt, ...) {
  char buffer[1024] = {};
  va_list args;
  va_start(args, fmt);
  std::vsnprintf(buffer, sizeof(buffer), fmt, args);
  va_end(args);
  return buffer;
}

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
          out += Format("\\u%04x", c);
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

std::string JsonStringOrNull(const std::string& value) {
  if (value.empty() || value == "-") return "null";
  return JsonString(value);
}

std::string JsonIntOrNull(const std::string& value) {
  if (value.empty() || value == "-") return "null";
  char* end = nullptr;
  const long v = std::strtol(value.c_str(), &end, 10);
  if (end == value.c_str() || *end != '\0') return "null";
  return std::to_string(v);
}

std::vector<std::string> SplitTabs(const std::string& line) {
  std::vector<std::string> fields;
  size_t start = 0;
  while (start <= line.size()) {
    const size_t pos = line.find('\t', start);
    if (pos == std::string::npos) {
      fields.push_back(line.substr(start));
      break;
    }
    fields.push_back(line.substr(start, pos - start));
    start = pos + 1;
  }
  return fields;
}

std::vector<std::string> SplitLines(const std::string& text) {
  std::vector<std::string> lines;
  size_t start = 0;
  while (start < text.size()) {
    size_t pos = text.find('\n', start);
    if (pos == std::string::npos) pos = text.size();
    std::string line = text.substr(start, pos - start);
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (!line.empty()) lines.push_back(std::move(line));
    start = pos + 1;
  }
  return lines;
}

// ---------------------------------------------------------------------------
// Lua C API resolution
// ---------------------------------------------------------------------------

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

// ---------------------------------------------------------------------------
// x64 instruction length decoder for the short prologue trampoline
// ---------------------------------------------------------------------------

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
  std::memcpy(trampoline, target, stolen);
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
  if (VirtualProtect(target, stolen, PAGE_EXECUTE_READWRITE, &target_old)) {
    auto* destination = reinterpret_cast<uint8_t*>(target);
    const auto hook_address = reinterpret_cast<uintptr_t>(hook);
    std::memcpy(destination, kJump, sizeof(kJump));
    std::memcpy(destination + sizeof(kJump), &hook_address, sizeof(hook_address));
    if (stolen > sizeof(kJump) + sizeof(hook_address)) {
      std::memset(destination + sizeof(kJump) + sizeof(hook_address), 0x90,
                  stolen - sizeof(kJump) - sizeof(hook_address));
    }
    FlushInstructionCache(GetCurrentProcess(), target, stolen);
    DWORD ignored = 0;
    VirtualProtect(target, stolen, target_old, &ignored);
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
// Lua execution and request handling
// ---------------------------------------------------------------------------

std::string BuildLuaSource(Op op, int index) {
  std::string source = kLuaTemplate;
  const char* command = op == Op::Status ? "status"
                      : (op == Op::Tabs ? "tabs"
                      : (op == Op::Click ? "click" : "invalid"));
  const std::string command_token = "__ATB_COMMAND__";
  const size_t command_pos = source.find(command_token);
  if (command_pos != std::string::npos) source.replace(command_pos, command_token.size(), command);
  const std::string index_token = "__ATB_INDEX__";
  const size_t index_pos = source.find(index_token);
  if (index_pos != std::string::npos) source.replace(index_pos, index_token.size(),
                                                     std::to_string(index));
  return source;
}

std::string ReadTopString(void* state) {
  size_t length = 0;
  const char* text = g_api.tolstring(state, -1, &length);
  if (!text) return {};
  return std::string(text, length);
}

std::string RunLuaChunk(void* state, const std::string& source, std::string* error) {
  const int load = g_api.loadbufferx(state, source.data(), source.size(), "=aura_tab", "t");
  if (load != 0) {
    *error = ReadTopString(state);
    g_api.settop(state, -2);
    return {};
  }
  const int call = g_real_pcallk(state, 0, 1, 0, 0, nullptr);
  if (call != 0) {
    *error = ReadTopString(state);
    g_api.settop(state, -2);
    return {};
  }
  std::string result = ReadTopString(state);
  g_api.settop(state, -2);
  return result;
}

std::string UnavailableQuery(const std::string& code, const std::string& detail) {
  return "{\"ok\":false,\"available\":false,\"reason\":" + JsonString(code) +
         ",\"detail\":" + JsonString(detail) + "}";
}

std::string UnavailableClick(const std::string& code, const std::string& detail,
                             bool invoked_unknown = false) {
  return "{\"ok\":false,\"available\":false,\"error_reason\":\"unavailable\",\"reason\":" +
         JsonString(code) + ",\"detail\":" + JsonString(detail) +
         ",\"page\":\"unknown\",\"before_index\":null,\"after_index\":null,\"invoked\":" +
         (invoked_unknown ? "null" : "false") + "}";
}

std::string TimeoutQuery() {
  return "{\"ok\":false,\"available\":false,\"reason\":\"timeout\","
         "\"detail\":\"The game Lua thread did not process the request before the deadline; no retry was sent.\"}";
}

std::string TimeoutClick(bool invoked_unknown) {
  return "{\"ok\":false,\"available\":false,\"error_reason\":\"timeout\",\"reason\":\"timeout\","
         "\"detail\":\"The game Lua thread did not process the request before the deadline; no retry was sent.\","
         "\"before_index\":null,\"after_index\":null,\"invoked\":" +
         std::string(invoked_unknown ? "null" : "false") + "}";
}

bool IsGuideError(const std::string& reason) {
  return reason.rfind("guide_", 0) == 0;
}

std::string QueryResponse(const std::string& lua_text) {
  const auto lines = SplitLines(lua_text);
  if (lines.empty()) return UnavailableQuery("lua_result_invalid", "empty Lua query result");
  const auto fields = SplitTabs(lines.front());
  if (fields.size() < 5 || fields[0] != "M") {
    return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
  }
  const bool capable = fields[1] == "1";
  std::string reason = fields[2] == "-" ? "" : fields[2];
  const std::string count = fields[3];
  const std::string selected = fields[4];
  const std::string page = (reason.empty() || !IsGuideError(reason)) ? "detective_guide" : "unknown";
  std::string out = "{\"ok\":true,\"available\":";
  out += capable ? "true" : "false";
  out += ",\"page\":" + JsonString(page);
  out += ",\"reason\":" + (reason.empty() ? std::string("null") : JsonString(reason));
  out += ",\"detail\":null";
  out += ",\"tab_count\":" + JsonIntOrNull(count);
  out += ",\"selected_index\":" + JsonIntOrNull(selected);
  out += ",\"tabs\":[";
  bool first = true;
  for (size_t i = 1; i < lines.size(); ++i) {
    const auto row = SplitTabs(lines[i]);
    if (row.size() < 5 || row[0] != "I") continue;
    if (!first) out += ",";
    first = false;
    const bool is_selected = row[2] == "1";
    std::string visible = "null";
    if (row[4] == "1") visible = "true";
    else if (row[4] == "0") visible = "false";
    out += "{\"index\":" + JsonIntOrNull(row[1]) +
           ",\"selected\":" + (is_selected ? "true" : "false") +
           ",\"visible\":" + visible + "}";
  }
  out += "]}";
  return out;
}

std::string ClickResponse(const std::string& lua_text) {
  const auto lines = SplitLines(lua_text);
  if (lines.empty()) return UnavailableClick("lua_result_invalid", "empty Lua click result");
  const auto fields = SplitTabs(lines.front());
  if (fields.size() < 6 || fields[0] != "C") {
    return UnavailableClick("lua_result_invalid", lua_text.substr(0, 300), true);
  }
  const std::string error = fields[1];
  const bool ok = error == "ok";
  const bool guide_error = IsGuideError(error);
  const bool available = !guide_error && error != "selection_unreadable" && error != "tab_list_unavailable";
  std::string detail = fields[5];
  if (detail == "-") detail.clear();
  std::string out = "{\"ok\":";
  out += ok ? "true" : "false";
  out += ",\"available\":";
  out += available ? "true" : "false";
  out += ",\"page\":" + JsonString(guide_error ? "unknown" : "detective_guide");
  out += ",\"error_reason\":" + (ok ? std::string("null") : JsonString(error));
  out += ",\"detail\":" + (detail.empty() ? std::string("null") : JsonString(detail));
  const bool invoked = fields[4] == "1";
  out += ",\"before_index\":" + JsonIntOrNull(fields[2]);
  out += ",\"after_index\":" + JsonIntOrNull(fields[3]);
  out += ",\"invoked\":";
  out += invoked ? "true" : "false";
  out += "}";
  return out;
}

std::string EvalResponse(const std::string& lua_text) {
  return "{\"ok\":true,\"result\":" + JsonString(lua_text) + "}";
}

bool ParseFiniteNumber(const std::string& token, double* value) {
  if (token.empty()) return false;
  char* end = nullptr;
  const double parsed = std::strtod(token.c_str(), &end);
  if (end == token.c_str() || *end != '\0' || !std::isfinite(parsed)) return false;
  *value = parsed;
  return true;
}

bool ParseFlagToken(const std::string& token, bool* value) {
  if (token == "0") {
    *value = false;
    return true;
  }
  if (token == "1") {
    *value = true;
    return true;
  }
  return false;
}

bool ParseTimeoutToken(const std::string& token, DWORD* value) {
  if (token.empty()) return false;
  for (const char ch : token) {
    if (ch < '0' || ch > '9') return false;
  }
  char* end = nullptr;
  const unsigned long parsed = std::strtoul(token.c_str(), &end, 10);
  if (end == token.c_str() || *end != '\0' || parsed == 0) return false;
  *value = static_cast<DWORD>(std::clamp<unsigned long>(parsed, 100UL, 30000UL));
  return true;
}

bool ReplaceAllTokens(std::string* source, const std::string& token,
                      const std::string& replacement) {
  bool replaced = false;
  size_t offset = 0;
  for (;;) {
    const size_t pos = source->find(token, offset);
    if (pos == std::string::npos) break;
    source->replace(pos, token.size(), replacement);
    offset = pos + replacement.size();
    replaced = true;
  }
  return replaced;
}

std::string AddElapsedMs(const std::string& response, ULONGLONG elapsed_ms) {
  if (response.size() < 2 || response.back() != '}') return response;
  return response.substr(0, response.size() - 1) + ",\"elapsed_ms\":" +
         std::to_string(elapsed_ms) + "}";
}

std::string BuildInputLuaSource(const std::string& action, double first, double second,
                                bool override_flag) {
  std::string source = kInputLuaTemplate;
  bool complete = ReplaceAllTokens(&source, "__ATB_INPUT_ACTION__", action);
  complete = ReplaceAllTokens(&source, "__ATB_INPUT_FIRST__", Format("%.9g", first)) && complete;
  complete = ReplaceAllTokens(&source, "__ATB_INPUT_SECOND__", Format("%.9g", second)) && complete;
  complete = ReplaceAllTokens(&source, "__ATB_INPUT_OVERRIDE__", override_flag ? "true" : "false")
             && complete;
  if (!complete) return {};
  return source;
}

std::string InputResponse(const std::string& lua_text) {
  const auto lines = SplitLines(lua_text);
  if (lines.empty()) return UnavailableQuery("lua_result_invalid", "empty Lua input result");
  const auto fields = SplitTabs(lines.front());
  if (fields.size() < 3 || fields[0] != "I") {
    return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
  }
  if (fields[1] == "error") {
    const std::string reason = fields[2].empty() ? std::string("input_unavailable") : fields[2];
    const std::string detail = fields.size() > 3 ? fields[3] : std::string();
    return UnavailableQuery(reason, detail);
  }
  if (fields[1] != "ok") {
    return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
  }
  const std::string& command = fields[2];
  if (command == "look" || command == "move") {
    if (fields.size() < 6) {
      return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
    }
    double first = 0;
    double second = 0;
    bool override_flag = false;
    if (!ParseFiniteNumber(fields[3], &first) || !ParseFiniteNumber(fields[4], &second) ||
        !ParseFlagToken(fields[5], &override_flag)) {
      return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
    }
    std::string out = "{\"ok\":true,\"command\":" + JsonString(command) + ",\"applied\":{";
    if (command == "look") {
      out += "\"pitch\":" + Format("%.9g", first) + ",\"yaw\":" + Format("%.9g", second);
    } else {
      out += "\"right\":" + Format("%.9g", first) + ",\"forward\":" + Format("%.9g", second);
    }
    out += ",\"override\":";
    out += override_flag ? "true" : "false";
    out += "}}";
    return out;
  }
  if (command == "clear") {
    if (fields.size() < 4) {
      return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
    }
    bool override_flag = false;
    if (!ParseFlagToken(fields[3], &override_flag)) {
      return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
    }
    return "{\"ok\":true,\"command\":\"clear\",\"applied\":{\"look\":{\"pitch\":0,\"yaw\":0},"
           "\"move\":{\"right\":0,\"forward\":0},\"override\":" +
           std::string(override_flag ? "true" : "false") + "}}";
  }
  return UnavailableQuery("lua_result_invalid", lua_text.substr(0, 300));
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
  if (InstallHook(api.pcallk, reinterpret_cast<LuaPcallkFn>(&HookedLuaPcallk),
                  &hook_detail)) {
    g_lua_ready = true;
    g_bridge_error_code.clear();
    g_bridge_error_detail.clear();
    return true;
  }
  g_bridge_error_code = "hook_install_failed";
  g_bridge_error_detail = hook_detail;
  return false;
}

std::string ExecuteOnLuaThread(void* state, Op op, int index,
                               const std::string& request_source) {
  std::string error;
  const bool supplied_source = op == Op::Eval || op == Op::Input;
  const std::string source = supplied_source ? request_source : BuildLuaSource(op, index);
  const std::string lua_text = RunLuaChunk(state, source, &error);
  if (!error.empty()) {
    if (op == Op::Click) {
      return UnavailableClick("lua_error", error, true);
    }
    return UnavailableQuery("lua_error", error);
  }
  if (op == Op::Click) return ClickResponse(lua_text);
  if (op == Op::Eval) return EvalResponse(lua_text);
  if (op == Op::Input) return InputResponse(lua_text);
  return QueryResponse(lua_text);
}

int HookedLuaPcallk(void* state, int nargs, int nresults, int errfunc, long long ctx, void* k) {
  if (!g_real_pcallk) return 0;
  if (t_in_hook) return g_real_pcallk(state, nargs, nresults, errfunc, ctx, k);
  t_in_hook = true;
  struct Reset {
    ~Reset() { t_in_hook = false; }
  } reset;

  Op op = Op::None;
  int index = 0;
  std::string request_source;
  bool claimed = false;
  if (g_lock_ready) {
    EnterCriticalSection(&g_lock);
    if (g_state == 1) {
      g_state = 2;
      op = g_op;
      index = g_index;
      request_source = g_request_source;
      claimed = true;
    }
    LeaveCriticalSection(&g_lock);
  }
  if (claimed) {
    const std::string response = ExecuteOnLuaThread(state, op, index, request_source);
    EnterCriticalSection(&g_lock);
    if (g_state == 2) {
      g_response = response;
      g_state = 3;
      if (g_done_event) SetEvent(g_done_event);
    } else if (g_state == 5) {
      // The caller already reported a timeout. Drop this late result.
      g_state = 0;
    }
    LeaveCriticalSection(&g_lock);
  }
  return g_real_pcallk(state, nargs, nresults, errfunc, ctx, k);
}

RequestResult SubmitRequest(Op op, int index, DWORD timeout_ms,
                            const std::string& source = {}) {
  RequestResult result;
  if (!g_lock_ready) {
    result.response = UnavailableClick("bridge_not_ready", "bridge synchronization is not initialized");
    return result;
  }
  const ULONGLONG idle_deadline = GetTickCount64() + static_cast<ULONGLONG>(timeout_ms) + 2000;
  for (;;) {
    EnterCriticalSection(&g_lock);
    if (g_state == 0) {
      g_op = op;
      g_index = index;
      g_response.clear();
      g_request_source = source;
      g_state = 1;
      if (g_done_event) ResetEvent(g_done_event);
      LeaveCriticalSection(&g_lock);
      break;
    }
    LeaveCriticalSection(&g_lock);
    if (GetTickCount64() >= idle_deadline) {
      result.response = op == Op::Click
                            ? UnavailableClick("bridge_busy", "previous Lua request is still active", true)
                            : UnavailableQuery("bridge_busy", "previous Lua request is still active");
      return result;
    }
    Sleep(2);
  }

  const DWORD wait = g_done_event ? WaitForSingleObject(g_done_event, timeout_ms)
                                 : WAIT_TIMEOUT;
  EnterCriticalSection(&g_lock);
  if (g_state == 3) {
    result.response = g_response;
    result.processed = true;
    result.taken = true;
    g_state = 0;
  } else if (wait == WAIT_TIMEOUT && g_state == 1) {
    // No Lua thread ever claimed the request. Drop it before it can run.
    g_state = 0;
    result.response = op == Op::Click ? TimeoutClick(false) : TimeoutQuery();
  } else if (wait == WAIT_TIMEOUT && g_state == 2) {
    // The Lua thread is already executing this request. Its outcome is not
    // observable to the caller now; it must discard the late result.
    g_state = 5;
    result.taken = true;
    result.response = op == Op::Click ? TimeoutClick(true) : TimeoutQuery();
  } else {
    // Defensive fallback; no second Lua attempt is made.
    result.response = op == Op::Click
                          ? UnavailableClick("bridge_busy", "unexpected bridge state", true)
                          : UnavailableQuery("bridge_state_invalid", "unexpected bridge state");
  }
  LeaveCriticalSection(&g_lock);
  return result;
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
    if (!WriteFile(pipe, payload.data() + sent, static_cast<DWORD>(payload.size() - sent),
                   &written, nullptr) || written == 0) {
      return false;
    }
    sent += written;
  }
  FlushFileBuffers(pipe);
  return true;
}

bool ParseOp(const std::string& text, Op* op) {
  if (text == "Q") *op = Op::Status;
  else if (text == "T") *op = Op::Tabs;
  else if (text == "C") *op = Op::Click;
  else return false;
  return true;
}

std::string PingResponse() {
  return "{\"bridge\":true,\"pid\":" + std::to_string(GetCurrentProcessId()) +
         ",\"protocol\":3,\"eval\":true,\"input\":true,\"lua_ready\":" +
         (g_lua_ready ? "true" : "false") + "}";
}

std::string HandleInputLine(const std::string& command, std::istringstream& tokens) {
  bool override_flag = false;
  DWORD timeout_ms = 0;
  if (command == "LOOK" || command == "MOVE") {
    std::string first_token;
    std::string second_token;
    std::string flag_token;
    std::string timeout_token;
    std::string extra;
    if (!(tokens >> first_token >> second_token >> flag_token >> timeout_token) ||
        (tokens >> extra)) {
      return UnavailableQuery(
          "invalid_args",
          command + " expects <first> <second> <override> <timeout_ms>");
    }
    double first = 0;
    double second = 0;
    if (!ParseFiniteNumber(first_token, &first) || !ParseFiniteNumber(second_token, &second) ||
        first < -1.0 || first > 1.0 || second < -1.0 || second > 1.0 ||
        !ParseFlagToken(flag_token, &override_flag) ||
        !ParseTimeoutToken(timeout_token, &timeout_ms)) {
      return UnavailableQuery(
          "invalid_args",
          "axis values must be finite numbers in [-1,1], override must be 0 or 1, "
          "and timeout_ms must be a positive integer");
    }
    const std::string source =
        BuildInputLuaSource(command == "LOOK" ? "look" : "move", first, second, override_flag);
    if (source.empty()) {
      return UnavailableQuery("lua_result_invalid", "input Lua template is incomplete");
    }
    if (!EnsureLuaHook()) {
      return UnavailableQuery(g_bridge_error_code, g_bridge_error_detail);
    }
    const ULONGLONG started = GetTickCount64();
    const RequestResult result = SubmitRequest(Op::Input, 0, timeout_ms, source);
    return AddElapsedMs(result.response, GetTickCount64() - started);
  }
  if (command == "CLEAR") {
    std::string flag_token;
    std::string timeout_token;
    std::string extra;
    if (!(tokens >> flag_token >> timeout_token) || (tokens >> extra)) {
      return UnavailableQuery("invalid_args", "CLEAR expects <override> <timeout_ms>");
    }
    if (!ParseFlagToken(flag_token, &override_flag) ||
        !ParseTimeoutToken(timeout_token, &timeout_ms)) {
      return UnavailableQuery(
          "invalid_args", "override must be 0 or 1 and timeout_ms must be a positive integer");
    }
    const std::string source = BuildInputLuaSource("clear", 0.0, 0.0, override_flag);
    if (source.empty()) {
      return UnavailableQuery("lua_result_invalid", "input Lua template is incomplete");
    }
    if (!EnsureLuaHook()) {
      return UnavailableQuery(g_bridge_error_code, g_bridge_error_detail);
    }
    const ULONGLONG started = GetTickCount64();
    const RequestResult result = SubmitRequest(Op::Input, 0, timeout_ms, source);
    return AddElapsedMs(result.response, GetTickCount64() - started);
  }
  return UnavailableQuery("invalid_args", "unsupported input command");
}

std::string HandlePipeLine(const std::string& line) {
  char request[32] = {};
  char extra = 0;
  DWORD timeout_ms = 1500;
  int index = 0;
  std::istringstream token_stream(line);
  std::string input_command;
  if (token_stream >> input_command) {
    if (input_command == "LOOK" || input_command == "MOVE" || input_command == "CLEAR") {
      return HandleInputLine(input_command, token_stream);
    }
  }
  if (std::sscanf(line.c_str(), "PING %lu %c", &timeout_ms, &extra) == 1) {
    return PingResponse();
  }
  if (line.rfind("E ", 0) == 0) {
    const size_t timeout_end = line.find(' ', 2);
    if (timeout_end == std::string::npos) {
      return UnavailableQuery("protocol_error", "eval expects E <timeout_ms> <lua>");
    }
    const std::string timeout_text = line.substr(2, timeout_end - 2);
    char* timeout_parsed_end = nullptr;
    const unsigned long parsed = std::strtoul(timeout_text.c_str(), &timeout_parsed_end, 10);
    if (timeout_parsed_end == timeout_text.c_str() || *timeout_parsed_end != '\0' ||
        parsed == 0) {
      return UnavailableQuery("protocol_error", "invalid eval timeout");
    }
    const std::string source = line.substr(timeout_end + 1);
    if (source.empty()) {
      return UnavailableQuery("protocol_error", "empty eval Lua source");
    }
    DWORD eval_timeout = std::clamp<DWORD>(static_cast<DWORD>(parsed), 100, 30000);
    if (!EnsureLuaHook()) {
      return UnavailableQuery(g_bridge_error_code, g_bridge_error_detail);
    }
    const RequestResult result = SubmitRequest(Op::Eval, 0, eval_timeout, source);
    return result.response;
  }
  if (std::sscanf(line.c_str(), "C %d %lu %c", &index, &timeout_ms, &extra) == 2) {
    timeout_ms = std::clamp<DWORD>(timeout_ms, 100, 30000);
    if (!EnsureLuaHook()) {
      return UnavailableClick(g_bridge_error_code, g_bridge_error_detail);
    }
    const RequestResult result = SubmitRequest(Op::Click, index, timeout_ms);
    return result.response;
  }
  if (std::sscanf(line.c_str(), "%31s %lu %c", request, &timeout_ms, &extra) == 2) {
    timeout_ms = std::clamp<DWORD>(timeout_ms, 100, 30000);
    Op op = Op::None;
    if (std::strcmp(request, "Q") == 0) op = Op::Status;
    else if (std::strcmp(request, "T") == 0) op = Op::Tabs;
    else return UnavailableQuery("protocol_error", "unknown request opcode");
    if (!EnsureLuaHook()) {
      return UnavailableQuery(g_bridge_error_code, g_bridge_error_detail);
    }
    const RequestResult result = SubmitRequest(op, 0, timeout_ms);
    return result.response;
  }
  return UnavailableQuery("protocol_error", "unsupported request syntax");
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
  g_self_module = nullptr;
  {
    HMODULE module = nullptr;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                               GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           reinterpret_cast<LPCWSTR>(&BridgeMain), &module)) {
      g_self_module = module;
    }
  }
  InitializeCriticalSection(&g_lock);
  g_lock_ready = true;
  g_done_event = CreateEventW(nullptr, TRUE, FALSE, nullptr);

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
    g_self_module = module;
    const HANDLE thread = CreateThread(nullptr, 0, &BridgeMain, nullptr, 0, nullptr);
    if (thread) CloseHandle(thread);
  }
  return TRUE;
}
