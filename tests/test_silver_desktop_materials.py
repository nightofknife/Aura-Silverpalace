"""Private worker protocol tests with no window, game input or navigation process."""
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from desktop import materials, worker
from plans.aura_base.src.platform.contracts import TargetRuntimeError


def request(**args):
    return dict(command="materials", args=args)


def test_packaged_resource_check_validates_canonical_anchors(monkeypatch):
    assert materials.verify() == 319
    points = materials.collection.catalog()
    monkeypatch.setattr(materials.collection, "catalog", lambda: points[:-1])
    with pytest.raises(ValueError, match="视线数据"):
        materials.verify()


def row(target, gained, available=0, *, unknown=(), locked=()):
    return dict(target=target, initial=12, current=12+gained, gained=gained, available=available,
                shortage=max(0, target-gained), remaining={i: "not_visited" for i in range(available)},
                complete=gained >= target if target else not (available or unknown or locked),
                changed=list(range(gained)), unknown=list(unknown), locked=list(locked))


def report(stage, **items):
    collection = materials.collection
    return dict(stage=stage, complete=all(r["complete"] for r in items.values()),
                materials={collection.NAMES[collection.FIELDS[k]]: r for k, r in items.items()})


@pytest.fixture
def service(monkeypatch):
    session = MagicMock()
    session.target.binding.pid = 734
    session.target.is_foreground.return_value = session.target.is_minimized.return_value = False
    fake = SimpleNamespace(session=session, connect=Mock(return_value=session), collect=Mock(), inspect=Mock(),
                           send=Mock(), node=Mock(return_value="bundled-node"), cfg=object())
    monkeypatch.setattr(worker, "probe", lambda: dict(connected=True, pid=734))
    monkeypatch.setattr(worker, "config", lambda: fake.cfg)
    monkeypatch.setattr(worker, "send", fake.send)
    monkeypatch.setattr(worker, "runtime", Mock(side_effect=AssertionError("unrelated runtime")))
    monkeypatch.setattr(materials.SilverCityBridgeAdapter, "open_session", fake.connect)
    monkeypatch.setattr(materials.collection, "inspect_materials", fake.inspect)
    monkeypatch.setattr(materials.collection, "collect", fake.collect)
    monkeypatch.setattr(materials.training, "node_binary", fake.node)
    return fake


@pytest.mark.parametrize("args", [
    {}, None, [], {"core": 1}, {"core": "false"}, {"core": True, "preview": 1},
    {"sand": True, "sand_count": -1}, {"sand": True, "mistletoe_count": True},
    {"mistletoe": True, "mistletoe_count": 1.5}, {"core": True, "core_count": "4"},
    {"snail": True, "snail_count": 2**31}, {"core": True, "node": "custom"},
])
def test_reject_invalid_options_before_probing(monkeypatch, args):
    monkeypatch.setattr(worker, "probe", Mock(side_effect=AssertionError("must validate first")))
    with pytest.raises(ValueError):
        worker.execute(dict(command="materials", args=args))


def test_task_defaults_and_preview_never_start_navigation_or_collection(service):
    args = worker.check_input("materials", {"snail": True})
    assert args["snail_count"] == 0 and args["preview"] is False and args["sand"] is False
    service.inspect.return_value = report("preview", snail=row(0, 0, 3, unknown=[88]), core=row(4, 0, 1))
    kind, data = worker.run_one(request(snail=True, core=True, core_count=4, preview=True), Event())
    assert kind == "result" and data["preview"] and "未执行采集" in data["message"]
    assert set(data["materials"]) == {"snail", "core"}
    assert data["materials"]["snail"]["unknown"] == 1
    assert data["materials"]["core"]["current"] == 12
    service.connect.assert_called_once_with(service.cfg)
    service.inspect.assert_called_once_with(service.session, {41030003: 4, 41030004: 0})
    service.node.assert_not_called()
    service.collect.assert_not_called()
    service.session.close.assert_called_once()


@pytest.mark.parametrize("foreground,minimized", [(True, False), (False, False), (False, True)])
def test_multiple_targets_progress_and_extra_credit(service, foreground, minimized):
    service.session.target.is_minimized.return_value = minimized
    service.session.target.is_foreground.return_value = foreground
    def collect(session, targets, *, node, on_progress):
        assert session is service.session and targets == {41030001: 4, 41030002: 0}
        assert node == "bundled-node"
        live = report("walking", mistletoe=row(4, 2, 6), sand=row(0, 0, 1))
        live.update(item=41030001, point_id=1103008, uid="secret", coordinates=[1, 2, 3])
        on_progress(live)
        return report("finished", mistletoe=row(4, 5, 2), sand=row(0, 1))

    service.collect.side_effect = collect
    kind, data = worker.run_one(request(mistletoe=True, mistletoe_count=4, sand=True), Event())
    assert kind == "result" and data["complete"] and not data["preview"]
    assert "已达标" in data["message"]
    assert data["materials"]["mistletoe"]["gained"] == 5
    assert data["materials"]["sand"]["target"] == 0
    service.send.assert_called_once()
    assert service.send.call_args.args == ("progress",)
    update = service.send.call_args.kwargs
    assert "前往采集点" in update["message"] and update["point_id"] == 1103008
    assert update["materials"]["mistletoe"]["shortage"] == 2
    assert "secret" not in json.dumps(update) and "coordinates" not in update
    service.inspect.assert_not_called()
    service.session.close.assert_called_once()


@pytest.mark.parametrize("counts,code,summary", [
    (row(4, 3), "material_shortage", "还差 1 个"),
    (row(0, 3, 2), "material_incomplete", "剩余 2 处"),
    (row(0, 2, unknown=[97], locked=[98]), "material_incomplete", "待确认 1 处"),
])
def test_shortage_and_partial_clear_are_not_success_or_retried(service, counts, code, summary):
    service.collect.return_value = report("finished", core=counts)
    kind, data = worker.run_one(request(core=True, core_count=counts["target"]), Event())
    assert kind == "error" and data["code"] == code and not data["complete"]
    assert "未达标" in data["message"] and summary in data["materials"]["core"]["summary"]
    service.collect.assert_called_once()
    service.session.close.assert_called_once()


@pytest.mark.parametrize("preview", [True, False])
def test_changed_pid_closes_session_before_inspection_or_movement(service, preview):
    service.session.target.binding.pid += 1
    kind, data = worker.run_one(request(core=True, preview=preview), Event())
    assert kind == "error" and "进程已变化" in data["message"] and data["materials"] == {}
    service.inspect.assert_not_called()
    service.collect.assert_not_called()
    service.session.close.assert_called_once()


def test_input_failure_prefers_more_recent_confirmed_progress_without_retry(service):
    def fail(*_, on_progress, **kwargs):
        on_progress(report("checked", core=row(4, 1)))
        raise TargetRuntimeError("input_result_unknown", "sensitive diagnostics",
                                 dict(progress=report("interrupted", core=row(4, 2))))

    service.collect.side_effect = fail
    kind, data = worker.run_one(request(core=True, core_count=4), Event())
    assert kind == "error" and data["code"] == "input_result_unknown"
    assert not data["complete"] and data["materials"]["core"]["shortage"] == 2
    assert "sensitive diagnostics" not in json.dumps(data)
    service.collect.assert_called_once()
    service.session.close.assert_called_once()


def test_stop_preserves_latest_receipt_and_cannot_leak_into_another_request(service):
    stop = Event()

    def cancel(*_, on_progress, **kwargs):
        stop.set()
        on_progress(report("checked", core=row(4, 3)))
        pytest.fail("cooperative stop was ignored")

    service.collect.side_effect = cancel
    req = request(core=True, core_count=4)
    kind, data = worker.run_one(req, stop)
    assert kind == "stopped" and data["materials"]["core"]["gained"] == 3
    assert data["stage"] == "interrupted" and not data["complete"]
    kind, data = worker.run_one(req, stop)
    assert kind == "stopped" and data["materials"] == {}
    service.collect.assert_called_once()
    service.session.close.assert_called_once()


def test_real_clear_report_distinguishes_no_route_from_confirmed_inventory(service):
    collection = materials.collection
    item = collection.FIELDS["sand"]
    point = collection.Point(91, item, (1, 0, 0), 1, 1, 1)
    state = collection.Snapshot(1, (0, 0, 0), {item: 7}, {point.id: "A"})

    def collect(session, targets, *, node, on_progress):
        return collection.harvest([point], targets, lambda: state, lambda *_: "navigation_no_route",
                                  on_progress=on_progress)

    service.collect.side_effect = collect
    kind, data = worker.run_one(request(sand=True), Event())
    assert kind == "error" and data["code"] == "material_incomplete"
    result = data["materials"]["sand"]
    assert result["remaining"] == result["unrouted"] == 1 and result["gained"] == 0
    assert "暂无路线" in result["summary"]
    # The service owns alternate approaches. The worker starts exactly one pass.
    stages = [call.kwargs["stage"] for call in service.send.call_args_list]
    assert stages.count("start") == 1 and stages[:2] == ["start", "planning"] and stages[-1] == "checked"
    service.collect.assert_called_once()


def test_four_materials_only_revisit_unsatisfied_items_and_allow_extra_pickups(service):
    m = materials.collection
    a, b, c, d = m.NAMES
    points = [m.Point(i, item, (i, 0, 0), 1, 1, 1) for i, item in enumerate((a, b, c, d, a, b))]
    def snap(flags, gains):
        return m.Snapshot(7, (0, 0, 0), {k: 10+g for k, g in zip(m.NAMES, gains)}, dict(enumerate(flags)))
    sequence = iter([snap("AAAAAA", (0, 0, 0, 0)), snap("CADACA", (2, 0, 1, 0)),
                     snap("CDDACA", (2, 1, 1, 0)), snap("CDDCCA", (2, 1, 1, 1)),
                     snap("CDDCCD", (2, 2, 1, 1))])
    visits = []
    def run(session, targets, *, node, on_progress):
        assert targets == {a: 1, b: 2, c: 1, d: 0}
        return m.harvest(points, targets, sequence.__next__, lambda p, *_: visits.append(p.id),
                         on_progress=on_progress)
    service.collect.side_effect = run
    kind, data = worker.run_one(request(mistletoe=True, mistletoe_count=1, sand=True, sand_count=2,
                                        core=True, core_count=1, snail=True), Event())
    assert kind == "result" and data["complete"]
    assert visits == [0, 1, 3, 5]
    assert {k: r["gained"] for k, r in data["materials"].items()} == dict(mistletoe=2, sand=2, core=1, snail=1)
    assert data["materials"]["snail"]["remaining"] == 0


def test_long_preflight_reports_prediction_count_without_claiming_a_pickup(service):
    def run(session, targets, *, node, on_progress):
        on_progress(dict(report("predicting", sand=row(4, 1, 5)), prediction=8))
        return report("finished", sand=row(4, 1, 5))
    service.collect.side_effect = run
    kind, data = worker.run_one(request(sand=True, sand_count=4), Event())
    update = service.send.call_args.kwargs
    assert "第 8 条候选路线" in update["message"]
    assert kind == "error" and data["materials"]["sand"]["shortage"] == 3


@pytest.mark.parametrize("code", ["movement_interrupted", "bridge_foreground_conflict", "window_not_visible"])
def test_manual_cancel_keeps_progress_when_exception_detail_is_incomplete(service, code):
    def cancel(*_, on_progress, **kwargs):
        on_progress(report("checked", core=row(4, 3)))
        raise TargetRuntimeError(code, "Manual cancellation.", {"progress": {}})

    service.collect.side_effect = cancel
    kind, data = worker.run_one(request(core=True, core_count=4), Event())
    assert kind == "stopped" and "已停止" in data["message"]
    assert data["materials"]["core"]["shortage"] == 1
    service.collect.assert_called_once()
    service.session.close.assert_called_once()


def test_changed_target_never_launches_node(service):
    service.session.target.binding.pid = -1
    kind, data = worker.run_one(request(core=True), Event())
    assert kind == "error" and not data["materials"]
    service.node.assert_not_called()
    service.collect.assert_not_called()
    service.session.close.assert_called_once()
