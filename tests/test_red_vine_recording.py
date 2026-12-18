"""Synthetic recording timeline only. Never opens a window or encoder."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from tools import red_vine_capture as capture, red_vine_overlay as overlay


@pytest.fixture
def viewer(monkeypatch, tmp_path):
    # The font itself is platform dependent. Preserve RGB blending and verify
    # exactly which text reaches the tag renderer on every presentation frame.
    labels = []

    def tag(text, size, dark=False):
        labels.append(text)
        color = overlay.INK if dark else overlay.MINT
        return np.full((size, 60, 4), color + (255,), dtype=np.uint8)

    monkeypatch.setattr(overlay, "tag", tag)
    live = Mock()
    live._request.return_value = "640,360;100,90,200,90,200,180,100,180"
    o = overlay.Overlay(NS(live=live), tmp_path)
    o.level = 105
    o.video = capture.Video(None, tmp_path / "unused.mp4", o)
    frame = NS(raw="frame", campaign=NS(round_id=10502))
    o.before_hand("stamp", frame.campaign)
    assert o.rid == 10502 and not live._request.called
    return o, frame, labels


def picture(i, background=35, obj=100):
    image = np.full((360, 640, 3), background, dtype=np.uint8)
    image[90:180, 100:200] = obj
    image[0, 0] = i
    return image


def marked(image):
    return tuple(image[90, 150]) == overlay.MINT


def test_show_and_capture_never_wait_for_each_other(viewer, monkeypatch):
    o, frame, labels = viewer
    out = []
    v = o.video
    proc = NS(stdin=NS(write=lambda b: out.append(np.asarray(b).reshape(360, 640, 3).copy())),
              poll=lambda: None)
    clock = NS(t=0.)
    monkeypatch.setattr(capture, "monotonic", lambda: clock.t)

    def wait(delay):
        assert delay == pytest.approx(1/24)
        if v.frames == 15:
            o.show(frame, "出牌", {("hand", 0): .765})
            assert v.frames == 15
        clock.t += delay
        return v.frames == 26

    def stream(generation, expected_session_id):
        i = generation + 1
        assert expected_session_id == 447 and i == v.frames
        # A cut at frame 7, then card replacement on the same panel at
        # frame 18. Reappearance of the old card must not reactivate a box.
        rgb = picture(i, background=190 if i < 7 else 35, obj=210 if i == 18 else 100)
        return dict(generation=i, session_id=447, capture=NS(image=rgb))

    v._stop = NS(wait=wait, is_set=lambda: False)
    initial = NS(frame_generation=0, frame_id="447:0")
    v._record(proc, NS(capture_stream_frame=stream), initial, picture(0), picture(0))
    assert v.frames == len(out) == 26
    assert [rgb[0, 0, 0] for rgb in out] == list(range(26))
    assert [i for i, rgb in enumerate(out) if marked(rgb)] == list(range(7, 18))
    assert labels.count("76.5%") == 11
    assert o.live.log.call_args.args[0]["frame"] == 15
    assert o.live._request.call_count == 1
    assert "Broadcast" not in o.live._request.call_args.args[0]


def test_interrupted_capture_flushes_pending_decision_once(viewer, monkeypatch):
    o, frame, labels = viewer
    v = o.video
    output = []
    proc = NS(stdin=NS(write=lambda b: output.append(bytes(b))), poll=lambda: None)
    source = picture(0)
    monkeypatch.setattr(capture, "monotonic", lambda: 0.)
    v._stop = NS(wait=lambda _: False, is_set=lambda: False)

    def stream(generation, expected_session_id):
        if v.frames == 5:
            o.show(frame, "购买", {("item", 2): .35})
            raise RuntimeError("capture ended")
        return None

    with pytest.raises(RuntimeError, match="capture ended"):
        v._record(proc, NS(capture_stream_frame=stream),
                  NS(frame_generation=0, frame_id="1:0"), source, source)
    assert len(output) == v.frames == 5 and labels.count("35.0%") == 4
    assert output[0] == source.tobytes() and not marked(source)


def test_no_bleed_into_repeated_frames_or_other_level(viewer):
    o, frame, _ = viewer
    source = picture(1)
    buffer = o.recording_buffer(24, source.nbytes)
    assert buffer.limit <= 14 and buffer.limit * source.nbytes <= (40 << 20)
    frames = []
    for i in range(30):
        if i == 8:
            o.video.frames = i
            o.show(frame, "出牌", {("hand", 0): .34})
        if i == 10:
            o.level = 106
        buffer.append(source, i)
        if len(buffer) > buffer.limit:
            frames.append(buffer.pop())
    while buffer:
        frames.append(buffer.pop())
    assert [i for i, rgb in enumerate(frames) if marked(rgb)] == list(range(10))
    assert not marked(source)


def test_two_decisions_can_share_one_original_frame(viewer):
    o, frame, labels = viewer
    image = picture(1)
    b = o.recording_buffer(24, image.nbytes)
    for i in range(3):
        b.append(image, i)
    o.video.frames = 3
    o.show(frame, "结束选购", {("next", 0): .51})
    o.live._request.return_value = "640,360;300,90,400,90,400,180,300,180"
    o.show(frame, "调序", {("joker", 0): .822})
    b.finish()
    result = b.pop()
    assert marked(result) and tuple(result[90, 350]) == overlay.MINT
    assert "51.0%" in labels and "82.2%" in labels
