"""Enter the world, handling only the login button and the daily month-card popup."""
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import bridge_io, umg_query
from .public_host import PublicHost, controlled_world

LOGIN = "UMG_UserLogin_Main_C"
HUD = "UMG_MainUIController_C"
TOAST = "UMG_Common_ToastArea_C"
MONTH_CARD = umg_query.MONTH_CARD
_CARD_LAYER = umg_query.MONTH_CARD_LAYER
_CARD_UNDERLAYS = {
    ("CanvasPanel_LayerSpecialTop", "UMG_Common_BottomPlayerInfo_C"),
    ("CanvasPanel_LayerInScene", "UMG_BattleDynamicUI_NumberPop_C"),
    ("CanvasPanel_LayerLow", "UMG_CommonUIController_C"),
    ("CanvasPanel_LayerLow", HUD),
    ("CanvasPanel_LayerLow", "UMG_TouchWidget_C"),
    (_CARD_LAYER, "UMG_BottomPopupPanel_C"),
}
_BACKDROP = {("Image", "Image_BottomMovieShow"), ("WBP_MainUI_WidgetBlur_C", "WBP_MainUI_WidgetBlur")}


def _visible(sample, pages):
    if pages.get("complete") is not True or not 0 <= sample.get("sample_age_ms", -1) <= 150:
        return []
    return [p for p in pages["panels"] if p.get("visible") is True and p.get("kind") != TOAST
            and (p.get("kind"), p.get("name")) not in _BACKDROP]


def _login_panel(panels):
    if len(panels) == 1 and panels[0].get("kind") == LOGIN:
        return panels[0].get("oid")
    return None


def _ready(host):
    sample, (pages, scene, player) = host.read("ui.panels", "scene.get", "player.get")
    panels = _visible(sample, pages)
    return (any(p.get("kind") == HUD for p in panels)
            and not any(p.get("kind") in (LOGIN, MONTH_CARD) or p.get("name") == "Image_DisableInput"
                        or p.get("layer") in ("CanvasPanel_LayerLoading", "CanvasPanel_LayerDialogue")
                        for p in panels)
            and controlled_world(sample, scene, player))


def _button_ready(button, panel, name):
    return (button.get("panel_oid") == panel and button.get("name") == name and bool(button.get("oid"))
            and all(button.get(k) is True for k in ("button", "visible", "enabled", "geometry_ready")))


def _enter(host, panel, check):
    # Resolve the known login control and the overlay stack in one fresh sample.
    items = [dict(method="ui.panels", args={}),
             dict(method="ui.widget", args=dict(panel_oid=panel, path=["Button_Start"]))]
    sample, (pages, button) = host.request("data.batch", dict(items=items), timeout=1)
    if _login_panel(_visible(sample, pages)) != panel or not _button_ready(button, panel, "Button_Start"):
        return False
    return _activate(host, panel, button, check, "开始游戏")


def _activate(host, panel, button, check, action):
    status = host.request("session.status", {})
    if (status.get("write_ready") is not True or status.get("held_actions") != []
            or any(status.get(k) is not False for k in ("control_owned", "control_active", "control_faulted"))):
        return False
    check()
    try:
        receipt = host.request("ui.activate", {"widget_oid": button["oid"]}, timeout=1.8)
    except TargetRuntimeError as exc:
        raise TargetRuntimeError("game_entry_unconfirmed", f"无法确认{action}的结果，请检查当前界面。未重复点击。") from exc
    if (receipt.get("widget_oid") != button["oid"] or receipt.get("page_oid") != panel
            or receipt.get("executed") is not True or receipt.get("delivered") is not True):
        raise TargetRuntimeError("game_entry_unconfirmed", f"{action}的回执不完整，未重复点击。")
    return True


def _card_panel(panels):
    card = None
    for p in panels:
        if p.get("name") == "Image_DisableInput":
            return None
        if (p.get("layer"), p.get("kind")) in _CARD_UNDERLAYS:
            continue
        if (card is not None or p.get("layer") != _CARD_LAYER or p.get("kind") != MONTH_CARD
                or not p.get("oid") or not p.get("name") or p.get("enabled") is not True
                or p.get("geometry_ready") is not True):
            return None
        card = p
    return card


def _handle_card(host, panels, previous, check, report):
    card = _card_panel(panels)
    if not card:
        report("login", "月卡弹窗尚未就绪或有其他提示遮挡，正在等待。")
        return previous
    # A scene rebind changes public OIDs. Keep the mounted UMG instance and the
    # delivered phase across sessions, never the old widget handle.
    name = card["name"]
    if previous and previous != (name, "claim"):
        return previous
    try:
        query = umg_query.month_card_prompt(name)
    except ValueError:
        return previous
    try:
        reply = bridge_io.exchange(host.game_pid, query, operation="umg_read",
                                   kind="umg", timeout_ms=1100, mutating=False)
    except TargetRuntimeError as exc:
        if exc.code not in ("umg_unavailable", "umg_access_denied"):
            raise
        report("login", "暂时无法读取月卡提示，未点击。可手动领取，助手会继续等待。")
        return previous
    phase = reply.get("result")
    if (reply.get("ok") is not True or reply.get("pid", host.game_pid) != host.game_pid
            or phase not in ("claim", "close") or (previous and phase != "close")):
        if not previous:
            report("login", "已发现月卡弹窗，正在核对领取或关闭提示。")
        return previous
    # On the live client the popup's full-screen Button_Click is the last
    # child of UMG_MonthCard_Popup_BG. Recheck the exact page before use.
    oid = card["oid"]
    items = [dict(method="ui.panels", args={}), dict(method="scene.get", args={}),
             dict(method="ui.widget", args=dict(panel_oid=oid, path=[0, 0, 0, 13]))]
    sample, (pages, scene, button) = host.request("data.batch", dict(items=items), timeout=1)
    current = _card_panel(_visible(sample, pages))
    if (not current or current["oid"] != oid or current["name"] != name
            or scene.get("map") != "SP_OW_Main" or scene.get("paused") is not False
            or scene.get("in_combat") is not False or not _button_ready(button, oid, "Button_Click")):
        return previous
    action = "领取月卡奖励" if phase == "claim" else "关闭月卡奖励页"
    if not _activate(host, oid, button, check, action):
        return previous
    report("login", "已点击领取月卡奖励，正在等待奖励展示。" if phase == "claim"
           else "已点击关闭月卡奖励页，正在等待大世界。")
    return name, phase


def wait_for_world(client, service, scope, deadline, check, progress):
    submitted = False
    card_action = None
    last = None

    def report(phase, message):
        nonlocal last
        if message != last:
            progress(phase, message)
            last = message

    report("login", "正在等待登录页或大世界。")
    while monotonic() < deadline:
        check()
        try:
            with PublicHost(client.pid, service.pid) as host:
                stable = 0
                while monotonic() < deadline:
                    check()
                    sample, (pages,) = host.read("ui.panels")
                    panels = _visible(sample, pages)
                    login = _login_panel(panels)
                    if any(p.get("kind") == MONTH_CARD for p in panels):
                        stable = 0
                        card_action = _handle_card(host, panels, card_action, check, report)
                    elif any(p.get("kind") == HUD for p in panels):
                        stable = stable + 1 if _ready(host) else 0
                        if stable >= 2:
                            check()
                            return
                        report("world", "正在核对大世界地图、主界面和角色控制状态。")
                    else:
                        stable = 0
                        if login and not submitted:
                            submitted = _enter(host, login, check)
                            if submitted:
                                report("loading", "已点击「开始游戏」，正在等待大世界加载。")
                        elif (not submitted and any(p.get("kind") == LOGIN for p in panels) and not login
                              and not any(p.get("layer") == "CanvasPanel_LayerLoading" for p in panels)):
                            report("login", "登录页有其他界面遮挡，请处理提示。助手会继续等待。")
                    scope.sleep(.5)
        except TargetRuntimeError as exc:
            # A new scene requires a fresh read session. Never replay a write.
            if exc.code not in ("public_host_unavailable", "public_host_not_ready", "public_sample_incomplete",
                                "public_host_rejected"):
                raise
            scope.sleep(.8)
    raise TargetRuntimeError("game_world_timeout", "等待大世界超时，请检查登录提示、常驻宿主和角色状态。")
