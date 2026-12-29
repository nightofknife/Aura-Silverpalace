"""One login action per run, followed by read-only checks across scene changes."""
from time import monotonic

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .public_host import PublicHost, controlled_world

LOGIN = "UMG_UserLogin_Main_C"
HUD = "UMG_MainUIController_C"
TOAST = "UMG_Common_ToastArea_C"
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
            and not any(p.get("kind") == LOGIN or p.get("name") == "Image_DisableInput"
                        or p.get("layer") in ("CanvasPanel_LayerLoading", "CanvasPanel_LayerDialogue")
                        for p in panels)
            and controlled_world(sample, scene, player))


def _enter(host, panel, check):
    # Resolve the known login control and the overlay stack in one fresh sample.
    items = [dict(method="ui.panels", args={}),
             dict(method="ui.widget", args=dict(panel_oid=panel, path=["Button_Start"]))]
    sample, (pages, button) = host.request("data.batch", dict(items=items), timeout=1)
    if (_login_panel(_visible(sample, pages)) != panel or button.get("panel_oid") != panel
            or button.get("name") != "Button_Start" or not button.get("oid")
            or not all(button.get(k) is True for k in ("button", "visible", "enabled", "geometry_ready"))):
        return False
    status = host.request("session.status", {})
    if (status.get("write_ready") is not True or status.get("held_actions") != []
            or any(status.get(k) is not False for k in ("control_owned", "control_active", "control_faulted"))):
        return False
    check()
    try:
        receipt = host.request("ui.activate", {"widget_oid": button["oid"]}, timeout=1.8)
    except TargetRuntimeError as exc:
        raise TargetRuntimeError("game_entry_unconfirmed", "无法确认开始游戏的结果，请检查登录页。未重复点击。") from exc
    if (receipt.get("widget_oid") != button["oid"] or receipt.get("page_oid") != panel
            or receipt.get("executed") is not True or receipt.get("delivered") is not True):
        raise TargetRuntimeError("game_entry_unconfirmed", "开始游戏的回执不完整，未重复点击。")
    return True


def wait_for_world(client, service, scope, deadline, check, progress):
    submitted = False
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
                    if any(p.get("kind") == HUD for p in panels):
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
