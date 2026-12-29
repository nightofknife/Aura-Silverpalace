"""Only a released ground leg may be re-planned after a lease expiry."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_movement as movement


def session_for(error):
    ground = Mock()
    guard = SimpleNamespace(pid=101, check_manual_keys=Mock())
    driver = movement.MaterialMovement(ground, guard, host_pid=202)
    driver._scene(42)
    driver.recheck_stop = Mock(return_value=(1., 2., 3.))
    driver.on_stop = Mock()
    driver.on_final_stop = Mock()
    ground.navigate.side_effect = [error, dict(ok=True, stationary=True, background=True, system_input=False)]
    return driver


def walk(driver, final=True):
    return driver.ground(None, (100, 5, 3), timeout_ms=5000, on_event=None, final=final)


@pytest.mark.parametrize("final", [True,False])
def test_recheck_before_replanning_ground_only(monkeypatch, final):
    driver = session_for(TargetRuntimeError("drive_expired", "late", {"input_released":True}))
    monkeypatch.setattr(movement, "monotonic", Mock(side_effect=[1., 2., 2.5]))
    assert walk(driver, final)["ok"]
    driver.recheck_stop.assert_called_once()
    driver.on_stop.assert_called_once()
    assert driver.on_final_stop.called == final
    first, again = driver.session.navigate.call_args_list
    assert first.args == again.args
    assert first.kwargs["timeout_ms"] == 5000 and again.kwargs["timeout_ms"] == 3500
    assert again.kwargs["max_transfers"] == 0 and again.kwargs["fast_travel"] is False


@pytest.mark.parametrize("code,detail", [
    ("drive_expired", {}), ("drive_expired", {"input_released":False}),
    ("drive_expired", {"input_released":True, "submitted_link_ids":["link"]}),
    ("drive_expired", {"input_released":True, "teleport":{"submitted":True}}),
    ("input_result_unknown", {"input_released":True}),
    ("movement_interrupted", {"input_released":True}),
])
def test_do_not_replay_unknown_or_cancelled_movements(code, detail):
    driver = session_for(TargetRuntimeError(code,"error",detail))
    with pytest.raises(TargetRuntimeError, match="error"):
        walk(driver)
    driver.session.navigate.assert_called_once()
    driver.recheck_stop.assert_not_called()


def test_second_expiry_propagates():
    late = TargetRuntimeError("drive_expired","late",{"input_released":True})
    driver = session_for(late)
    driver.session.navigate.side_effect = late
    with pytest.raises(TargetRuntimeError, match="late"):
        walk(driver)
    assert driver.session.navigate.call_count == 2


def test_scene_change_during_recheck_cancels():
    driver = session_for(TargetRuntimeError("drive_expired", "late", {"input_released":True}))
    driver.recheck_stop.side_effect = lambda: driver._scene(43)
    with pytest.raises(TargetRuntimeError) as exc:
        walk(driver)
    assert exc.value.code == "material_session"
    driver.session.navigate.assert_called_once()
