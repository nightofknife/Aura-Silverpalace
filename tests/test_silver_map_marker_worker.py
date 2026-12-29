"""Exercise the private JSON-lines protocol and real marker loop with no game."""
import json
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from desktop import markers, worker
from packages.aura_core.scheduler.operation_scope import current_operation_scope


VIEW = dict(categories=["迷失包裹"], district="", priority="", follow=False)
FOLLOW = dict(VIEW, district="莫戈街", follow=True, priority="pickups/100/403001")


def request(command="markers", run_id="map", **extra):
    if command in ("markers", "markers_update"):
        extra.setdefault("args", VIEW)
    return json.dumps(dict(command=command, run_id=run_id, **extra))


def start(**kwargs):
    bound = dict(game_pid=13, game_started=621355968020000000, host_pid=25, host_started=621355968010000000)
    return request(**(bound | kwargs))


@pytest.fixture
def pipe(monkeypatch):
    # The reader consumes one scripted command at a time. Give the sampler
    # exactly one tick when a group of commands has been consumed.
    replies, ticks = Queue(), Queue()
    game = SimpleNamespace(pid=13, name=lambda: "SilverPalaceClient-Win64-Shipping.exe", create_time=lambda: 2)
    host = SimpleNamespace(pid=25, name=lambda: "AuraHost.exe", create_time=lambda: 1)
    monkeypatch.setattr(psutil, "Process", {13: game, 25: host}.__getitem__)
    monkeypatch.setattr(worker, "print", lambda line, **kw: replies.put(json.loads(line)), raising=False)
    monkeypatch.setattr(worker.training, "catalog", lambda: [])
    monkeypatch.setattr(worker, "probe", Mock(side_effect=AssertionError("unexpected live probe")))
    monkeypatch.setattr(worker.SilverCityWindow, "create", Mock(side_effect=AssertionError("no game window")))
    frame = dict(sample=dict(generation=7, center_source="player"), quality="ready",
                 pose=dict(feet_xyz_cm=[1000, 1500, 3000], character_yaw=48),
                 control=dict(context="world", local_pawn=True, can_move=True),
                 world=dict(map_id="SP_OW_Main"), support=dict(grounded=True))
    sampler, routes = Mock(), Mock()
    sampler.sample.return_value = frame
    routes.start.return_value = False
    monkeypatch.setattr(markers, "MotionReader", Mock())
    monkeypatch.setattr(markers, "MotionSampler", lambda reader: sampler)
    monkeypatch.setattr(markers, "Routes", lambda: routes)
    monkeypatch.setattr(markers, "read_pins", Mock(side_effect=AssertionError("no game queries")))
    monkeypatch.setattr(markers.evidence, "progress", lambda pid, uids: dict.fromkeys(uids, False))
    monkeypatch.setattr(markers, "sleep", lambda seconds: ticks.get(timeout=5))

    def take(kind):
        reply = replies.get(timeout=5)
        assert reply["type"] == kind, reply
        return reply

    def serve(lines):
        monkeypatch.setattr(worker.sys, "stdin", lines)
        try:
            worker.serve()
        finally:
            # EOF requests cancellation. Allow the loop to see it even if an
            # assertion failed in the middle of the command stream.
            ticks.put(None)

    return SimpleNamespace(serve=serve, take=take, tick=lambda: ticks.put(None),
                           sampler=sampler, routes=routes, replies=replies)


def test_follow_switches_only_apply_to_matching_marker_run(pipe):
    def commands():
        assert "markers" in pipe.take("ready")["capabilities"]
        yield start()
        first = pipe.take("progress")
        assert (first["revision"], first["phase"], first["total"]) == (0, "marker_view", 145)
        assert first["player"] == [1000, 1500, 3000] and first["yaw"] == 48
        yield start(command="pose", run_id="other")
        assert pipe.take("busy")["run_id"] == "other"
        yield request("markers_update", run_id="old", revision=9)
        yield request("stop", run_id="old")
        yield request("markers_update", args=FOLLOW, revision=2)
        yield request("markers_update", args=VIEW, revision=1)
        yield request("markers_update", args=VIEW, revision=2)
        pipe.tick()
        follow = pipe.take("progress")
        assert (follow["revision"], follow["phase"]) == (2, "planning")
        assert 0 < follow["total"] < first["total"]
        yield request("markers_update", args=VIEW, revision=3)
        pipe.tick()
        view = pipe.take("progress")
        assert (view["revision"], view["phase"], view["total"]) == (3, "marker_view", 145)
        yield request("stop")
        yield request("markers_update", args=FOLLOW, revision=4)
        pipe.tick()
        stop = pipe.take("stopped")
        assert not stop.get("needs_review") and "标注" in stop["message"]
        for seq, row in enumerate((first, follow, view, stop), start=1):
            assert (row["seq"], row["run_id"], row["task"]) == (seq, "map", "markers")
        yield request("markers_update", revision=5)

    pipe.serve(commands())
    assert pipe.replies.empty()
    assert pipe.sampler.sample.call_count == 3
    assert markers.MotionReader.call_args.args[0] == 13
    pipe.routes.start.assert_called_once()
    pipe.routes.close.assert_called_once()
    worker.SilverCityWindow.create.assert_not_called()


def test_marker_update_cannot_reconfigure_another_command(pipe, monkeypatch):
    def status():
        worker.send("progress", message="probe")
        markers.sleep(0)
        current_operation_scope().checkpoint()
        return dict(connected=True)

    monkeypatch.setattr(worker, "probe", status)

    def commands():
        pipe.take("ready")
        yield request("status", run_id="status")
        assert pipe.take("progress")["message"] == "probe"
        yield request("markers_update", run_id="status", args=FOLLOW, revision=10)
        pipe.tick()
        assert pipe.take("result")["connected"] is True
        yield start(run_id="next")
        first = pipe.take("progress")
        assert (first["run_id"], first["seq"], first["revision"]) == ("next", 1, 0)

    pipe.serve(commands())
    # Closing stdin after the first marker frame cooperatively stops that run.
    stopped = pipe.take("stopped")
    assert (stopped["run_id"], stopped["seq"]) == ("next", 2)
    pipe.routes.close.assert_called_once()
    assert pipe.replies.empty()


@pytest.mark.parametrize("update", [
    dict(revision=True), dict(revision=0), dict(revision=1, args=dict(FOLLOW, auto_teleport=True)),
    dict(revision=1, args=dict(VIEW, categories=["不存在"])),
    dict(revision=1, args=dict(VIEW, district="莫戈街", zone="哨区")),
])
def test_bad_current_update_cancels_without_another_sample(pipe, update):
    def commands():
        pipe.take("ready")
        yield start()
        assert pipe.take("progress")["revision"] == 0
        yield request("markers_update", **update)
        pipe.tick()
        assert pipe.take("stopped")["seq"] == 2

    pipe.serve(commands())
    pipe.sampler.sample.assert_called_once()
    pipe.routes.close.assert_called_once()


@pytest.mark.parametrize("invalid", [
    dict(run_id=None), dict(game_started=0), dict(host_started=0),
    dict(args=dict(FOLLOW, follow=1)), dict(args=dict(auto_dodge=True)),
])
def test_requires_matching_process_instances_run_id_and_marker_arguments(pipe, invalid):
    def commands():
        pipe.take("ready")
        yield start(**invalid)
        assert pipe.take("error")["code"] == "ValueError"

    pipe.serve(commands())
    markers.MotionReader.assert_not_called()
