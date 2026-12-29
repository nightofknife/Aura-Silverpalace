"""Synthetic ground sweeps and a fixed-walker replay. No live sessions."""
from math import dist
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.material_pass_path import build_pass_path, pass_validator
from plans.silver_city.src.services.navigation_time import MotionScorer


POINTS = [(0., 0., 0.), (400., 0., 0.), (800., 0., 0.), (1250., 0., 0.)]


class Map:
    def __init__(self):
        self.info = dict(map_id="SP_OW_Main", map_version="test", mesh_revision="mesh", walk_step_cm=35)
        self.ground_trace = Mock(side_effect=self.sweep)
        self.overrides = {}

    def sweep(self, revision, points):
        assert revision == 9 and 2 <= len(points) <= 161
        assert all(dist(a[:2], b[:2]) <= 80 for a,b in zip(points, points[1:]))
        result = dict(self.info, status="ok", route_revision=9, start_region=4, end_region=4,
                      heights_cm=[p[2] for p in points])
        result.update(self.overrides)
        return result


def test_chords_share_a_single_immutable_path_with_mesh_heights():
    nav = Map()
    nav.ground_trace.side_effect = lambda rev, rows: dict(
        nav.sweep(rev, rows), heights_cm=[p[0]/100 for p in rows])
    path = build_pass_path(nav, 9, POINTS, 4)
    assert path.includes_start and path.revision == 9 and path.walk_step_cm == 35
    assert path.points_cm == tuple((x,y,x/100) for x,y,_ in POINTS)
    assert len(path.heights_cm) == 3 and path.heights_cm[0][1] == .25
    assert [len(row) for row in path.heights_cm] == [17,17,19]


def test_longer_chord_has_no_gap_and_inconsistent_sweep_seams_fail():
    nav = Map()
    points = [(0,0,0),(4900,0,0)]
    path = build_pass_path(nav, 9, points, 4)
    first, second = [call.args[1] for call in nav.ground_trace.call_args_list]
    assert first[-1] == second[0] and len(path.heights_cm[0]) == 197
    nav.ground_trace.side_effect = [nav.sweep(9, first),
        dict(nav.sweep(9, second), heights_cm=[4.]*len(second))]
    assert build_pass_path(nav, 9, points, 4) is None


@pytest.mark.parametrize("bad", [
    dict(status="blocked"), dict(start_region=3), dict(end_region=True), dict(end_region=6),
    dict(heights_cm=[]), dict(heights_cm=[float("nan")]*17), dict(heights_cm=[False]*17),
    dict(heights_cm=[46]*17), dict(heights_cm=[0,38]+[0]*15),
])
def test_never_walk_without_a_valid_swept_profile(bad):
    nav = Map()
    nav.overrides.update(bad)
    assert build_pass_path(nav, 9, POINTS, 4) is None


@pytest.mark.parametrize("bad", [
    dict(status="discard_stale"), dict(route_revision=2), dict(mesh_revision="new mesh"),
    dict(map_version="later"), dict(map_id="dungeon"),
])
def test_changed_map_or_revision_aborts_instead_of_retrying_an_old_plan(bad):
    nav = Map()
    check = pass_validator(nav, build_pass_path(nav, 9, POINTS, 4), 4)
    nav.overrides.update(bad)
    with pytest.raises(TargetRuntimeError) as err:
        build_pass_path(nav, 9, POINTS, 4)
    assert err.value.code == "navigation_state_lost"
    with pytest.raises(TargetRuntimeError):
        check(9, POINTS[0], [[25,0,0,50,0,0]])


def test_transport_failure_is_not_downgraded_to_an_unwalkable_chord():
    nav = Map()
    nav.ground_trace.side_effect = TargetRuntimeError("material_session","session")
    with pytest.raises(TargetRuntimeError, match="session"):
        build_pass_path(nav, 9, POINTS, 4)


@pytest.mark.parametrize("bad", [
    (0,POINTS), (True,POINTS), (9,[]), (9,[POINTS[0]]), (9,[(0,0,0),(0,0,1)]),
    (9,[(0,0,0),(0,0,0)]), (9,[(0,0,0),(25,0,float("inf"))]),
])
def test_malformed_or_zero_length_route_is_not_swept(bad):
    nav = Map()
    assert build_pass_path(nav,*bad,4) is None
    nav.ground_trace.assert_not_called()


def test_validator_uses_actual_feet_and_checks_every_candidate_in_order():
    nav = Map()
    check = pass_validator(nav, build_pass_path(nav, 9, POINTS, 4), 4)
    nav.ground_trace.reset_mock()
    feet = [110.,0.,0.]
    wrong_direction = [100,0,0,90,0,0]
    too_far = [150,60,0,170,90,0]
    other_floor = [120,0,60,140,0,60]
    too_sparse = [220,0,0,230,0,0]
    valid = [130,5,1,160,0,2]
    assert check(8,feet,[valid]) == dict(status="discard_stale")
    assert check(9,feet,[[120,0,1]]) == dict(status="invalid_request")
    assert check(9,feet,[wrong_direction, too_far, other_floor, too_sparse, valid]) == dict(
        status="ok", index=4, heights_cm=[1,2], route_revision=9)
    nav.ground_trace.assert_called_once_with(9,[feet,[130,5,1],[160,0,2]])
    nav.overrides["end_region"] = 11
    assert check(9,feet,[valid]) == dict(status="blocked")


def test_validator_rejects_jump_across_a_parallel_return_leg():
    nav = Map()
    path = build_pass_path(nav,9,[(0,0,0),(600,0,0),(600,50,0),(0,50,0)],4)
    check = pass_validator(nav,path,4)
    assert check(9,(10,0,0),[[10,25,0,10,50,0]]) == dict(status="blocked")


def test_fixed_walker_does_not_release_at_intermediate_pickups():
    nav = Map()
    path = build_pass_path(nav,9,POINTS,4)
    observed = []
    def observe(controller,elapsed,feet,state):
        observed.append((feet[0],controller.release is not None))
        return True
    result = MotionScorer().replay(path, (0.,0.,0.,0.,0.,"Run"), traffic=observe)
    assert result["status"] == "reached" and any(released for x,released in observed)
    for station in (400,800):
        assert any(abs(x-station) <= 35 and not released for x,released in observed)
    assert not any(x < 800 and released for x,released in observed)
