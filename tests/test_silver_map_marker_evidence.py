"""Offline marker progress checks. No test talks to a game or writes a snapshot."""
import asyncio
from collections import Counter
import re

import pytest

from plans.silver_city.src.services import map_marker_evidence as evidence


@pytest.fixture(autouse=True)
def no_client(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("An unmocked marker query reached the bridge")

    monkeypatch.setattr(evidence.silver_chests, "exchange", unexpected)
    monkeypatch.setattr(evidence.silver_collections, "exchange", unexpected)


def test_main_world_only_including_current_materials_and_static_layers():
    markers = evidence.catalog()
    assert len(markers) == 3797
    assert all(p["world_id"] == 100 and p["uid"] == uid and p["display_name"]
               for uid, p in markers.items())
    assert Counter(p["layer"] for p in markers.values() if p["trackable"]) == {
        "pickups": 2824, "rumors": 129, "treasures": 357,
    }
    assert sum(p["category"] == "小罐螺" for p in markers.values()) == 77
    assert markers["pickups/100/1206010"]["category"] == "小罐螺"
    assert markers["pickups/100/1103002"]["category"] == "金枝槲寄生"
    static = [uid for uid, p in markers.items() if not p["trackable"]]
    assert "landmarks/100/11112401" in static and "treasures/100/303003" in static
    ignored = static + ["pickups/103/403001", "unknown"]
    assert evidence.progress(42, ignored) == dict.fromkeys(ignored)
    assert evidence.progress(42, []) == {}


@pytest.mark.parametrize(("flag", "status", "completed"), [
    ("1", "A", False), ("1", "L", False), ("1", "C", True), ("1", "D", True),
    ("0", "C", None), ("1", "?", None), ("1", "O", None), ("1", "", None),
])
def test_fresh_per_instance_completion_requires_matching_placement(monkeypatch, flag, status, completed):
    uid = "pickups/100/1103002"
    queries = []

    def exchange(pid, data, *, mutating, operation, **kwargs):
        assert pid == 42 and mutating is False and operation == "collection_progress"
        queries.append(data)
        assert b"1103002" in data
        return dict(ok=True, result=flag if len(queries) == 1 else status + "|")

    monkeypatch.setattr(evidence.silver_collections, "exchange", exchange)
    assert evidence.progress(42, [uid, uid]) == {uid: completed}
    assert len(queries) == 2
    assert "collected" not in evidence.catalog()[uid]
    assert "placement_match" not in evidence.catalog()[uid]


def test_package_sequence_includes_subworld_siblings_but_does_not_publish_them(monkeypatch):
    point = next(p for p in evidence.catalog().values() if p.get("sequence_id") == 1126089701)
    uid = point["uid"]
    counter = {(point["block_id"], point["sequence_id"]): (1, 18)}

    def capture(pid, pickups, rumors):
        assert not rumors and len(pickups) == 18
        assert sum(p["world_id"] == 103 for p in pickups) == 3
        return ["C" if p["uid"] == uid else "A" for p in pickups], counter

    monkeypatch.setattr(evidence.silver_collections, "capture", capture)
    assert evidence.progress(3, [uid]) == {uid: True}
    counter.clear()
    assert evidence.progress(3, [uid]) == {uid: None}


def test_rumor_reaching_is_not_observing(monkeypatch):
    uid = "rumors/100/10050009"
    state = "N"

    def capture(pid, pickups, rumors):
        assert len(pickups) == 1 and len(rumors) == 4
        states = ["A"] + [state if p["uid"] == uid else "N" for p in rumors]
        return states, {(100001001001, 1111001001): (int(state == "O"), 4)}

    monkeypatch.setattr(evidence.silver_collections, "capture", capture)
    assert evidence.progress(3, uid) == {uid: False}
    state = "O"
    assert evidence.progress(3, uid) == {uid: True}


def test_chests_require_removed_instance_and_matching_unambiguous_regional_counts(monkeypatch):
    basic, rare = "treasures/100/103000", "treasures/100/103047"
    counters = {(100001001001, i): n for i, n in enumerate([(1, 15), (0, 12), (0, 6), (1, 2), (0, 2)])}
    flag = "3"

    def read(pid, boxes):
        assert len(boxes) == 31
        return "".join(flag if b["uid"] in (basic, rare) else "1" for b in boxes), counters

    monkeypatch.setattr(evidence.silver_chests, "read_snapshot", read)
    assert evidence.progress(3, [basic, rare]) == {basic: True, rare: None}
    counters.clear()
    assert evidence.progress(3, [basic]) == {basic: None}
    flag = "1"
    assert evidence.progress(3, [basic]) == {basic: False}
    flag = "?"
    assert evidence.progress(3, [basic]) == {basic: None}


def test_read_failure_does_not_reuse_history_or_mask_independent_source(monkeypatch):
    def unavailable(*args):
        raise RuntimeError("not_ready")

    def chests(pid, boxes):
        return "1" * len(boxes), {}

    monkeypatch.setattr(evidence.silver_collections, "capture", unavailable)
    monkeypatch.setattr(evidence.silver_chests, "read_snapshot", chests)
    result = evidence.progress(3)
    assert len(result) == len(evidence.catalog())
    assert result["pickups/100/102044"] is None
    assert result["treasures/100/103000"] is False

    def stopped(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(evidence.silver_collections, "capture", stopped)
    with pytest.raises(asyncio.CancelledError):
        evidence.progress(3, ["pickups/100/102044"])


def test_full_batch_uses_only_read_operations_and_preserves_static_points(monkeypatch):
    calls = Counter()

    def exchange(pid, data, *, mutating, operation, **kwargs):
        assert pid == 42 and mutating is False
        calls[operation] += 1
        placements = len(re.findall(rb"[,{}]\{\d+,", data))
        if operation == "chest_progress":
            assert placements == 416
            return dict(ok=True, result="1" * placements + "|")
        assert operation == "collection_progress"
        if placements:
            return dict(ok=True, result="1" * placements)
        # Also includes three packages in the same exploration sequence but a
        # different world. Their flags must not shift the 129 observations.
        return dict(ok=True, result="A" * 2827 + "N" * 129 + "|")

    monkeypatch.setattr(evidence.silver_collections, "exchange", exchange)
    monkeypatch.setattr(evidence.silver_chests, "exchange", exchange)
    results = evidence.progress(42)
    assert Counter(results.values()) == {False: 3310, None: 487}
    assert calls == {"collection_progress": 10, "chest_progress": 1}
