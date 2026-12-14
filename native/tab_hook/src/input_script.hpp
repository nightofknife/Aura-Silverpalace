#pragma once

// Raw input call template. The C++ side replaces ACTION, FIRST, SECOND and
// OVERRIDE. The block executes inside the target Lua state on the game thread.
inline constexpr const char* kInputLuaTemplate = R"LUA(
local ACTION = "__ATB_INPUT_ACTION__"
local FIRST = __ATB_INPUT_FIRST__
local SECOND = __ATB_INPUT_SECOND__
local OVERRIDE = __ATB_INPUT_OVERRIDE__

local function clean(s)
  if s == nil then return "unknown" end
  local t = tostring(s)
  t = t:gsub("[\t\r\n]+", " ")
  if t == "" then return "unknown" end
  return t
end

local function fail(code, detail)
  return "I\terror\t" .. clean(code) .. "\t" .. clean(detail)
end

local sp = rawget(_G, "_SP")
if type(sp) ~= "table" then
  return fail("input_unavailable", "SP unavailable")
end
local okmm, mm = pcall(function() return sp.ModuleManager end)
if not okmm or mm == nil then
  return fail("input_unavailable", "ModuleManager unavailable")
end
local ok, system = pcall(function() return mm:GetSubModule("InputSystem") end)
if not ok or system == nil then
  return fail("input_unavailable", ok and "InputSystem submodule unavailable" or system)
end

local function has_method(name)
  local okm, value = pcall(function() return system[name] end)
  return okm and type(value) == "function"
end

if ACTION == "look" then
  if not has_method("SimulateLookInput") then
    return fail("input_unavailable", "SimulateLookInput unavailable")
  end
  local okc, err = pcall(function() system:SimulateLookInput(FIRST, SECOND, OVERRIDE) end)
  if not okc then return fail("lua_error", err) end
  return "I\tok\tlook\t" .. string.format("%.9g", FIRST) .. "\t"
    .. string.format("%.9g", SECOND) .. "\t" .. (OVERRIDE and "1" or "0")
elseif ACTION == "move" then
  if not has_method("SimulateMoveInput") then
    return fail("input_unavailable", "SimulateMoveInput unavailable")
  end
  local okc, err = pcall(function() system:SimulateMoveInput(FIRST, SECOND, OVERRIDE) end)
  if not okc then return fail("lua_error", err) end
  return "I\tok\tmove\t" .. string.format("%.9g", FIRST) .. "\t"
    .. string.format("%.9g", SECOND) .. "\t" .. (OVERRIDE and "1" or "0")
elseif ACTION == "clear" then
  if not has_method("SimulateLookInput") then
    return fail("input_unavailable", "SimulateLookInput unavailable")
  end
  if not has_method("SimulateMoveInput") then
    return fail("input_unavailable", "SimulateMoveInput unavailable")
  end
  local okl, errl = pcall(function() system:SimulateLookInput(0, 0, OVERRIDE) end)
  if not okl then return fail("lua_error", errl) end
  local okm, errm = pcall(function() system:SimulateMoveInput(0, 0, OVERRIDE) end)
  if not okm then return fail("lua_error", errm) end
  return "I\tok\tclear\t" .. (OVERRIDE and "1" or "0")
end
return fail("input_unavailable", "unsupported input action")
)LUA";
