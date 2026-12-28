"""Fixed observations of the game's own selection caches, appended to the pose read.

Read the caches after the game's update. Do not drain the pending event queues,
refresh selection, change focus, or run any action callbacks. No configurable Lua.
"""

# Uses the existing pose probe's sp, mm and lines. Produce a single, bounded record
# of scalar values. Never return game objects, labels, or arbitrary error text.
INTERACTION_LUA = r'''
do
  local function observe_interaction()
    local parts = {"I", "1"}
    local function put(name, v)
      local s = "-"
      if type(v) == "boolean" then
        s = v and "t" or "f"
      elseif v ~= nil then
        if type(v) == "string" and #v <= 20 and v:match("^%-?%d+$") then
          s = v
        elseif type(v) == "number" and math.type(v) == "integer" then
          s = tostring(v)
        elseif type(v) == "number" and math.abs(v) < 9007199254740992 and v%1 == 0 then
          s = string.format("%.0f", v)
        else
          s = "?"
        end
      end
      parts[#parts+1] = name.."="..s
    end
    local function sub(name)
      return get(function() return mm:GetSubModule(name) end)
    end
    local function system(mod, name)
      return get(function() return mod.SubSystems[name] end)
          or get(function() return mod:GetSubModuleSystem(name) end)
    end
    local io = sub("InteractingObjectSubModule")
    local menu = system(io, "UIActionSystem")
    local alt = system(io, "UIHookAction")
    local sm = sub("SpecialMove")
    local mgr = system(sm, "SpecialMove_Manager")
    local hook = system(sub("CommonUISubModule"), "SpecialMove")
    local normal = get(function()
      local state = sp.WorldStateSystem:GetCurrentWorldState()
      local want = UE.EWorldState.EWS_Normal
      if state ~= nil and want ~= nil then return state == want end
    end)
    put("normal", normal)
    put("blocked", get(function() return alt.bSpecialMoveBlocked end))
    put("hidden", get(function() return mgr.bSpecialMoveInteractingHidden end))
    local current = get(function() return sm:GetCurrentHookID() end)
    put("current", current)
    local good = get(function() return hook.CurValidHookList end)
    local states = get(function() return hook.HookStateTable end)
    local complete = type(good) == "table" and type(states) == "table" and hook.SpecialMoveManager ~= nil
    put("cache", complete)
    put("tick", get(function() return hook.bCoreTick end))
    put("busy", get(function() return hook.bOnSpecialMove end))
    put("has", get(function() return hook.bHasValidHook end))
    local point, ui = current, nil
    local is_up, is_down = false, false
    if complete then
      local count, unique = 0, nil
      for key, value in next, good do
        count = count + 1
        unique = key
        if count >= 2 then break end
      end
      put("count", count)
      if count == 1 then put("unique", unique) end
      if count == 1 then point = unique
      elseif not tonumber(point) or tonumber(point) <= 0 then point = nil end
      if point then
        put("listed", good[point] ~= nil and good[point] ~= false)
        put("state", states[point])
        local nav = sub("NavigationSubModule")
        local info = get(function()
          local kind = sp.DataManager.DataEnumTypeConfig.NavType.HookPoint
          return nav:GetNavPointInfo(kind, point)
        end)
        ui = get(function() return info.CustomData.UIType end)
        put("ui_type", ui)
        local location = get(function() return info.WorldLocation end)
        if location then
          put("x", get(function() return math.floor(location.X + 0.5) end))
          put("y", get(function() return math.floor(location.Y + 0.5) end))
          put("z", get(function() return math.floor(location.Z + 0.5) end))
          put("x1000", get(function() return math.floor(location.X * 1000 + 0.5) end))
          put("y1000", get(function() return math.floor(location.Y * 1000 + 0.5) end))
        end
        if ui ~= nil then
          local types = UE.ESPSpecialMoveUIType
          is_up = ui == types.SMUI_RapidAscent
          is_down = ui == types.SMUI_RapidDescent
          put("ascent", is_up)
          put("descent", is_down)
          put("spline", ui == types.SMUI_SplineHook)
        end
      end
    end
    local selected = get(function() return menu.NowSelectedInstanceID end)
    local rows = get(function() return menu.ShowDataList end)
    local menu_ready = type(rows) == "table" and type(menu.HandleMap) == "table"
                   and type(menu.UIActionTable) == "table"
    put("menu", menu_ready)
    put("instance", selected)
    if menu_ready and selected ~= nil then
      local hits, visited, row, data = 0, 0, nil, nil
      for index, entry in next, rows do
        visited = visited + 1
        if visited > 32 then hits = -1 break end
        if entry.InstanceID == selected then
          hits = hits + 1
          row = entry
          local handle = row.HandleID
          if menu.HandleMap[handle] == index then
            data = get(function() return menu.UIActionTable[selected][handle] end)
          end
        end
      end
      put("rows", hits)
      if hits == 1 then
        local out = get(function() return menu.SubModuleConfig.ShowState.OutStart end)
        put("leaving", row.NeedRemove == true or (out ~= nil and row.State == out))
        put("shown", row.State ~= nil and out ~= nil and row.State ~= out)
        put("bound", data ~= nil and data.InstanceID == selected and not not data.callback
                     and not not data.luaobject and data.ActionID == row.HandleID)
      end
    end
    local objects = get(function() return mgr.InteractingObjects end)
    if type(objects) == "table" and (is_up or is_down or selected) then
      local ev = UE.ESPSpecialMoveInteractingEvent
      local valid = is_up and ev.LogicEvent_RapidAscentValid or is_down and ev.LogicEvent_RapidDescentValid
      local n, hits, entry = 0, 0, nil
      for _, item in next, objects do
        n = n + 1
        if n > 64 then hits = -1 break end
        local matches = valid and item.LogicEvent == valid
        if not valid and selected ~= nil then
          matches = get(function() return item.ObjectHandle.InteractingObjectInstanceID end) == selected
        end
        if matches then
          hits = hits + 1
          entry = item
          if hits > 1 then break end
        end
      end
      put("matches", hits)
      if hits == 1 then
        put("setup", entry.SetupID)
        put("template", entry.InteractingObjectID)
        put("runtime", get(function() return entry.ObjectHandle.InteractingObjectInstanceID end))
        put("created", entry.IsCreated)
        put("event", entry.LogicEvent)
        if entry.LogicEvent ~= nil then
          put("up_event", entry.LogicEvent == ev.LogicEvent_RapidAscentValid)
          put("down_event", entry.LogicEvent == ev.LogicEvent_RapidDescentValid)
        end
      end
    end
    parts[#parts+1] = "end"
    return table.concat(parts, "\t")
  end
  local ok, line = pcall(observe_interaction)
  lines[#lines+1] = ok and line or "I\terror"
end
'''
