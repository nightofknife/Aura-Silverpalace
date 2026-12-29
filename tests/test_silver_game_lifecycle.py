"""No real process launch, game connection or input in this suite."""
import asyncio
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock, call

import pytest
import yaml

from desktop import release, worker
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import game_entry as entry, game_exit, game_lifecycle as game, official_launcher as launcher


class Clock:
    now = 0

    def checkpoint(self):
        pass

    def sleep(self, delay):
        self.now += delay


def process(pid, created):
    return NS(pid=pid, create_time=lambda: created, is_running=Mock(return_value=True))


@pytest.fixture
def rig(monkeypatch):
    clock = Clock()
    state = NS(clock=clock, host=process(10, 1), client=process(20, 2), post=Mock(), launch=Mock(),
               background=Mock(), enter=Mock(), window=Mock(hwnd=123))
    state.window.operation.return_value = nullcontext()
    state.window.is_foreground.return_value = state.window.is_minimized.return_value = False
    monkeypatch.setattr(game, "current_operation_scope", lambda: clock)
    for module in game, entry:
        monkeypatch.setattr(module, "monotonic", lambda: clock.now)
    monkeypatch.setattr(game, "_only", lambda name: state.host if name == game.HOST else state.client)
    monkeypatch.setattr(game.SilverCityWindow, "create", Mock(return_value=state.window))
    monkeypatch.setattr(game.win32gui, "PostMessage", state.post)
    monkeypatch.setattr(launcher, "open_launcher", state.launch)
    monkeypatch.setattr(launcher, "background", state.background)
    monkeypatch.setattr(launcher, "locate", lambda: Path("fixture")/"Launcher.exe")
    monkeypatch.setattr(game_exit, "_candidates", lambda root: {})
    monkeypatch.setattr(entry, "PublicHost", state.enter)
    monkeypatch.setattr(worker, "probe", Mock(side_effect=AssertionError("no connection prerequisite")))
    return state


def panels(*kinds):
    return dict(complete=True, panels=[
        dict(kind=kind, visible=True, oid=kind+"-id") for kind in kinds
    ] + [dict(kind="Image", name="Image_BottomMovieShow", visible=True),
         dict(kind="WBP_MainUI_WidgetBlur_C", name="WBP_MainUI_WidgetBlur", visible=True)])


SAMPLE = dict(sample_age_ms=30)
SCENE = dict(map="SP_OW_Main", world_state=1, paused=False, in_combat=False)
PLAYER = dict(grounded=True, player_controlled=True, cursor_visible=False, move_input_ignored=False)
LOGIN = panels(entry.LOGIN, entry.TOAST)
WORLD = panels(entry.HUD, entry.TOAST)


def session(*frames):
    host = Mock()
    host.read.side_effect = [(SAMPLE, [frame]) if isinstance(frame, dict) else frame for frame in frames]
    button = dict(button=True, name="Button_Start", panel_oid=entry.LOGIN+"-id", oid="button",
                  visible=True, enabled=True, geometry_ready=True)
    host.request.side_effect = [
        (SAMPLE, [LOGIN, button]),
        dict(write_ready=True, held_actions=[], control_owned=False, control_active=False, control_faulted=False),
        dict(executed=True, delivered=True, widget_oid="button", page_oid=entry.LOGIN+"-id")]
    return host


def ready():
    return SAMPLE, [WORLD, SCENE, PLAYER]


def test_launch_login_and_rebind_without_repeating_input(rig):
    rig.client = None
    def launch(can_launch):
        assert can_launch()
        rig.client = process(20, 2)
        return True
    rig.launch.return_value.invoke_start.side_effect = launch
    first = session(panels(entry.LOGIN, "UMG_Popup_Decision_C"), LOGIN, LOGIN,
                    TargetRuntimeError("public_host_rejected", "scene changed", {"reason": "SCENE_CHANGED"}))
    second = session(LOGIN, WORLD, ready(), WORLD, (SAMPLE, [WORLD, SCENE, dict(PLAYER, cursor_visible=True)]),
                     WORLD, ready(), WORLD, ready())
    rig.enter.side_effect = [nullcontext(first), nullcontext(second)]
    result = game.start_game(worker.config())
    assert result["reason"] == "world_ready" and result["pid"] == 20
    assert first.request.call_args_list[-1] == call("ui.activate", {"widget_oid": "button"}, timeout=1.8)
    assert first.request.call_count == 3 and second.read.call_count == 9
    second.request.assert_not_called()
    rig.launch.return_value.invoke_start.assert_called_once()
    rig.background.assert_not_called()


@pytest.mark.parametrize("foreground,minimized", [(True, False), (False, False), (False, True)])
def test_already_in_world_does_not_click_or_relaunch(rig, foreground, minimized):
    rig.window.is_minimized.return_value = minimized
    rig.window.is_foreground.return_value = foreground
    host = session(WORLD, ready(), WORLD, ready())
    rig.enter.return_value = nullcontext(host)
    assert game.start_game(worker.config())["reason"] == "world_ready"
    rig.launch.assert_not_called()
    host.request.assert_not_called()
    rig.post.assert_not_called()


@pytest.mark.parametrize("bad", [
    (dict(sample_age_ms=200), [WORLD, SCENE, PLAYER]),
    (SAMPLE, [dict(WORLD, complete=False), SCENE, PLAYER]),
    (SAMPLE, [WORLD, dict(SCENE, map="Login"), PLAYER]),
    (SAMPLE, [WORLD, dict(SCENE, paused=True), PLAYER]),
    (SAMPLE, [WORLD, SCENE, dict(PLAYER, player_controlled=False)]),
    (SAMPLE, [dict(panels=[*WORLD["panels"], dict(visible=True, layer="CanvasPanel_LayerLoading")],
                  complete=True), SCENE, PLAYER]),
])
def test_loading_or_incomplete_observation_is_not_world_ready(bad):
    assert not entry._ready(session(bad))


def test_never_click_through_overlay_or_after_ambiguous_result(rig):
    host = session(LOGIN)
    sample, (_, button) = next(host.request.side_effect)
    host.request.side_effect = [(sample, [panels(entry.LOGIN, "Settings"), button])]
    assert not entry._enter(host, entry.LOGIN+"-id", Mock())
    assert host.request.call_count == 1
    host = session(LOGIN)
    host.request.side_effect = [*list(host.request.side_effect)[:2], TargetRuntimeError("input_result_unknown", "lost")]
    rig.enter.return_value = nullcontext(host)
    with pytest.raises(TargetRuntimeError, match="未重复点击"):
        game.start_game(worker.config())
    assert host.request.call_count == 3


def test_stalled_launcher_restarts_only_once(rig):
    rig.client = None
    first, second = Mock(waiting=True), Mock(waiting=True)
    first.invoke_start.return_value = second.invoke_start.return_value = False
    first.close_stalled.return_value.is_running.return_value = False
    rig.launch.side_effect = [first, second]
    with pytest.raises(TargetRuntimeError, match="超时"):
        game.start_game(worker.config())
    first.close_stalled.assert_called_once()
    second.close_stalled.assert_not_called()
    assert rig.launch.call_count == 2


@pytest.mark.parametrize("label,second,foreground,posted", [
    ("开始游戏", "开始游戏", 900, True),
    ("等待中", "等待中", 900, False),
    ("更新游戏", "更新游戏", 900, False),
    ("开始游戏", "更新游戏", 900, False),
    ("开始游戏", "开始游戏", 123, False),
])
def test_launcher_targets_only_the_stable_background_control(rig, monkeypatch, label, second, foreground, posted):
    app = launcher.Launcher(Path("fixture"))
    proc = process(4, 1)
    monkeypatch.setattr(app, "windows", lambda: [(proc, 123)])
    monkeypatch.setattr(launcher, "_windows", lambda _: [123])
    monkeypatch.setattr(launcher, "_apartment", nullcontext)
    monkeypatch.setattr(launcher, "_status", Mock(side_effect=[(label, (100, 200)), (second, (100, 200))]))
    monkeypatch.setattr(launcher.win32gui, "GetForegroundWindow", lambda: foreground)
    assert app.invoke_start(lambda: True) is posted
    if posted:
        point = launcher.win32api.MAKELONG(100, 200)
        assert rig.post.call_args_list == [
            call(123, game.win32con.WM_LBUTTONDOWN, game.win32con.MK_LBUTTON, point),
            call(123, game.win32con.WM_LBUTTONUP, 0, point)]
    else:
        rig.post.assert_not_called()


def test_launcher_uses_client_units_for_scaled_monitor(monkeypatch):
    monkeypatch.setattr(launcher, "physical_client_rect", lambda _: (-1200, 150, 1200, 900))
    monkeypatch.setattr(launcher, "native_client_rect", lambda _: (0, 0, 800, 600))
    rect = NS(left=-300, top=840, right=-60, bottom=900)
    assert launcher._client_center(123, rect) == (680, 480)
    rect.right = 5
    assert launcher._client_center(123, rect) is None


def test_multiple_clients_are_rejected_before_selecting_pid(monkeypatch):
    clients = [NS(pid=pid, info={"name": game.CLIENT}) for pid in [2, 3]]
    monkeypatch.setattr(game.psutil, "process_iter", lambda _: clients)
    with pytest.raises(TargetRuntimeError, match="多个客户端"):
        game._only(game.CLIENT)


def test_bad_order_and_recycled_client_block_input(rig):
    rig.host = process(10, 3)
    with pytest.raises(TargetRuntimeError, match="启动顺序"):
        game.start_game(worker.config())
    rig.host = process(10, 1)
    for expected in (None, process(20, 3)):
        with pytest.raises(TargetRuntimeError, match="实例已变化"):
            game.close_game(worker.config(), expected=expected)
    rig.post.assert_not_called()
    rig.launch.assert_not_called()
    rig.enter.assert_not_called()


@pytest.mark.parametrize("foreground", [True, False])
def test_normal_exit_without_host_and_repeat_is_a_noop(rig, foreground):
    rig.window.is_foreground.return_value = foreground
    rig.host = None
    client = rig.client
    def close(*_):
        rig.client = None
        client.is_running.return_value = False
    rig.post.side_effect = close
    assert game.close_game(worker.config(), expected=client)["reason"] == "closed"
    assert worker.execute(dict(command="close_game", confirmed=True))["reason"] == "already_closed"
    rig.post.assert_called_once_with(123, game.win32con.WM_CLOSE, 0, 0)
    rig.enter.assert_not_called()


def test_exit_timeout_never_terminates_or_repeats(rig):
    with pytest.raises(TargetRuntimeError, match="未强制"):
        game.close_game(worker.config())
    rig.post.assert_called_once()


def test_cancel_during_launch(rig):
    rig.client = None
    rig.clock.checkpoint = Mock(side_effect=[None, asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        game.start_game(worker.config())
    rig.launch.return_value.invoke_start.assert_not_called()


def test_worker_confirmation_and_start_time(rig, monkeypatch):
    monkeypatch.setattr(game.psutil, "Process", lambda pid: rig.client)
    req = dict(command="close_game", game_pid=20, game_started=621355968020000000)
    for invalid in (dict(confirmed=1), dict(confirmed=True, game_started=621355968030000000),
                    dict(confirmed=True, args={"pid": 20})):
        with pytest.raises(ValueError):
            worker.execute({**req, **invalid})
    rig.post.assert_not_called()
    event = Event()
    event.set()
    assert worker.run_one(dict(req, confirmed=True), event)[0] == "stopped"


@pytest.mark.parametrize("relative,allowed", [
    ("1.2.8.2416/SilverPalaceLauncherCN.exe", True), ("1.2.8.2416/SilverPalaceMonitorCN.exe", True),
    ("Silver Palace/SilverPalaceClient.exe", True), ("Silver Palace/Engine/Binaries/Win64/EpicWebHelper.exe", True),
    ("1.2.8.2416/Update.exe", False), ("AuraHost.exe", False), ("tmp/Launcher.exe", False),
    ("tmp/EpicWebHelper.exe", False), ("other/1.2.8.2416/SilverPalaceMonitorCN.exe", False),
])
def test_cleanup_is_bound_to_install_layout(tmp_path, relative, allowed):
    root = tmp_path/"game"
    assert game_exit._known_image(root, root/relative) is allowed
    assert not game_exit._known_image(root, tmp_path/relative)


def test_tray_launcher_exits_before_remaining_monitor_is_cleaned(rig, monkeypatch):
    rig.client = None
    shell, monitor = Mock(pid=5), Mock(pid=6)
    shell.create_time.return_value = monitor.create_time.return_value = 1
    root = launcher.locate().parent.resolve()
    children = {shell: root/"1.2.8.2416"/"SilverPalaceLauncherCN.exe",
                monitor: root/"1.2.8.2416"/"SilverPalaceMonitorCN.exe"}
    monitor.exe.return_value = str(children[monitor])
    monkeypatch.setattr(game_exit, "_candidates", Mock(side_effect=[children, {}]))
    monkeypatch.setattr(game_exit, "_windows", lambda p: [901] if p is shell else [])
    monkeypatch.setattr(game_exit.win32process, "GetWindowThreadProcessId", lambda h: (55, 5))
    monkeypatch.setattr(game_exit.win32gui, "GetForegroundWindow", lambda: 0)
    monkeypatch.setattr(launcher, "_signed_by_publisher", lambda image: image == children[monitor])
    rig.post.side_effect = lambda *_: setattr(shell.is_running, "return_value", False)
    result = worker.execute(dict(command="close_game", confirmed=True))
    assert result["launcher_closed"] and result["cleaned"] == ["SilverPalaceMonitorCN.exe"]
    rig.post.assert_called_once_with(901, game.win32con.WM_CLOSE, 0, 0)
    monitor.terminate.assert_called_once()
    shell.terminate.assert_not_called()


def test_cleanup_stops_on_new_game_or_unsigned_target(rig, monkeypatch):
    rig.client = None
    monitor = Mock(pid=6)
    monitor.create_time.return_value = 1
    image = launcher.locate().parent.resolve()/"1.2.8.2416"/"SilverPalaceMonitorCN.exe"
    monitor.exe.return_value = str(image)
    monkeypatch.setattr(game_exit, "_candidates", lambda root: {monitor: image})
    monkeypatch.setattr(launcher, "_signed_by_publisher", lambda _: False)
    with pytest.raises(TargetRuntimeError, match="身份"):
        game.close_game(worker.config())
    with pytest.raises(TargetRuntimeError, match="另一个游戏实例"):
        game.close_game(worker.config(), progress=lambda *_: setattr(rig, "client", process(42, 7)))
    monitor.terminate.assert_not_called()
    with pytest.raises(ValueError, match="确认"):
        worker.execute(dict(command="close_game"))


@pytest.mark.parametrize("command,title", [("start_game", "启动游戏"), ("close_game", "关闭游戏")])
def test_tasks_are_discoverable_packaged_and_exclusive(command, title):
    path = f"tasks/{command}.yaml"
    assert path in release.PLAN_FILES
    data = yaml.safe_load((worker.PLAN/path).read_text("utf8"))
    assert data["meta"]["title"] == title and data["meta"]["entry_point"]
    assert data["meta"]["concurrency"] == "exclusive" and worker.check_input(command, {}) == {}
    exports = yaml.safe_load((worker.PLAN/"manifest.yaml").read_text("utf8"))["exports"]
    assert sum(t["id"] == command and t["source"] == path for t in exports["tasks"]) == 1
    assert sum(a["name"] == command and not a["read_only"] for a in exports["actions"]) == 1
