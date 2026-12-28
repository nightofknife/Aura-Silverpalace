"""Travel to skill dungeons. Check both marker gates against the same 4 cm radius."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from plans.silver_city.src.services.device_navigation import selection, forecast
from plans.silver_city.src.services.interaction_landing import predict_landing
from plans.silver_city.src.services.interaction_state import parse_interaction
from test_silver_device_travel import FIELD, FORECAST, GOAL, SCOPE, segment, world


@pytest.mark.parametrize("dx,dy,ok", [(0, 0, True), (4, 0, True), (0, -4, True), (3, 2, True),
                                          (4.001, 0, False), (3, 3, False), (4, 1, False)])
def test_ascent_marker_is_radial_and_uses_both_gates(dx, dy, ok):
    state = world()
    action = segment()
    x, y = action["aim_xyz_cm"][:2]
    trigger = [x, y, FIELD["trigger_cm"][2]]
    link = dict(kind="SMRapidAscent", link_id=FORECAST["link_id"], landing_cm=GOAL, to_surface=6683908,
                source_trigger=dict(instance_id=30145, interacting_object_id=241503101, xyz_cm=trigger),
                source_landing=dict(instance_id=30145, interacting_object_id=241503101,
                                    xyz_cm=FORECAST["configured_target_cm"]))
    connections = dict(**SCOPE, status="ok", links=[link])
    nav = SimpleNamespace(info=SCOPE, connections=lambda _: connections)
    state["interaction"]["evidence"].update(x=x+dx, y=y+dy)
    assert bool(selection(state, action)) is ok
    assert bool(predict_landing(state, connections)) is ok
    assert bool(forecast(state, action, nav)) is ok
    changed = deepcopy(state)
    changed["interaction"]["setup_id"] += 1
    assert selection(changed, action) is None
    assert predict_landing(changed, connections) is None


def test_70002_precision_preserved_and_conflicts_rejected():
    text = ("I\t1\tnormal=t\tblocked=f\thidden=f\tcurrent=-1\tcache=t\ttick=t\tbusy=f\thas=t"
            "\tmenu=t\tinstance=-\tcount=1\tunique=488\tx=67607\ty=65739\tx1000=67607467\ty1000=65738927\tend")
    sample = parse_interaction(text)
    assert (sample["x"],sample["y"]) == (67607.467,65738.927)
    assert parse_interaction(text.replace("x1000=67607467", "x1000=67608467")) is None
    assert parse_interaction(text.replace("y1000=65738927\t", "")) is None
