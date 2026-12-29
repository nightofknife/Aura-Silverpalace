"""PC 20019 replay, an offline prompt and sampler. No game I/O."""
from copy import deepcopy
import json
from math import dist
from pathlib import Path
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.device_navigation import forecast, selection
from plans.silver_city.src.services.device_travel import DeviceTravel
from plans.silver_city.src.services.interaction_map import HookMap

FIELD = json.loads((Path(__file__).parents[1]/"docs/research/pc-fixed-hook-20019.json").read_bytes())
SCOPE = {k: FIELD[k] for k in ("map_id", "map_version", "mesh_revision")}
BEFORE, FIRST, STOP = (FIELD[k] for k in ("before", "first_ground", "settled"))
REF = BEFORE["expected_surface"]
BASE = BEFORE["expected_feet_cm"]
LINK = FIELD["link_id"]
REV = FIELD["source_revision"]


def index(path, *, duplicate=False):
    fixed = dict(hook_type=2, status="projected", configured_target_cm=BEFORE["configured_target_cm"],
                 expected_surface=REF, expected_feet_cm=BASE)
    row = dict(kind="hook", points_cm=[BEFORE["aim_cm"]], fixed=fixed)
    entries = {FIELD["device"]: row}
    if duplicate:
        entries["special:100001001002:99999"] = row
    path.write_text(json.dumps(dict(**SCOPE, schema="silver_hook_map.v1", source_bundle="test", entries=entries)))
    return HookMap(path)


def frame(p, seq, *, grounded=True, idle=False):
    obs = deepcopy(BEFORE["selected"])
    if seq > 2:
        obs = dict(evidence=dict(normal=True, busy=not idle))
    return dict(quality="ready", stationary=idle, interaction=obs,
                pose=dict(feet_xyz_cm=list(p)), world=dict(map_id=SCOPE["map_id"], in_combat=False),
                sample=dict(ms=50*seq, seq=seq, generation=1, epoch=0, game_time_s=1+seq*.05,
                            duplicate=False, source="live", center_source="player", read_ms=4),
                control=dict(local_pawn=True, player_controlled=True, cursor_visible=False, paused=False,
                             context="world", can_move=True, can_look=True),
                support=dict(grounded=grounded, falling=not grounded, gait="run", max_speed_cm_s=450))


@pytest.fixture
def replay(tmp_path):
    action = dict(kind="SMHook", hook_type=2, device=FIELD["device"], setup_id=FIELD["setup_id"],
                  link_id=LINK, from_surface=BEFORE["surface"], to_surface=REF,
                  trigger=FIELD["initial_trigger"], fixed_hook_revision=REV, aim_xyz_cm=BEFORE["aim_cm"],
                  offset_cm=0, configured_target_cm=BEFORE["configured_target_cm"], expected_feet_cm=BASE,
                  end=dict(feet_cm=BASE, surface=REF, radius_xy_cm=35, tolerance_z_cm=20))
    nav = Mock(spec=["locate", "update", "fixed_landing", "info"])
    nav.info = dict(**SCOPE, fixed_hook_revision=REV)
    nav.fixed_landing.return_value = dict(**nav.info, status="ok", hook_type=2, device=FIELD["device"],
                                          link_id=LINK, expected_surface=REF, offset_cm=0, landing_cm=BASE,
                                          expected_feet_cm=BASE, configured_target_cm=BEFORE["configured_target_cm"],
                                          aim_xyz_cm=BEFORE["aim_cm"], origin_cm=BEFORE["feet_cm"])
    nav.locate.side_effect = lambda p: dict(**SCOPE, status="ok", route_revision=1, requested_cm=p,
                                            surface=BEFORE["surface"] if p[2] < 32200 else REF)
    nav.update.side_effect = [dict(status="airborne", pending_link=LINK), dict(status="ok", route_revision=2)]
    session = Mock()
    trip = DeviceTravel(session, nav, check=lambda: None, devices=["SMHook"],
                        hook_map=index(tmp_path/"hook-map.json"), mode="estimated")
    trip.sampler = session.motion_sampler.return_value
    trip.sampler.now_ms.return_value = 106
    trip.sampler.sample.return_value = frame(BEFORE["feet_cm"], 2)
    trip.sampler.stream.return_value = [
        frame(BEFORE["feet_cm"], 3, grounded=False), frame(FIRST["feet_cm"], 4),
        *(frame(STOP["feet_cm"], n, idle=True) for n in (5, 6, 7)),
    ]
    route = dict(**nav.info, route_revision=1, segments=[dict(corridor=[BEFORE["surface"]]), action, {}])
    return trip, route, action, frame(BEFORE["feet_cm"], 1)


def test_manual_and_automatic_ids_are_ephemeral(replay, tmp_path):
    trip, _, action, state = replay
    assert selection(state, action, trip.index)
    prediction = forecast(state, action, trip.nav, trip.index)
    assert prediction["expected_feet_cm"] == BASE and prediction["offset_cm"] == 0
    assert prediction["link_id"] == LINK and prediction["prediction_only"]
    state["interaction"] = FIELD["demonstration"]["selected"]
    assert state["interaction"]["point_id"] != BEFORE["selected"]["point_id"]
    assert selection(state, action, trip.index)
    assert not selection(state, action, index(tmp_path/"ambiguous.json", duplicate=True))


@pytest.mark.parametrize("change", [dict(hook_type=3), dict(offset_cm=38), dict(to_surface=REF+1),
                                    dict(expected_feet_cm=[0, 0, 0]), dict(link_id=LINK[:-1]+"3"),
                                    dict(aim_xyz_cm=[0, 0, 0]), dict(setup_id=20084)])
def test_cannot_substitute_a_different_hook(replay, change):
    trip, _, action, state = replay
    assert not selection(state, {**action, **change}, trip.index)


@pytest.mark.parametrize("change", [dict(mesh_revision="old"), dict(fixed_hook_revision="old"),
                                    dict(offset_cm=38), dict(hook_type=3), dict(landing_cm=[0, 0, 0]),
                                    dict(status="unknown_connection"), dict(expected_surface=REF+1)])
def test_reprojection_mismatch_blocks_input(replay, change):
    trip, route, action, start = replay
    trip.nav.fixed_landing.return_value.update(change)
    with pytest.raises(TargetRuntimeError) as caught:
        trip.transfer(route, action, current=start)
    assert caught.value.code == "device_forecast_changed"
    trip.session.press_key.assert_not_called()


def test_observed_slide_replans_from_real_feet(replay):
    trip, route, action, start = replay
    result, settled, profiles = trip._cross(route, action, None, start, {}, False)
    trip.session.press_key.assert_called_once_with("f", presses=1)
    receipt, = trip.transfers
    assert receipt["first_ground_feet_cm"] == FIRST["feet_cm"]
    assert receipt["relocated"] and not receipt["check"]["position_ok"] and receipt["check"]["surface_ok"]
    assert receipt["slide_xy_cm"] == pytest.approx(FIELD["slide_xy_cm"])
    assert settled["pose"]["feet_xyz_cm"] == STOP["feet_cm"]
    assert result["route_revision"] == 2 and profiles is None
    trip.nav.update.assert_called_with(1, STOP["feet_cm"], grounded=True)
    assert dist(STOP["feet_cm"][:2], BASE[:2]) > 35
    assert FIELD["continuation"]["next_index_match"].endswith(":20043")


@pytest.mark.parametrize("why", ["wrong_landing", "wrong_height", "wrong_first", "wrong_surface", "over_slide"])
def test_contact_and_stop_must_both_be_supported(replay, why):
    trip, route, action, start = replay
    flights = trip.sampler.stream.return_value
    if why == "wrong_surface":
        locate = trip.nav.locate.side_effect
        trip.nav.locate.side_effect = lambda p: ({**locate(p), "surface": REF+1} if p == FIRST["feet_cm"] else locate(p))
    elif why == "wrong_first":
        flights[1]["pose"]["feet_xyz_cm"][0] -= 50
    elif why == "over_slide":
        flights[1]["pose"]["feet_xyz_cm"][0] += 22
    else:
        for s in flights[2:]:
            s["pose"]["feet_xyz_cm"][2 if why == "wrong_height" else 0] -= 100
    with pytest.raises(TargetRuntimeError) as caught:
        trip.transfer(route, action, current=start)
    assert caught.value.code == "device_landing_mismatch"
    trip.session.press_key.assert_called_once_with("f", presses=1)


def test_prompt_must_remain_unique_and_the_same_until_submission(replay):
    trip, route, action, start = replay
    trip.sampler.sample.return_value["interaction"]["evidence"]["count"] = 2
    with pytest.raises(TargetRuntimeError) as caught:
        trip.transfer(route, action, current=start)
    assert caught.value.code == "device_selection_changed"
    trip.session.press_key.assert_not_called()


def test_unknown_submission_cannot_be_retried(replay):
    trip, route, action, start = replay
    trip.session.press_key.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        trip.transfer(route, action, current=start)
    with pytest.raises(TargetRuntimeError) as caught:
        trip.transfer(route, action, current=start)
    assert caught.value.code == "device_stale"
    trip.session.press_key.assert_called_once_with("f", presses=1)
