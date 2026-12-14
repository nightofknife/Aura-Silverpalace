#pragma once

// 此模板只在目标进程的 Lua 5.4 状态内执行。C++ 侧只替换 COMMAND 与 INDEX。
// 返回的是制表符分隔的纯文本；JSON 在进程内由 C++ 生成。
inline constexpr const char* kLuaTemplate = R"LUA(
local COMMAND = "__ATB_COMMAND__"
local INDEX = __ATB_INDEX__

local function is_int(v)
  return type(v) == "number" and v == math.floor(v)
end

local function numstr(v)
  if is_int(v) then return string.format("%d", v) end
  return "-"
end

local function clean(s)
  if s == nil then return "-" end
  local t = tostring(s)
  t = t:gsub("[\t\r\n]+", " ")
  if t == "" then return "-" end
  return t
end

local function get_guide()
  local sp = rawget(_G, "_SP")
  if type(sp) ~= "table" then return nil, nil, "guide_not_loaded" end
  local mm = rawget(sp, "ModuleManager")
  if mm == nil then return nil, nil, "guide_not_loaded" end
  local ok, sm = pcall(function() return mm:GetSubModule("DetectiveGuide") end)
  if not ok or sm == nil then return nil, nil, "guide_not_loaded" end
  local okv, vm = pcall(function() return sm.ViewModel end)
  if not okv or vm == nil then return nil, nil, "guide_viewmodel_missing" end
  local okn, ctl = pcall(function() return vm:GetWidgetLuaObject("UMG_DetectiveGuideUI_MainPanel_V2") end)
  if not okn or ctl == nil then return nil, nil, "guide_controller_missing" end
  local okb, bp = pcall(function() return ctl.WidgetBP end)
  if not okb or bp == nil then return ctl, nil, "guide_widget_missing" end
  local okl, list = pcall(function() return bp.UniFallView_TopTab end)
  if not okl or list == nil then return ctl, nil, "guide_list_missing" end
  local okhide, show = pcall(function() return ctl.bIsShow end)
  if okhide and show == false then return ctl, list, "guide_hidden" end
  local okvis, visible = pcall(function() return bp:IsVisible() end)
  if okvis and visible == false then return ctl, list, "guide_hidden" end
  return ctl, list, nil
end

local function tab_count(ctl, list)
  local n = 0
  local ok, items = pcall(function() return ctl.IconPathList end)
  if ok and type(items) == "table" then n = #items end
  if n <= 0 then
    local ok2, list_items = pcall(function() return list:GetListItems() end)
    if ok2 and type(list_items) == "table" then n = #list_items end
  end
  return n
end

local function selected_index(ctl)
  local ok, value = pcall(function() return ctl.TabSelectIndex end)
  if ok and is_int(value) and value >= 1 then return value end
  return nil
end

local function query(include_tabs)
  local ctl, list, reason = get_guide()
  if reason ~= nil then
    return "M\t0\t" .. reason .. "\t-\t-\n"
  end
  local count = tab_count(ctl, list)
  local selected = selected_index(ctl)
  if count <= 0 then
    return "M\t0\ttab_list_unavailable\t-\t" .. numstr(selected) .. "\n"
  end
  if selected == nil then
    return "M\t0\tselection_unreadable\t" .. numstr(count) .. "\t-\n"
  end
  local out = "M\t1\t-\t" .. numstr(count) .. "\t" .. numstr(selected) .. "\n"
  if include_tabs then
    for index = 1, count do
      local okw, widget = pcall(function() return list:GetEntryWidgetFromItem(index - 1) end)
      local present = okw and widget ~= nil
      local visible = "0"
      if present then
        local okv, value = pcall(function() return widget:IsVisible() end)
        if okv then visible = value and "1" or "0" else visible = "?" end
      end
      out = out .. "I\t" .. index .. "\t" .. (index == selected and "1" or "0") .. "\t"
        .. (present and "1" or "0") .. "\t" .. visible .. "\n"
    end
  end
  return out
end

local function click(index)
  local ctl, list, reason = get_guide()
  if reason ~= nil then
    return "C\t" .. reason .. "\t-\t-\t0\t-\n"
  end
  local count = tab_count(ctl, list)
  local before = selected_index(ctl)
  if count <= 0 then
    return "C\ttab_list_unavailable\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t-\n"
  end
  if before == nil then
    return "C\tselection_unreadable\t-\t-\t0\t-\n"
  end
  if not is_int(index) or index < 1 or index > count then
    return "C\tout_of_range\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t-\n"
  end
  if index == before then
    return "C\tsame_item\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t-\n"
  end
  local okw, widget = pcall(function() return list:GetEntryWidgetFromItem(index - 1) end)
  if not okw then
    return "C\tentry_lookup_failed\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t" .. clean(widget) .. "\n"
  end
  if widget == nil then
    return "C\tentry_missing\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t-\n"
  end
  local okv, visible = pcall(function() return widget:IsVisible() end)
  if okv and visible == false then
    return "C\tentry_hidden\t" .. numstr(before) .. "\t" .. numstr(before) .. "\t0\t-\n"
  end
  local okcall, callerr = pcall(function() ctl:SimulateClickTab(index) end)
  local after = selected_index(ctl)
  if not okcall then
    return "C\tinvoke_error\t" .. numstr(before) .. "\t" .. numstr(after) .. "\t1\t" .. clean(callerr) .. "\n"
  end
  return "C\tok\t" .. numstr(before) .. "\t" .. numstr(after) .. "\t1\t-\n"
end

if COMMAND == "status" then
  return query(false)
elseif COMMAND == "tabs" then
  return query(true)
elseif COMMAND == "click" then
  return click(INDEX)
end
return "E\tbad_command\t-\t-\t0\t-\n"
)LUA";
