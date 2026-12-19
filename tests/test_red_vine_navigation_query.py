"""Settlement and navigation event guards, executing only on fake Lua widgets."""
import pytest

from plans.silver_city.src.services.red_vine import navigation_query as nav


# 10520 settlement, observed before and after skipping 26 offers at five each.
# All actions below run in an isolated Lua VM. No production bridge is opened.
_SETTLEMENT = """
stamina=209
g.GetCurrentRoundID=function() return 10520 end
g.GetTotalScore=function() return 148648 end
local intel={GetCurrentStamina=function() return stamina end}
_SP.ModuleManager.GetSubModule=function(_,key)
 if key=='IntelCenter' then return intel end
 if key=='Balatro' then return b end
end
panel.kind='UMG_IntelCenter_CompleteSettlement_V2_C'
panel.name=panel.kind..'_42'
node('Text_Title',panel).text='竞秘成功'
node('Text_Close',node('ClosePrompt',panel)).text='点击空白处继续'
local close=node('Btn_Close',panel,'Button')
close.vis=0
close.OnClicked={Broadcast=function() last='Btn_Close' end}
control('Btn_Dark_1','跳过')
control('Btn_Dark_2','重新挑战')
control('Btn_Currency_Light','领取奖励')
local refresh=node('CliamReward_Refresh',panel)
node('Text_Count_Complete',refresh)
local reduce=node('Btn_ClickArea',node('Btn_Reduce',refresh),'Button')
reduce.vis=0
reduce.OnClicked={Broadcast=function() last='Btn_Reduce' end}
node('Text_Cost',node('CurrencyCost',panel))
function quantity(num,max,cost)
 refresh.Text_Count_Complete.text=num..'/'..max
 panel.CurrencyCost.Text_Cost.text='消耗：<img id="Icon_Stamina_IntelCenter"/><S_White20>'..cost..'</>'
end
function page(phase)
 panel.Btn_Dark_1.vis=phase=='summary' and 1 or 4
 panel.Btn_Dark_1.Text_Info.text=phase=='exit' and '退出' or '跳过'
 panel.Btn_Dark_2.vis=phase=='exit' and 4 or 1
 panel.Btn_Currency_Light.vis=phase=='offer' and 4 or 1
 panel.CurrencyCost.vis=panel.Btn_Currency_Light.vis
 refresh.vis=panel.Btn_Currency_Light.vis
 panel.ClosePrompt.vis=phase=='summary' and 4 or 1
end
function high_popup()
 local high=node('CanvasPanel_LayerHigh',root)
 high.Slot.GetZOrder=function() return 15 end
 local popup=node('UMG_BottomPopupPanel_C_10',high,'UMG_BottomPopupPanel_C')
 local sb=node('SB_Root',popup)
 popup.WidgetTree={RootWidget=sb}
 return node('Overlay',sb)
end
function block() node('Dialog',high_popup()) end
quantity(26,26,130)
page('offer')
"""


@pytest.fixture
def lua():
    vm = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    vm.execute(_LUA + _SETTLEMENT)
    return vm


def event(lua, action, arg=0, stamp=None):
    if stamp is None:
        stamp = lua.execute(nav.READ)
    source = nav.click(stamp, action, arg)
    return lua.execute(" ".join(source.splitlines()))


def test_summary_only_allows_continue(lua):
    lua.execute("page('summary')")
    stamp = lua.execute(nav.READ)
    assert stamp == "summary|UMG_IntelCenter_CompleteSettlement_V2_C_42|209|10520|148648|1|0|0|0"
    for op in ("skip", "claim", "reduce", "exit"):
        assert event(lua, op, 1) == "X/action"
    assert lua.globals().last is None
    assert event(lua, "continue") == "sent"
    assert lua.globals().last == "Btn_Close"
    lua.execute("last=nil page('offer')")
    assert event(lua, "continue", stamp=stamp) == "X/page_changed"
    assert lua.globals().last is None


def test_skip_exit_do_not_rechallenge_or_claim(lua):
    stamp = lua.execute(nav.READ)
    assert stamp == "offer|UMG_IntelCenter_CompleteSettlement_V2_C_42|209|10520|148648|1|26|26|130"
    assert event(lua, "exit") == "X/action"
    assert event(lua, "skip") == "sent"
    assert lua.globals().last == "Btn_Dark_1"
    lua.execute("last=nil page('exit')")
    assert lua.execute(nav.READ).startswith("exit|")
    for op in ("continue", "skip", "claim", "reduce"):
        assert event(lua, op, 1) == "X/action"
    assert lua.globals().last is None
    assert event(lua, "exit") == "sent"
    assert lua.globals().last == "Btn_Dark_1"
    lua.execute("last=nil panel.Btn_Dark_1.Text_Info.text='重新挑战' panel.Btn_Dark_2.Text_Info.text='退出'")
    assert event(lua, "exit") == "wait/settlement"
    assert lua.globals().last is None


def test_101_skip_and_exit_offer_is_distinct_and_still_requires_exact_cost(lua):
    normal = lua.execute(nav.READ)
    lua.execute("panel.Btn_Dark_1.Text_Info.text='跳过并退出'")
    assert event(lua, "claim", 26, normal) == "X/page_changed"
    lua.execute("g.GetCurrentRoundID=function() return 10106 end "
                "g.GetTotalScore=function() return 4544 end stamina=210 quantity(4,4,20)")
    assert lua.execute(nav.READ).startswith("offer_exit|")
    assert event(lua, "claim", 1) == "X/action"
    for n in (3, 2, 1):
        assert event(lua, "reduce", 1) == "sent"
        lua.execute(f"quantity({n},4,{5*n})")
    assert event(lua, "claim", 1) == "sent"
    assert lua.globals().last == "Btn_Currency_Light"
    lua.execute("quantity(1,4,20)")
    assert event(lua, "claim", 1) == "X/action"
    assert event(lua, "skip") == "sent"
    assert lua.globals().last == "Btn_Dark_1"


def test_reduce_requires_new_stamp_and_exact_target_before_claim(lua):
    full = lua.execute(nav.READ)
    assert event(lua, "reduce", 0) == "X/action"
    assert event(lua, "reduce", 26) == "X/action"
    assert event(lua, "claim", 25) == "X/action"
    assert event(lua, "reduce", 25) == "sent"
    assert lua.globals().last == "Btn_Reduce"
    lua.execute("last=nil quantity(25,26,125) stamina=125")
    assert event(lua, "reduce", 25, full) == "X/page_changed"
    assert event(lua, "reduce", 25) == "X/action"
    assert lua.globals().last is None
    assert event(lua, "claim", 25) == "sent"
    assert lua.globals().last == "Btn_Currency_Light"


@pytest.mark.parametrize("change,expected", [
    ("quantity(26,26,129)", "X/action"),
    ("quantity(26,25,130)", "X/action"),
    ("quantity(25,26,125)", "X/action"),
    ("stamina=129", "X/action"),
    ("panel.Text_Title.text='营业完成'", "wait/result"),
    ("panel.Btn_Currency_Light.Text_Info.text='确认'", "wait/settlement"),
    ("panel.Btn_Dark_1.Text_Info.text='退出'", "wait/settlement"),
    ("panel.CurrencyCost.Text_Cost.text='130'", "wait/price"),
    ("panel.CliamReward_Refresh.Text_Count_Complete.text='26'", "wait/price"),
    ("panel.CliamReward_Refresh.vis=1", "wait/price"),
    ("panel.CurrencyCost.vis=1", "wait/price"),
    ("panel.Btn_Currency_Light.Btn_ClickArea.disabled=true", "X/disabled"),
    ("panel.Btn_Currency_Light.Btn_ClickArea.vis=1", "X/disabled"),
    ("panel.kind='UMG_IntelCenter_InterruptSettlement_V2_C' panel.Text_Title.text='竞秘失败'", "X/action"),
    ("panel.kind='UMG_Unknown_C'", "wait/UMG_Unknown_C"),
    ("_SP.UIManager.bErrorPanelShow=true", "X/blocked"),
    ("popup()", "wait/UMG_Dialog_C"),
    ("block()", "X/popup"),
])
def test_claim_revalidates_current_state_inside_lua(lua, change, expected):
    lua.execute(change)
    assert event(lua, "claim", 26) == expected
    assert lua.globals().last is None


@pytest.mark.parametrize("change", [
    "panel.name=panel.kind..'_43'",
    "g.GetCurrentRoundID=function()return 10519 end",
    "g.GetTotalScore=function()return 148649 end",
    "quantity(26,27,130)",
    "stamina=210",
])
def test_otherwise_eligible_offer_must_match_original_snapshot(lua, change):
    stamp = lua.execute(nav.READ)
    lua.execute(change)
    assert event(lua, "claim", 26, stamp) == "X/page_changed"
    assert lua.globals().last is None


def test_empty_high_overlay_accepted_and_nonempty_rechecked(lua):
    lua.execute("high_popup()")
    stamp = lua.execute(nav.READ)
    assert event(lua, "skip", stamp=stamp) == "sent"
    lua.execute("last=nil block()")
    assert event(lua, "skip", stamp=stamp) == "X/popup"
    assert lua.globals().last is None


@pytest.mark.parametrize("op,arg", [("restart", 0), ("claim", True), ("claim", -1), ("reduce", 604)])
def test_reject_unknown_event_and_unsafe_arguments(op, arg):
    with pytest.raises(ValueError):
        nav.click("offer", op, arg)


_ENTRANCE = """
entrance={PassLevels={101,102,103,104,105}, UnlockedPlayerIDList={1,4,3,2}}
function entrance:IsLevelUnlocked(id) return not self.locked end
function entrance:GetLevelsByPlayerID(role)
 if role==1 then return {{ID=101},{ID=102},{ID=103},{ID=104},{ID=105},{ID=106}} end
 return {{ID=role*100+1}}
end
_SP.ModuleManager.GetSubModule=function(_,key)
 if key=='IntelCenter' then return intel end
 if key=='BalatroEntranceUI' then return b end
 if key=='BalatroEntrance' then return entrance end
end
_SP.LocalizeUtil={GetLocalizeText=function(name) return name end}
local title=node('WBP_Common_Title',node('Top',panel))
node('Txt_System',title).text='红藤秘弈'
panel.kind='UMG_Balatro_DifficultySelect_Main_V2_C'
panel.name=panel.kind..'_2147024205'
a._charList={{PlayerID=1}}
a._currCharIndex=1
local enter=node('UMG_Balatro_DifficultySelect_Btn',panel)
node('Text_Name',enter).text='挑战'
local open=node('Btn_Click',enter,'Button')
open.vis=0
open.OnClicked={Broadcast=function() last='open' end}
control('UMG_Page_R','')
local right=panel.UMG_Page_R.Btn_ClickArea
right.OnPressed={Broadcast=function() last='pressed' end}
right.OnReleased={Broadcast=function() last=last..',released' end}
function levels()
 panel.kind='UMG_Balatro_DifficultySelect_V2_C'
 panel.name=panel.kind..'_2147024021'
 title.Txt_System.text='关卡选择'
 node('Txt_Title',title).text='红藤秘弈'
 panel.Text_Title.text='测试难度一'
 node('Text_EnergyCost',node('Reward_Repeat',panel)).text='5/次'
 control('Btn_Start','开始竞秘')
 control('Btn_Resume','继续游戏')
 control('Btn_Settle','结算')
 a._SelectedLevelId=101
 a.selectedIndex=0
 a._DifficultyList={{Config={ID=101,Name='测试难度一'},IsUnlocked=true},
                    {Config={ID=102,Name='测试难度二'},IsUnlocked=true}}
 a._TabBtnHandles={11,12}
 a._OnTabBtnClicked=function() end
 _SP.DelegateEntry={EventIDTable={[12]={LuaObject=a,Callback=a._OnTabBtnClicked,Args={2}}}}
 tab=node('TestTab',nil,'UMG_Balatro_DifficultSelect_Tab_V2_C')
 node('Text_Tab',tab).text='测试难度二'
 local choose=node('Btn_Click',tab,'Button')
 choose.vis=0
 choose.OnClicked={Broadcast=function() last='tab' end}
 a._TabListController={BindIndexMap={[2]=tab}}
end
"""


@pytest.fixture
def menu():
    vm = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    vm.execute(_LUA + _SETTLEMENT + _ENTRANCE)
    return vm


def test_main_role_change_releases_button_and_stops_on_existing_run(menu):
    stamp = menu.execute(nav.READ)
    assert stamp.endswith("|209|1|0|1,4,3,2|101,102,103,104,105,106,401,301,201|101,102,103,104,105")
    assert event(menu, "right") == "sent"
    assert menu.globals().last == "pressed,released"
    assert event(menu, "open") == "sent"
    assert menu.globals().last == "open"
    menu.execute("last=nil entrance.bHasUnFinishedRun=true")
    assert event(menu, "open", stamp=stamp) == "X/page_changed"
    assert event(menu, "right") == event(menu, "open") == "X/action"
    assert menu.globals().last is None


def test_resume_requires_matching_save_level_and_label(menu):
    assert event(menu, "open_saved") == "X/action"
    menu.execute("entrance.bHasUnFinishedRun=true")
    assert event(menu, "open_saved") == "sent"
    menu.execute("levels() last=nil")
    assert event(menu, "start", 101) == event(menu, "resume", 102) == "X/action"
    assert menu.globals().last is None
    assert event(menu, "resume", 101) == "sent"
    assert menu.globals().last == "Btn_Resume"
    menu.execute("last=nil panel.Btn_Resume.Text_Info.text='结算'")
    assert event(menu, "resume", 101) == "X/action"
    menu.execute("panel.Btn_Resume.Text_Info.text='继续游戏' entrance.bHasUnFinishedRun=false")
    assert event(menu, "resume", 101) == "X/action"
    assert menu.globals().last is None


def test_start_only_selected_unlocked_level(menu):
    menu.execute("levels()")
    assert menu.execute(nav.READ).endswith("|209|101|5|0")
    assert event(menu, "start", 102) == "X/action"
    assert event(menu, "start", 101) == "sent"
    assert menu.globals().last == "Btn_Start"
    menu.execute("last=nil entrance.locked=true")
    assert event(menu, "start", 101) == "X/action"
    assert menu.globals().last is None


def test_level_entry_keeps_game_cursor_visible_in_same_frame(menu):
    menu.execute("""levels()
    panel.Btn_Start.Btn_ClickArea.OnClicked.Broadcast=function()
      pc.bShowMouseCursor=false
      last='start'
    end""")
    assert event(menu, "start", 101) == "sent"
    assert menu.globals().last == "start" and menu.globals().pc.bShowMouseCursor
    menu.execute("pc.bShowMouseCursor=false")
    assert event(menu, "start", 102) == "X/action"
    assert not menu.globals().pc.bShowMouseCursor
    menu.execute(nav.CURSOR)
    assert menu.globals().pc.bShowMouseCursor
    menu.execute("pc=nil")
    menu.execute(nav.CURSOR)


def test_tab_rechecks_delegate_index_label_and_availability(menu):
    menu.execute("levels()")
    assert event(menu, "tab", 102) == "sent"
    assert menu.globals().last == "tab"
    menu.execute("last=nil _SP.DelegateEntry.EventIDTable[12].Args[1]=1")
    assert event(menu, "tab", 102) == "X/tab"
    menu.execute("_SP.DelegateEntry.EventIDTable[12].Args[1]=2 tab.Text_Tab.text='测试难度三'")
    assert event(menu, "tab", 102) == "X/tab"
    menu.execute("a._DifficultyList[2].IsUnlocked=false")
    assert event(menu, "tab", 102) == "X/control"
    assert menu.globals().last is None
