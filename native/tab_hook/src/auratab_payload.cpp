// Silver City business payload. It owns the Q/T/C/E/LOOK/MOVE/CLEAR command
// semantics and JSON formatting, and reaches game Lua only through the host
// ABI. It creates no permanent threads and installs no hooks.
#include <windows.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <string>
#include <vector>

#include "input_script.hpp"
#include "lua_script.hpp"
#include "payload_api.h"

#ifndef AURA_PAYLOAD_TAG
#define AURA_PAYLOAD_TAG dev
#endif
#define AURA_PAYLOAD_STR_IMPL(value) #value
#define AURA_PAYLOAD_STR(value) AURA_PAYLOAD_STR_IMPL(value)

namespace {

const AuraHostApiV2* g_host = nullptr;
constexpr const char* kPayloadBuild = AURA_PAYLOAD_STR(AURA_PAYLOAD_TAG);

enum class Op { None, Status, Tabs, Click, Eval, Input };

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

struct PayloadLuaResult {
  int status = AURA_LUA_NOT_READY;
  uint32_t flags = 0;
  std::string text;
  std::string code;
  std::string detail;
};

bool CallHostLua(const std::string& source, DWORD timeout_ms, PayloadLuaResult* out) {
  *out = PayloadLuaResult{};
  if (!g_host || !g_host->run_lua || !g_host->free_result) {
    out->status = AURA_LUA_UNAVAILABLE;
    out->code = "host_api_unavailable";
    out->detail = "payload is not initialized";
    return false;
  }
  AuraHostResultV1 result{};
  const int dispatched = g_host->run_lua(
      g_host->context, source.data(), static_cast<uint32_t>(source.size()),
      timeout_ms, &result);
  out->status = result.status;
  out->flags = result.flags;
  if (result.text && result.text_len) out->text.assign(result.text, result.text_len);
  if (result.code && result.code_len) out->code.assign(result.code, result.code_len);
  if (result.detail && result.detail_len) out->detail.assign(result.detail, result.detail_len);
  g_host->free_result(g_host->context, &result);
  if (!dispatched) {
    if (out->status == AURA_LUA_OK) out->status = AURA_LUA_INTERNAL;
    if (out->code.empty()) out->code = "host_api_failed";
    if (out->detail.empty()) out->detail = "host did not produce a result";
  }
  return dispatched != 0;
}

std::string QueryFailure(const PayloadLuaResult& result) {
  switch (result.status) {
    case AURA_LUA_ERROR:
      return UnavailableQuery("lua_error", result.text);
    case AURA_LUA_UNAVAILABLE:
      return UnavailableQuery(result.code.empty() ? "lua_runtime_unavailable" : result.code,
                              result.detail);
    case AURA_LUA_TIMEOUT_NOT_STARTED:
    case AURA_LUA_TIMEOUT_RUNNING:
      return TimeoutQuery();
    case AURA_LUA_BUSY:
      return UnavailableQuery(result.code.empty() ? "bridge_busy" : result.code,
                              result.detail.empty() ? "previous Lua request is still active"
                                                    : result.detail);
    case AURA_LUA_NOT_READY:
      return UnavailableQuery(result.code.empty() ? "bridge_not_ready" : result.code,
                              result.detail.empty() ? "bridge synchronization is not initialized"
                                                    : result.detail);
    default:
      return UnavailableQuery(result.code.empty() ? "bridge_state_invalid" : result.code,
                              result.detail.empty() ? "unexpected bridge state" : result.detail);
  }
}

std::string ClickFailure(const PayloadLuaResult& result) {
  switch (result.status) {
    case AURA_LUA_ERROR:
      return UnavailableClick("lua_error", result.text, true);
    case AURA_LUA_UNAVAILABLE:
      return UnavailableClick(result.code.empty() ? "lua_runtime_unavailable" : result.code,
                              result.detail);
    case AURA_LUA_TIMEOUT_NOT_STARTED:
      return TimeoutClick(false);
    case AURA_LUA_TIMEOUT_RUNNING:
      return TimeoutClick(true);
    case AURA_LUA_BUSY:
      return UnavailableClick(result.code.empty() ? "bridge_busy" : result.code,
                              result.detail.empty() ? "previous Lua request is still active"
                                                    : result.detail,
                              true);
    case AURA_LUA_NOT_READY:
      return UnavailableClick(result.code.empty() ? "bridge_not_ready" : result.code,
                              result.detail.empty() ? "bridge synchronization is not initialized"
                                                    : result.detail);
    default:
      return UnavailableClick("bridge_busy",
                              result.detail.empty() ? "unexpected bridge state" : result.detail,
                              true);
  }
}

bool ParseHoldToken(const std::string& token, DWORD* value) {
  if (token.empty()) return false;
  for (const char ch : token) {
    if (ch < '0' || ch > '9') return false;
  }
  char* end = nullptr;
  const unsigned long parsed = std::strtoul(token.c_str(), &end, 10);
  if (end == token.c_str() || *end != '\0') return false;
  *value = static_cast<DWORD>(std::clamp<unsigned long>(parsed, 0UL, 10000UL));
  return true;
}

bool IsValidLogicKeyToken(const std::string& token) {
  if (token.empty() || token.size() > 128) return false;
  for (const char ch : token) {
    const bool alpha = (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z');
    const bool digit = ch >= '0' && ch <= '9';
    if (!alpha && !digit && ch != '_') return false;
  }
  return true;
}

std::string BuildLogicKeySource(const std::string& key_name, bool release) {
  std::string source = R"LUA(
local KEY_NAME = ")LUA";
  source += key_name;
  source += R"LUA("
local OVERRIDE = )LUA";
  source += release ? "true" : "false";
  source += R"LUA(
local function clean(s)
  if s == nil then return "-" end
  local t = tostring(s)
  t = t:gsub("[\t\r\n]+", " ")
  if t == "" then return "-" end
  return t
end
local key = tonumber(KEY_NAME)
if key == nil then
  local ok_enum, enum = pcall(function() return UE.ELogicKey end)
  if not ok_enum or enum == nil then
    return "E\tlogic_key_unavailable\tUE.ELogicKey is unavailable"
  end
  local ok_lookup, resolved = pcall(function() return enum[KEY_NAME] end)
  if not ok_lookup or resolved == nil then
    return "E\tunknown_logic_key\t" .. clean(KEY_NAME)
  end
  key = resolved
end
local sp = rawget(_G, "_SP")
if type(sp) ~= "table" then return "E\tinput_unavailable\tSP unavailable" end
local mm = rawget(sp, "ModuleManager")
if mm == nil then return "E\tinput_unavailable\tModuleManager unavailable" end
local oks, system = pcall(function() return mm:GetSubModule("InputSystem") end)
if not oks or system == nil then
  return "E\tinput_unavailable\tInputSystem unavailable"
end
local okm, method = pcall(function() return system.SimulateLogicKeyInput end)
if not okm or type(method) ~= "function" then
  return "E\tinput_unavailable\tSimulateLogicKeyInput unavailable"
end
local okt, trigger_enum = pcall(function() return UE.ESPInputTriggerType end)
if not okt or trigger_enum == nil then
  return "E\tinput_unavailable\tESPInputTriggerType is unavailable"
end
local trigger = trigger_enum.)LUA";
  source += release ? "Released" : "Pressed";
  source += R"LUA(
if trigger == nil then
  return "E\tinput_unavailable\tinput trigger is unavailable"
end
local ok, err = pcall(function()
  system:SimulateLogicKeyInput(key, 1, 1, OVERRIDE, trigger)
end)
if not ok then return "E\tlua_error\t" .. clean(err) end
return "K\tok\t" .. clean(KEY_NAME)
)LUA";
  return source;
}

struct KeyFailureInfo {
  std::string reason;
  std::string detail;
};

KeyFailureInfo DescribeKeyHostFailure(const PayloadLuaResult& result) {
  switch (result.status) {
    case AURA_LUA_ERROR:
      return {"lua_error", result.text};
    case AURA_LUA_UNAVAILABLE:
      return {result.code.empty() ? "lua_runtime_unavailable" : result.code, result.detail};
    case AURA_LUA_TIMEOUT_NOT_STARTED:
      return {"timeout",
              "The game Lua thread did not process the request before the deadline; no retry was sent."};
    case AURA_LUA_TIMEOUT_RUNNING:
      return {"timeout",
              "The game Lua thread claimed the request but did not complete before the deadline."};
    case AURA_LUA_BUSY:
      return {result.code.empty() ? "bridge_busy" : result.code,
              result.detail.empty() ? "previous Lua request is still active" : result.detail};
    case AURA_LUA_NOT_READY:
      return {result.code.empty() ? "bridge_not_ready" : result.code,
              result.detail.empty() ? "bridge synchronization is not initialized" : result.detail};
    default:
      return {result.code.empty() ? "bridge_state_invalid" : result.code,
              result.detail.empty() ? "unexpected bridge state" : result.detail};
  }
}

bool ParseLogicKeyScriptResult(const PayloadLuaResult& result, std::string* reason,
                               std::string* detail) {
  if (result.status != AURA_LUA_OK) {
    const KeyFailureInfo failure = DescribeKeyHostFailure(result);
    *reason = failure.reason;
    *detail = failure.detail;
    return false;
  }
  const std::vector<std::string> lines = SplitLines(result.text);
  if (lines.empty()) {
    *reason = "lua_result_invalid";
    *detail = "empty logic key response";
    return false;
  }
  const std::vector<std::string> fields = SplitTabs(lines.front());
  if (fields.size() >= 2 && fields[0] == "K" && fields[1] == "ok") return true;
  *reason = fields.size() >= 2 ? fields[1] : "lua_result_invalid";
  *detail = fields.size() >= 3 ? fields[2] : result.text;
  return false;
}

std::string LogicKeyResponseJson(const std::string& command, const std::string& key,
                                 bool ok, bool pressed, bool released, bool press_uncertain,
                                 DWORD hold_ms, ULONGLONG elapsed_ms,
                                 const std::string& reason, const std::string& detail) {
  std::string out = "{\"ok\":";
  out += ok ? "true" : "false";
  out += ",\"command\":" + JsonString(command);
  out += ",\"key\":" + JsonString(key);
  if (command == "key_click") {
    out += ",\"pressed\":";
    out += pressed ? "true" : "false";
    out += ",\"released\":";
    out += released ? "true" : "false";
    out += ",\"hold_ms\":" + std::to_string(hold_ms);
    if (press_uncertain) out += ",\"press_uncertain\":true";
  } else {
    out += ",\"released\":";
    out += released ? "true" : "false";
  }
  if (!ok) {
    out += ",\"reason\":" + JsonString(reason);
    out += ",\"detail\":" + JsonString(detail);
  }
  out += ",\"elapsed_ms\":" + std::to_string(elapsed_ms);
  out += "}";
  return out;
}

std::string HandleLogicKeyLine(const std::string& line) {
  std::istringstream tokens(line);
  std::string command;
  std::string key_name;
  std::string hold_token;
  std::string timeout_token;
  std::string extra;
  if (!(tokens >> command >> key_name)) {
    return UnavailableQuery("invalid_args", "logic key command expects <logic_key>");
  }
  if (!IsValidLogicKeyToken(key_name)) {
    return UnavailableQuery("invalid_args",
                            "logic_key must be an ELogicKey name containing letters, digits or underscores");
  }
  const bool release_command = command == "KEY_RELEASE";
  DWORD hold_ms = 60;
  DWORD timeout_ms = 1500;
  if (release_command) {
    if (tokens >> timeout_token) {
      if (!ParseTimeoutToken(timeout_token, &timeout_ms) || (tokens >> extra)) {
        return UnavailableQuery("invalid_args", "KEY_RELEASE expects <logic_key> [timeout_ms]");
      }
    }
    const ULONGLONG started = GetTickCount64();
    PayloadLuaResult result;
    std::string reason;
    std::string detail;
    CallHostLua(BuildLogicKeySource(key_name, true), timeout_ms, &result);
    const bool released = ParseLogicKeyScriptResult(result, &reason, &detail);
    return LogicKeyResponseJson("key_release", key_name, released, false, released, false, 0,
                                GetTickCount64() - started,
                                released ? "" : reason, released ? "" : detail);
  }
  if (tokens >> hold_token) {
    if (!ParseHoldToken(hold_token, &hold_ms)) {
      return UnavailableQuery("invalid_args",
                              "KEY_CLICK expects <logic_key> [hold_ms] [timeout_ms]");
    }
    if (tokens >> timeout_token) {
      if (!ParseTimeoutToken(timeout_token, &timeout_ms) || (tokens >> extra)) {
        return UnavailableQuery("invalid_args",
                                "KEY_CLICK expects <logic_key> [hold_ms] [timeout_ms]");
      }
    }
  }
  const ULONGLONG started = GetTickCount64();
  PayloadLuaResult press;
  CallHostLua(BuildLogicKeySource(key_name, false), timeout_ms, &press);
  std::string reason;
  std::string detail;
  bool pressed = false;
  bool press_uncertain = false;
  if (press.status == AURA_LUA_OK) {
    if (!ParseLogicKeyScriptResult(press, &reason, &detail)) {
      return LogicKeyResponseJson("key_click", key_name, false, false, false, false, hold_ms,
                                  GetTickCount64() - started, reason, detail);
    }
    pressed = true;
  } else if (press.status == AURA_LUA_TIMEOUT_RUNNING) {
    press_uncertain = true;
  } else {
    const KeyFailureInfo failure = DescribeKeyHostFailure(press);
    return LogicKeyResponseJson("key_click", key_name, false, false, false, false, hold_ms,
                                GetTickCount64() - started, failure.reason, failure.detail);
  }
  if (hold_ms > 0) Sleep(hold_ms);
  PayloadLuaResult release;
  CallHostLua(BuildLogicKeySource(key_name, true), timeout_ms, &release);
  std::string release_reason;
  std::string release_detail;
  bool released = ParseLogicKeyScriptResult(release, &release_reason, &release_detail);
  if (!released) {
    PayloadLuaResult retry;
    CallHostLua(BuildLogicKeySource(key_name, true), timeout_ms, &retry);
    std::string retry_reason;
    std::string retry_detail;
    if (ParseLogicKeyScriptResult(retry, &retry_reason, &retry_detail)) {
      released = true;
    } else {
      release_reason = retry_reason;
      release_detail = retry_detail;
    }
  }
  if (press_uncertain) {
    std::string uncertain_detail = "Press completion is uncertain; ";
    if (released) {
      uncertain_detail += "release was sent.";
    } else {
      uncertain_detail += "release failed: " + release_reason + " " + release_detail;
    }
    return LogicKeyResponseJson("key_click", key_name, false, false, released, true, hold_ms,
                                GetTickCount64() - started, "timeout", uncertain_detail);
  }
  if (!released) {
    return LogicKeyResponseJson("key_click", key_name, false, pressed, false, false, hold_ms,
                                GetTickCount64() - started, release_reason, release_detail);
  }
  return LogicKeyResponseJson("key_click", key_name, true, pressed, true, false, hold_ms,
                              GetTickCount64() - started, "", "");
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
    const ULONGLONG started = GetTickCount64();
    PayloadLuaResult result;
    CallHostLua(source, timeout_ms, &result);
    const std::string response = result.status == AURA_LUA_OK ? InputResponse(result.text)
                                                              : QueryFailure(result);
    return AddElapsedMs(response, GetTickCount64() - started);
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
    const ULONGLONG started = GetTickCount64();
    PayloadLuaResult result;
    CallHostLua(source, timeout_ms, &result);
    const std::string response = result.status == AURA_LUA_OK ? InputResponse(result.text)
                                                              : QueryFailure(result);
    return AddElapsedMs(response, GetTickCount64() - started);
  }
  return UnavailableQuery("invalid_args", "unsupported input command");
}

std::string HandlePayloadLine(const std::string& line) {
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
    if (input_command == "KEY_CLICK" || input_command == "KEY_RELEASE") {
      return HandleLogicKeyLine(line);
    }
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
    const DWORD eval_timeout = std::clamp<DWORD>(static_cast<DWORD>(parsed), 100, 30000);
    PayloadLuaResult result;
    CallHostLua(source, eval_timeout, &result);
    return result.status == AURA_LUA_OK ? EvalResponse(result.text) : QueryFailure(result);
  }
  if (std::sscanf(line.c_str(), "C %d %lu %c", &index, &timeout_ms, &extra) == 2) {
    timeout_ms = std::clamp<DWORD>(timeout_ms, 100, 30000);
    const std::string source = BuildLuaSource(Op::Click, index);
    PayloadLuaResult result;
    CallHostLua(source, timeout_ms, &result);
    return result.status == AURA_LUA_OK ? ClickResponse(result.text) : ClickFailure(result);
  }
  if (std::sscanf(line.c_str(), "%31s %lu %c", request, &timeout_ms, &extra) == 2) {
    timeout_ms = std::clamp<DWORD>(timeout_ms, 100, 30000);
    Op op = Op::None;
    if (std::strcmp(request, "Q") == 0) op = Op::Status;
    else if (std::strcmp(request, "T") == 0) op = Op::Tabs;
    else return UnavailableQuery("protocol_error", "unknown request opcode");
    const std::string source = BuildLuaSource(op, 0);
    PayloadLuaResult result;
    CallHostLua(source, timeout_ms, &result);
    return result.status == AURA_LUA_OK ? QueryResponse(result.text) : QueryFailure(result);
  }
  return UnavailableQuery("protocol_error", "unsupported request syntax");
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
  info->id = "silver_city";
  info->version = "1";
  info->build = kPayloadBuild;
  info->capabilities = AURA_PAYLOAD_CAP_EVAL | AURA_PAYLOAD_CAP_INPUT;
  return 0;
}

extern "C" __declspec(dllexport) int __cdecl aura_payload_handle(
    const char* request, uint32_t request_len, char** response, uint32_t* response_len) {
  if (!request || !response || !response_len) return 0;
  *response = nullptr;
  *response_len = 0;
  try {
    const std::string line(request, request_len);
    const std::string text = HandlePayloadLine(line);
    char* buffer = static_cast<char*>(std::malloc(text.size() + 1));
    if (!buffer) return 0;
    std::memcpy(buffer, text.data(), text.size());
    buffer[text.size()] = '\0';
    *response = buffer;
    *response_len = static_cast<uint32_t>(text.size());
    return 1;
  } catch (...) {
    return 0;
  }
}

extern "C" __declspec(dllexport) void __cdecl aura_payload_free_response(char* response) {
  std::free(response);
}
