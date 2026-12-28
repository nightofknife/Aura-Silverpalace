"""Teleport admission uses a real walking request and never issues game commands."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_preview as preview
from plans.silver_city.src.services.material_routes import Approach, Trip


ORIGIN = (0, 0, 100)
APPROACH = Approach((100, 0, 100), 7, False)
TRIP = Trip(APPROACH, 11142402, (), 9., ((200, 0, 100), (300, 0, 100)))
META = dict(map_id="SP_OW_Main", map_version="pc", mesh_revision="v9")
DENIED = dict(status="coverage_unknown", reason="no_feasible_prediction")
UP = "SMRapidAscent|a|b"
HOOK = "SMHook|c|type2"


def walk(feet):
    target = dict(arrival="settled", require_grounded=True, surface=9, region=7, requested_cm=list(feet),
                  feet_cm=list(feet), radius_xy_cm=35, tolerance_z_cm=40)
    part = dict(kind="walk", length_cm=feet[0], corridor=[9], corners_cm=[ORIGIN, feet], end=target)
    return dict(**META, status="ok", route_revision=5, route_style="fastest", motion=dict(predicted_arrival=True),
                start=dict(surface=9, feet_cm=ORIGIN), target=target, segments=[part])


def planner(*replies):
    heights = dict(**META, route_revision=5, status="ok", heights=[[100] * 9])
    return SimpleNamespace(info=META, plan=Mock(side_effect=replies), walk_heights=Mock(return_value=heights))


def test_first_predicted_stance_keeps_pickup_kind_and_only_untried_alternatives():
    trip = replace(TRIP, goal=replace(APPROACH, remote=True))
    second, third = trip.alternatives
    nav = planner(DENIED, walk(second))
    checked = preview.preflight(nav, trip, ORIGIN, set(), lambda: None)
    assert checked == replace(trip, goal=replace(trip.goal, feet=second), alternatives=(third,))
    assert trip.goal.feet == APPROACH.feet
    assert [call.args for call in nav.plan.call_args_list] == [(ORIGIN, APPROACH.feet), (ORIGIN, second)]
    for call in nav.plan.call_args_list:
        assert call.kwargs == dict(grounded=True, route_style="fastest", capabilities=[], rolling_walk=True,
                                   max_transfers=0, via_devices=None)
    nav.walk_heights.assert_called_once()


def test_transfers_preserve_direction_and_use_evidence_for_whole_chain():
    chain = (UP, HOOK, "SMRapidAscent|d|e")
    options = preview.plan_options(chain, set(chain))
    assert options == dict(grounded=True, route_style="fastest", capabilities=["SMRapidAscent", "SMHook"],
                           max_transfers=3, via_devices=list(chain), rapid_ascents="observed", fixed_hooks="observed")
    options = preview.plan_options(chain, {UP, HOOK})
    assert options["rapid_ascents"] == options["fixed_hooks"] == "estimated"
    with pytest.raises(ValueError):
        preview.plan_options((UP, UP), set())


def test_output_device_order_must_match_before_verifying_first_leg():
    trip = replace(TRIP, links=(UP, HOOK), alternatives=())
    route = walk(trip.goal.feet)
    leg, = route["segments"]
    route["segments"] = [leg, dict(kind="SMHook", link_id=HOOK), leg, dict(kind="SMRapidAscent", link_id=UP), leg]
    nav = planner(route)
    with pytest.raises(TargetRuntimeError) as error:
        preview.preflight(nav, trip, ORIGIN, set(), lambda: None)
    assert error.value.code == "material_preflight"
    nav.walk_heights.assert_not_called()


@pytest.mark.parametrize("change", [dict(region=8), dict(feet_cm=(100, 0, 150)), dict(arrival="trigger"),
                                     dict(requested_cm=(101, 0, 100))])
def test_never_approve_a_different_final_stance(change):
    route = walk(TRIP.goal.feet)
    route["target"].update(change)
    nav = planner(route)
    with pytest.raises(TargetRuntimeError) as error:
        preview.preflight(nav, TRIP, ORIGIN, set(), lambda: None)
    assert error.value.code == "material_preflight"
    assert nav.plan.call_count == 1


def test_safe_rejections_return_none_and_do_not_retry_a_bad_spawn():
    nav = planner(DENIED, dict(status="outside_coverage", endpoint="goal"), dict(status="unreachable"))
    assert preview.preflight(nav, TRIP, ORIGIN, set(), lambda: None) is None
    assert nav.plan.call_count == 3
    nav = planner(dict(status="outside_coverage", endpoint="start"))
    assert preview.preflight(nav, TRIP, ORIGIN, set(), lambda: None, heading=dict(camera_yaw=26.)) is None
    assert nav.plan.call_args.kwargs["camera_yaw"] == 26.
    assert nav.plan.call_count == 1


def test_do_not_mask_unknown_planner_or_height_failures():
    nav = planner(dict(status="model_unavailable", reason="simulator"))
    with pytest.raises(TargetRuntimeError) as error:
        preview.preflight(nav, TRIP, ORIGIN, set(), lambda: None)
    assert error.value.detail["status"] == "model_unavailable"
    nav = planner(walk(TRIP.goal.feet))
    nav.walk_heights.side_effect = RuntimeError("unexpected worker error")
    with pytest.raises(RuntimeError, match="unexpected worker error"):
        preview.preflight(nav, TRIP, ORIGIN, set(), lambda: None)
    assert nav.plan.call_count == 1


@pytest.mark.parametrize("where", [0, 1, 2])
def test_cancellation_before_after_plan_and_after_height_query(where):
    nav = planner(walk(TRIP.goal.feet))
    check = Mock(side_effect=[None] * where + [TargetRuntimeError("movement_interrupted", "cancelled")])
    with pytest.raises(TargetRuntimeError) as error:
        preview.preflight(nav, TRIP, ORIGIN, set(), check)
    assert error.value.code == "movement_interrupted"
    assert nav.plan.call_count == int(where > 0)
    assert nav.walk_heights.call_count == int(where > 1)


def test_rejected_first_walk_is_specific_to_one_origin():
    trip = replace(TRIP, links=(UP,), alternatives=())
    deny = dict(DENIED, failed_walks=[dict(after_link=None, before_link=UP)])
    nav, failed = planner(deny, deny), set()
    for start in [ORIGIN, (2, 3, 100)]:
        assert preview.preflight(nav, trip, start, set(), lambda: None, failed_walks=failed) is None
    assert not failed and nav.plan.call_count == 2


def test_retry_skips_only_the_identical_rejected_pin_prediction():
    trip = replace(TRIP, links=(UP,), alternatives=())
    nav = planner(*[DENIED]*8)
    notify, check = Mock(), Mock()
    rejected = {}

    def run(t=trip, origin=ORIGIN, observed=(), **kwargs):
        assert preview.preflight(nav, t, origin, observed, check, on_prediction=notify,
                                 rejected=rejected, **kwargs) is None
    run()
    check.reset_mock()
    run()
    check.assert_called_once()
    assert notify.call_count == nav.plan.call_count == 1
    run(replace(trip, pin=7))
    run(origin=(1, 0, 100))
    run(replace(trip, goal=replace(trip.goal, feet=(106, 0, 100))))
    run(replace(trip, links=(HOOK, UP)))
    run(observed={UP})
    run(heading=dict(camera_yaw=30))
    run(replace(trip, pin=None))
    assert notify.call_count == nav.plan.call_count == 8


def test_rejected_device_legs_are_preserved_on_cached_prediction():
    trip = replace(TRIP, links=(UP, HOOK), alternatives=())
    denied = dict(DENIED, failed_walks=[dict(after_link=UP, before_link=HOOK)])
    nav, rejected = planner(denied), {}
    for _ in range(2):
        failed = set()
        assert preview.preflight(nav, trip, ORIGIN, (), lambda: None, failed_walks=failed,
                                 rejected=rejected) is None
        assert failed == {(UP, HOOK, None)}
    nav.plan.assert_called_once()


def test_temporary_failure_is_rechecked_and_never_cached():
    trip = replace(TRIP, alternatives=())
    nav = planner(dict(status="temporarily_blocked"), walk(trip.goal.feet))
    rejected = {}
    assert preview.preflight(nav, trip, ORIGIN, (), lambda: None, rejected=rejected) is None
    assert preview.preflight(nav, trip, ORIGIN, (), lambda: None, rejected=rejected) == trip
    assert not rejected and nav.plan.call_count == 2


def test_rejected_intermediate_walk_is_directed_and_shared_across_pins_only():
    trip = replace(TRIP, links=(UP, HOOK))
    deny = dict(DENIED, failed_walks=[dict(after_link=UP, before_link=HOOK)])
    nav, failed = planner(deny, DENIED), set()
    for start in [ORIGIN, (2, 3, 100)]:
        assert preview.preflight(nav, trip, start, set(), lambda: None, failed_walks=failed) is None
    assert nav.plan.call_count == 1 and failed == {(UP, HOOK, None)}
    back = replace(trip, links=(HOOK, UP), alternatives=())
    assert preview.preflight(nav, back, ORIGIN, set(), lambda: None, failed_walks=failed) is None
    assert nav.plan.call_count == 2


def test_rejected_exit_does_not_exclude_an_adjacent_pickup_stance():
    trip = replace(TRIP, links=(UP,))
    deny = dict(DENIED, failed_walks=[dict(after_link=UP, before_link=None)])
    nav, failed = planner(deny, deny, deny), set()
    for start in [ORIGIN, (2, 3, 100)]:
        assert preview.preflight(nav, trip, start, set(), lambda: None, failed_walks=failed) is None
    assert nav.plan.call_count == 3
    assert failed == {(UP, None, feet) for feet in (trip.goal.feet, *trip.alternatives)}
