local sp = rawget(_G, "_SP")
if type(sp) ~= "table" then return '{"ok":false,"error":"_SP_missing"}' end
local mm = rawget(sp, "ModuleManager")
local targets = {}
local function add(label, obj)
  if obj == nil then return end
  for _, t in ipairs(targets) do if rawequal(t.obj, obj) then return end end
  targets[#targets + 1] = {label = label, obj = obj}
end
local function first_sub(name, method)
  if mm == nil then return nil end
  local ok, value = pcall(function() return mm[method](mm, name) end)
  if ok and value ~= nil then return value end
  return nil
end
add("RoleManager", first_sub("RoleManager", "GetSubModule"))
add("RoleManager.other", first_sub("RoleManager", "GetOtherSubModule"))
local function add_field(label, obj, field)
  if obj == nil then return end
  local ok, value = pcall(function() return obj[field] end)
  if ok and value ~= nil then add(label .. "." .. field, value) end
end
if #targets == 0 then return '{"ok":false,"error":"role_manager_missing"}' end
for _, t in ipairs(targets) do
  add_field(t.label, t.obj, "RoleManagerSystem")
  add_field(t.label, t.obj, "RoleManager")
end
add_field("_SP", sp, "RoleManagerSystem")
add_field("_SP", sp, "RoleManager")
local methods = {
  "GetCharacterLocation",
  "GetCurrentCharacterLocation",
  "GetCurrentCharacterFeetLocation",
  "GetCharacterRotation",
  "GetCharacterDirection",
  "GetCameraLocationRotation",
  "GetCameraLocation",
  "GetCurrentCharacterTransform",
}
local function esc(s)
  s = tostring(s)
  s = s:gsub("\\", "\\\\")
  s = s:gsub('"', '\\"')
  s = s:gsub("[\r\n\t]", " ")
  return s
end
local function json_value(v)
  local ty = type(v)
  if ty == "number" then
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    return string.format("%.6f", v)
  elseif ty == "boolean" then
    return v and "true" or "false"
  elseif ty == "nil" then
    return "null"
  else
    return '"' .. esc(ty .. ":" .. tostring(v)) .. '"'
  end
end
local found = {}
local parts = {}
for _, t in ipairs(targets) do
  for _, name in ipairs(methods) do
    local okf, f = pcall(function() return t.obj[name] end)
    if okf and type(f) == "function" then
      local packed = table.pack(pcall(f, t.obj))
      if packed[1] == false then packed = table.pack(pcall(f)) end
      found[#found + 1] = '"' .. esc(t.label .. "." .. name) .. '"'
      local okcall = packed[1] == true
      local values = {}
      local err = "null"
      if okcall then
        for i = 2, packed.n do values[#values + 1] = json_value(packed[i]) end
      else
        err = '"' .. esc(tostring(packed[2])) .. '"'
      end
      parts[#parts + 1] = '{"target":"' .. esc(t.label) .. '","name":"' .. esc(name) ..
        '","ok":' .. (okcall and "true" or "false") .. ',"count":' .. tostring(packed.n - 1) ..
        ',"values":[' .. table.concat(values, ",") .. '],"error":' .. err .. '}'
    end
  end
end
return '{"ok":true,"targets":[' .. table.concat(found, ",") .. '],"results":[' ..
  table.concat(parts, ",") .. ']}'
