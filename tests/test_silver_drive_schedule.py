"""No game I/O. Reproduce read and control timings from the PC v8 acceptance."""
from threading import Event, Thread
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from plans.silver_city.src.services.drive_command import Drive
from plans.silver_city.src.services.drive_controller import DriveController
from plans.silver_city.src.services.drive_schedule import ObservationSlots, next_forward_read


@pytest.mark.parametrize("duration,duplicate,expected", [
    (17., False, 50.), (50., False, 50.), (50.02, False, 50.02), (87., False, 87.),
    (155., False, 155.), (4., True, 10.), (22., True, 22.),
])
def test_no_extra_period_or_backlog(duration, duplicate, expected):
    assert next_forward_read(400., 400.+duration, 50., duplicate=duplicate) == pytest.approx(400.+expected)


def test_pc_read_overrun_rebases_while_the_watchdog_keeps_its_original_lease():
    now = [0.]
    stamp, offers, decisions = [], [], []

    class FakeInputs:
        def __init__(self, *_):
            self.released = False

        def start(self, end):
            pass

        def check(self):
            pass

        def stop(self):
            self.released = True

        def snapshot(self):
            return dict(keys_since_ms={}, forward=0.)

        def apply(self, cmd, *, decision, until_ms, **kwargs):
            decisions.append((now[0], until_ms))
            now[0] += 31.18 if len(decisions) == 2 else 10.

    io = NS(sampler=NS(now_ms=lambda: now[0]), check=lambda: None, forward_axis=True)
    ctl = DriveController(io, wait=lambda dt: now.__setitem__(0, now[0]+dt*1000),
                          observation_slots=NS(offer=offers.append))
    ctl.period = 50.
    ctl.log = NS(decide=lambda *a, **kw: 1)
    durations = iter((12., 68.406, 71.691, 7., 5.))

    def sample(_phase):
        at = now[0]
        stamp.append(at)
        dt = next(durations)
        now[0] += dt
        if len(stamp) == 4:  # duplicate clock, no control or renewal
            return None
        return dict(sample=dict(ms=at+dt/2), command=dict(direction_active=False, forward=0.),
                    support=dict(gait="run"), control={}, pose=dict(feet_xyz_cm=(10, 5, 8)))

    def steer(state, elapsed):
        if len(stamp) == 5:
            return None
        now[0] += 3.
        return Drive(forward=.9)

    ctl._sample = sample
    with patch("plans.silver_city.src.services.drive_controller.DriveInputs", FakeInputs):
        ctl._control(steer, 1000)
    assert ctl.inputs is None
    assert stamp == pytest.approx([0., 50., 152.586, 237.277, 247.277])
    assert len(decisions) == len(offers) == 3
    assert offers == pytest.approx([25., 0., 0.])
    for (when, due), start, dt in zip(decisions, stamp, (12., 68.406, 71.691)):
        assert due == pytest.approx(start + dt/2 + 150)
    assert decisions[2][0] < decisions[1][1]


def test_slots_use_recent_idle_time_and_never_queue_late_reads():
    now = [0.]
    window = ObservationSlots(clock=lambda: now[0])
    assert not window._ready(0., .09)
    assert window._ready(0., .1)
    now[0] = .05
    window.offer(35.)
    assert not window._ready(0., .05)
    now[0] = .097
    window.offer(25.)
    assert window._ready(0., .099)
    assert not window._ready(.099, .1)
    assert not window._ready(0., .109)
    now[0] = .121
    window.offer(0.)
    assert window._ready(0., .121)
    assert not window._ready(0., .149)
    assert window._ready(0., .156)
    window.close()
    assert not window.wait(0.)


def test_quitting_wakes_the_observer_without_waiting_for_the_next_control():
    slot = ObservationSlots(clock=lambda: 1.)
    started, done = Event(), Event()

    def wait():
        started.set()
        if not slot.wait(1.):
            done.set()

    t = Thread(target=wait, daemon=True)
    t.start()
    assert started.wait(1.)
    slot.close()
    t.join(timeout=1.)
    assert done.is_set() and not t.is_alive()
