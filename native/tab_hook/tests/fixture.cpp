// Independent Lua 5.4 fixture used to exercise aura_tab_bridge without the game.
// It exports the four Lua API functions the bridge resolves, and runs a small
// two-tab controller with a settable missing entry and a pausable Lua tick.
#include <windows.h>

#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>

extern "C" {
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"
}

namespace {

constexpr const char* kFixtureLua = R"LUA(
local state_path = FIXTURE_STATE_PATH
local paused = false
local invocation_count = 0
local tick_count = 0
local controller
local list
local input_system = {}
local input_look_calls = 0
local input_move_calls = 0
local input_last_pitch = "none"
local input_last_yaw = "none"
local input_last_look_override = "none"
local input_last_right = "none"
local input_last_forward = "none"
local input_last_move_override = "none"
local input_logic_key_calls = 0
local input_logic_key_log = ""
UE = {
  ELogicKey = {
    LK_Key_Q = 501,
    LK_Key_E = 502,
    LK_Key_LeftShift = 503,
    LK_Key_Mouse0 = 504,
    LK_Key_Mouse1 = 505,
    LK_Key_1 = 506,
    LK_Key_PageDown = 507,
  },
  ESPInputTriggerType = { Pressed = 1, Released = 2 },
}

local function write_state()
  local file = io.open(state_path, "w")
  if not file then return end
  file:write("selected=" .. tostring(controller.TabSelectIndex) .. "\n")
  file:write("invocations=" .. tostring(invocation_count) .. "\n")
  file:write("paused=" .. tostring(paused) .. "\n")
  file:write("missing2=" .. tostring(list.items[2] == nil) .. "\n")
  file:write("ticks=" .. tostring(tick_count) .. "\n")
  file:write("input_look_calls=" .. tostring(input_look_calls) .. "\n")
  file:write("input_move_calls=" .. tostring(input_move_calls) .. "\n")
  file:write("input_last_pitch=" .. tostring(input_last_pitch) .. "\n")
  file:write("input_last_yaw=" .. tostring(input_last_yaw) .. "\n")
  file:write("input_last_look_override=" .. tostring(input_last_look_override) .. "\n")
  file:write("input_last_right=" .. tostring(input_last_right) .. "\n")
  file:write("input_last_forward=" .. tostring(input_last_forward) .. "\n")
  file:write("input_last_move_override=" .. tostring(input_last_move_override) .. "\n")
  file:write("input_logic_key_calls=" .. tostring(input_logic_key_calls) .. "\n")
  file:write("input_logic_key_log=" .. tostring(input_logic_key_log) .. "\n")
  file:close()
end

local function new_item(owner, index)
  return {
    IsVisible = function(self) return true end,
    OnClicked = {
      Broadcast = function(self) owner.TabSelectIndex = index end,
    },
  }
end

list = { items = {} }
function list:GetListItems() return self.items end
function list:GetEntryWidgetFromItem(index) return self.items[index + 1] end
function list:BP_ScrollItemIntoView(index) self.last_scrolled = index end
function list:BP_SetSelectedItem(index) self.last_selected = index end

local widget_bp = { UniFallView_TopTab = list }
function widget_bp:IsVisible() return true end

controller = {
  bIsShow = true,
  TabSelectIndex = 1,
  IconPathList = { "guide", "daily" },
  WidgetBP = widget_bp,
}
list.items[1] = new_item(controller, 1)
list.items[2] = new_item(controller, 2)

function controller:SimulateClickTab(index)
  invocation_count = invocation_count + 1
  local view = self.WidgetBP and self.WidgetBP.UniFallView_TopTab
  if not view then return end
  view:BP_ScrollItemIntoView(index - 1)
  local widget = view:GetEntryWidgetFromItem(index - 1)
  if widget then widget.OnClicked:Broadcast() end
end

local view_model = {}
function view_model:GetWidgetLuaObject(name)
  if name == "UMG_DetectiveGuideUI_MainPanel_V2" and controller.bIsShow then
    return controller
  end
  return nil
end
local submodule = { ViewModel = view_model }
local role_manager = {}
function role_manager:GetCharacterLocation() return 1001.5, 2002.25, 30.125 end
function role_manager:GetCurrentCharacterFeetLocation() return 1001.5, 2002.25, -65.875 end
function role_manager:GetCharacterRotation() return 0, 90, 0 end
function role_manager:GetCharacterDirection() return 0, 1, 0 end
function role_manager:GetCameraLocationRotation() return 900, 1900, 320, 5, 90.5, 0 end

function input_system:SimulateLookInput(pitch, yaw, override)
  input_look_calls = input_look_calls + 1
  input_last_pitch = pitch
  input_last_yaw = yaw
  input_last_look_override = override
  write_state()
end

function input_system:SimulateMoveInput(right, forward, override)
  input_move_calls = input_move_calls + 1
  input_last_right = right
  input_last_forward = forward
  input_last_move_override = override
  write_state()
end

function input_system:SimulateLogicKeyInput(key, x, y, override, trigger)
  input_logic_key_calls = input_logic_key_calls + 1
  input_logic_key_log = input_logic_key_log .. tostring(key) .. ":" .. tostring(x) .. ":" ..
    tostring(y) .. ":" .. tostring(override) .. ":" .. tostring(trigger) .. ";"
  write_state()
end

local manager = {}
function manager:GetSubModule(name)
  if name == "DetectiveGuide" then return submodule end
  if name == "RoleManager" then return role_manager end
  if name == "InputSystem" then return input_system end
  return nil
end
_SP = { ModuleManager = manager }

fixture = {}
function fixture:set_paused(value)
  paused = value
  write_state()
end
function fixture:set_missing2(value)
  if value then
    list.items[2] = nil
  elseif list.items[2] == nil then
    list.items[2] = new_item(controller, 2)
  end
  write_state()
end
function fixture:tick()
  tick_count = tick_count + 1
  write_state()
end
write_state()
)LUA";

std::string Trim(std::string text) {
  while (!text.empty() && (text.back() == '\n' || text.back() == '\r' ||
                           text.back() == ' ' || text.back() == '\t')) {
    text.pop_back();
  }
  size_t start = 0;
  while (start < text.size() && (text[start] == ' ' || text[start] == '\t')) ++start;
  return text.substr(start);
}

std::string ReadText(const std::filesystem::path& path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) return {};
  std::string text((std::istreambuf_iterator<char>(input)),
                   std::istreambuf_iterator<char>());
  return Trim(text);
}

std::string Utf8(const std::filesystem::path& path) {
  const std::wstring wide = path.wstring();
  if (wide.empty()) return {};
  const int needed = WideCharToMultiByte(CP_UTF8, 0, wide.c_str(),
                                         static_cast<int>(wide.size()), nullptr, 0,
                                         nullptr, nullptr);
  std::string out(static_cast<size_t>(needed), '\0');
  WideCharToMultiByte(CP_UTF8, 0, wide.c_str(), static_cast<int>(wide.size()), out.data(),
                      needed, nullptr, nullptr);
  return out;
}

bool RunLua(lua_State* state, const char* code) {
  if (luaL_loadstring(state, code) != LUA_OK) {
    std::fprintf(stderr, "fixture load failed: %s\n", lua_tostring(state, -1));
    lua_pop(state, 1);
    return false;
  }
  if (lua_pcallk(state, 0, 0, 0, 0, nullptr) != LUA_OK) {
    std::fprintf(stderr, "fixture pcall failed: %s\n", lua_tostring(state, -1));
    lua_pop(state, 1);
    return false;
  }
  return true;
}

}  // namespace

int wmain(int argc, wchar_t** argv) {
  if (argc < 3) {
    std::fwprintf(stderr, L"usage: fixture STATE_PATH CONTROL_PATH\n");
    return 2;
  }
  const std::filesystem::path state_path = argv[1];
  const std::filesystem::path control_path = argv[2];
  const std::string state_utf8 = Utf8(state_path);

  lua_State* state = luaL_newstate();
  if (!state) return 3;
  luaL_openlibs(state);
  lua_pushlstring(state, state_utf8.data(), state_utf8.size());
  lua_setglobal(state, "FIXTURE_STATE_PATH");
  if (luaL_loadstring(state, kFixtureLua) != LUA_OK) {
    std::fprintf(stderr, "fixture script load failed: %s\n", lua_tostring(state, -1));
    lua_close(state);
    return 4;
  }
  if (lua_pcallk(state, 0, 0, 0, 0, nullptr) != LUA_OK) {
    std::fprintf(stderr, "fixture script failed: %s\n", lua_tostring(state, -1));
    lua_close(state);
    return 5;
  }

  std::string last_control;
  bool paused = false;
  for (;;) {
    const std::string control = ReadText(control_path);
    if (control != last_control) {
      if (control == "pause") {
        RunLua(state, "fixture:set_paused(true)");
        paused = true;
      } else if (control == "resume") {
        paused = false;
        RunLua(state, "fixture:set_paused(false)");
      } else if (control == "missing 2") {
        RunLua(state, "fixture:set_missing2(true)");
      } else if (control == "present 2") {
        RunLua(state, "fixture:set_missing2(false)");
      } else if (control == "quit") {
        break;
      }
      last_control = control;
    }
    if (!paused) RunLua(state, "fixture:tick()");
    Sleep(20);
  }
  lua_close(state);
  return 0;
}
