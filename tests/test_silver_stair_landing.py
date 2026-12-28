"""A surveyed landing joins two known corridors, never an arbitrary gap."""
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import stair_landing as stairs, stair_observation as observation


def test_only_surveyed_floor_with_matching_mesh_may_be_offered():
    nav = Mock(info=dict(map_id="SP_OW_Main", mesh_revision=stairs._MESH))

    def anchor(p, **options):
        return dict(status="ok", feet_cm=p, region=stairs._UPPER if p[2] > 33000 else stairs._LOWER)

    nav.locate.side_effect = anchor
    result, = stairs.approaches(nav, stairs._MARKER)
    assert result["landing"] == "watch_north"
    assert result["goal_cm"][0] == stairs._MARKER[0]+130
    assert result["goal_cm"][2] > result["stage_cm"][2]+1000
    assert stairs.approaches(nav, [*stairs._MARKER[:2], 32400]) == []
    nav.locate.side_effect = lambda p, **_: dict(status="ok", feet_cm=p, region=31)
    assert stairs.approaches(nav, stairs._MARKER) == []
    nav.info["mesh_revision"] = "changed"
    assert stairs.approaches(nav, stairs._MARKER) == []
    with pytest.raises(TargetRuntimeError):
        stairs.cross_landing(None, nav, "watch_north", check=lambda: None)


def test_floor_samples_use_bounded_local_reads_and_all_must_match(monkeypatch):
    samples = [(116192.62, 115371.9, 32435.29)] + [
        stairs._STAIRS[0].point(a, b) for a in range(-150, 151, 50) for b in range(-150, 151, 50)
    ]
    rows = ["32433.14,1.0000"] + ["32796.51,1.0000"]*48 + ["32799.25,1.0000"]
    sizes = iter((24, 24, 2))
    calls = []
    def exchange(pid, request, **kwargs):
        assert pid == 12 and not kwargs["mutating"]
        assert request.count(b"\n") == 1 and len(request) < 8192
        assert b"LineTraceSingleForObjects" in request and b"WorldStatic" in request
        size = next(sizes)
        calls.append(size)
        value = "|".join(rows[:size])
        del rows[:size]
        return dict(pid=12, generation=7, ok=True, result=value)

    monkeypatch.setattr(observation.bridge_io, "exchange", exchange)
    observation.check_support(12, 7, samples, lambda: None)
    assert calls == [24, 24, 2] and not rows


@pytest.mark.parametrize("result", ["miss", "NaN,1", "32799.2,0.6", "32430,1", "32799.2,1|miss"])
def test_no_inferred_floor_on_missing_sloped_or_wrong_level_read(monkeypatch, result):
    reply = dict(pid=12, generation=7, ok=True, result=result)
    monkeypatch.setattr(observation.bridge_io, "exchange", lambda *a, **kw: reply)
    with pytest.raises(TargetRuntimeError) as err:
        observation.check_support(12, 7, [stairs._STAIRS[0].point(0, 0)], lambda: None)
    assert err.value.code == "navigation_landing_unverified"


def test_wrong_session_is_rejected_and_never_starts_walk(monkeypatch):
    mock = Mock(return_value=dict(pid=12, generation=8, ok=True, result="32799.2,1"))
    monkeypatch.setattr(observation.bridge_io, "exchange", mock)
    with pytest.raises(TargetRuntimeError):
        observation.check_support(12, 7, [stairs._STAIRS[0].point(0, 0)], lambda: None)
    assert mock.call_count == 1
