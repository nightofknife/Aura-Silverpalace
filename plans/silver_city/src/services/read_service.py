"""One producer per bound session. Consumers never acquire an input/operation mutex."""
from __future__ import annotations

from collections import Counter, OrderedDict, deque
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, fields, is_dataclass
from math import isfinite
from threading import Condition, RLock, Thread, current_thread
from time import monotonic_ns
from types import MappingProxyType

_MS = 1_000_000
_SECOND = 1_000_000_000


class _Deadline:
    """An interruptible per-worker timer. Never change the global Windows timer period."""
    def __init__(self):
        self.timer = self.pulse = None
        try:
            import win32event as event
        except ImportError:
            return
        try:
            self._event = event
            self.timer = event.CreateWaitableTimerEx(
                None, None, event.CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, event.TIMER_ALL_ACCESS)
            self.pulse = event.CreateEvent(None, False, False, None)
        except (AttributeError, OSError, event.error):
            self.close()

    def wake(self):
        if self.pulse is not None:
            self._event.SetEvent(self.pulse)

    def wait(self, condition, remaining):
        if remaining <= 0:
            return
        if self.pulse is None:
            condition.wait(remaining / _SECOND)
            return
        event = self._event
        # The caller holds the scheduler condition exactly once. Arm under
        # that lock so a reconfiguration cannot lose a wake-up.
        event.ResetEvent(self.pulse)
        event.SetWaitableTimer(self.timer, -max(1, remaining // 100), 0, None, None, False)
        condition.release()
        try:
            event.WaitForMultipleObjects((self.pulse, self.timer), False, event.INFINITE)
        finally:
            condition.acquire()

    def close(self):
        for handle in (self.pulse, self.timer):
            if handle is not None:
                handle.Close()
        self.pulse = self.timer = None


def _millis(value, *, positive=False):
    if type(value) not in (float, int) or not isfinite(value) or not 0 <= value <= 86_400_000:
        raise ValueError("Expected a finite time in milliseconds (up to one day).")
    if positive and value <= 0:
        raise ValueError("Expected a positive time.")
    return int(value * _MS)


def freeze(value):
    """Detach all mutable containers, including nested lists and material flags."""
    if value is None or type(value) in (bool, int, str, float, bytes):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(freeze, value))
    if is_dataclass(value) and not isinstance(value, type):
        return MappingProxyType({f.name: freeze(getattr(value, f.name)) for f in fields(value)})
    raise TypeError(f"Unsupported observation type {type(value).__name__}")


def mutable(value):
    """Return a private copy for a legacy consumer. The cache never escapes."""
    if isinstance(value, Mapping):
        return {k: mutable(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [mutable(v) for v in value]
    return value


@dataclass(frozen=True, slots=True)
class Identity:
    pid: int
    generation: int
    client_version: str
    created_ns: int


@dataclass(frozen=True, slots=True)
class Topic:
    number: int
    max_age_ms: int
    priority: int = 1
    # A change counter can ignore clocks, sequence numbers and similar noise.
    change_key: object = None
    # Selectors that read the same game clock must not immediately catch up
    # by rereading the tick they just returned.
    clock_group: str | None = None


@dataclass(frozen=True, slots=True)
class Observation:
    data: object
    game_s: float | None
    map_id: str | None
    complete: bool = True
    reason: str | None = None
    # Optional compact payload for specialised cross-process codecs.
    wire: object = None


@dataclass(frozen=True, slots=True)
class Timing:
    queue_ms: float
    acquire_ms: float
    parse_ms: float
    transfers: tuple


@dataclass(frozen=True, slots=True)
class Snapshot:
    topic: str
    identity: Identity
    epoch: int
    seq: int
    revision: int
    sampled_ns: int
    published_ns: int
    value: Observation
    timing: Timing

    @property
    def age_ms(self):
        return (monotonic_ns() - self.sampled_ns) / _MS

    @property
    def data(self):
        return self.value.data

    @property
    def complete(self):
        return self.value.complete


class BindingChanged(RuntimeError):
    """A bound collector may not follow the target to a different process/session."""


class Subscription:
    def __init__(self, service, name, token):
        self._service, self.name, self._token = service, name, token

    def close(self):
        self._service.unsubscribe(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class ReadService:
    """Bounded latest-only scheduling with one read-only source.

    The source supplies a static topic catalog, identity, select(due), and
    collect(names). select chooses one compatible group, with the first topic
    mandatory. collect returns (observations, transfers). No implicit retries.
    """
    def __init__(self, source, *, fence=None):
        self.source, self.identity = source, source.identity
        self.topics = MappingProxyType(dict(source.topics))
        if not self.topics or len({s.number for s in self.topics.values()}) != len(self.topics):
            raise ValueError("Need unique topic IDs.")
        for name, spec in self.topics.items():
            if not name or type(spec.number) is not int or not 1 <= spec.number <= 65535:
                raise ValueError("Invalid topic registration.")
            _millis(spec.max_age_ms, positive=True)
        self._fence = fence or (lambda: (0, 0))
        self._seen_fence = 0
        self._cv = Condition()
        self._config_lock = RLock()
        self._configs = OrderedDict()
        self._subscriptions = {k: {} for k in self.topics}
        self._period = {}
        self._due = {}
        self._demand = {k: {} for k in self.topics}
        self._inflight = ()
        self._latest = {}
        self._seq, self._revision, self._invalid = Counter(), Counter(), Counter()
        self._counts = {k: Counter() for k in self.topics}
        self._recent = deque(maxlen=512)
        self._links = {}
        self._worker = None
        self._deadline = None
        self._closed = False
        self._failure = None
        self._level = None
        self._game_s = None
        self._not_before = {}
        self._epoch = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def closed(self):
        return self._closed

    def revoke_exports(self):
        """Fast invalidation for the input owner. Never acquire the collection lock here."""
        for link in tuple(self._links.values()):
            link.invalidate()

    def _sync(self):
        if not self._failure and self.source.identity != self.identity:
            self._failure = "Source changed."
            self._latest.clear()
            self.revoke_exports()
            self._cv.notify_all()
        fence, busy = self._fence()
        if fence > self._seen_fence or busy:
            self._seen_fence = fence
            for k, frame in tuple(self._latest.items()):
                if busy or frame.sampled_ns <= fence:
                    self._latest.pop(k)
                    if k in self._links:
                        self._links[k].invalidate()
        return fence, busy

    def _ensure(self, name):
        if name not in self.topics:
            raise KeyError(name)
        self._ensure_open()

    def _ensure_open(self):
        self._sync()
        if self._failure:
            raise BindingChanged(self._failure)
        if self._closed:
            raise RuntimeError("Read service is closed.")

    def _wake(self):
        if self._worker is None:
            self._deadline = _Deadline()
            self._worker = Thread(target=self._run, name="SilverReadService", daemon=True)
            self._worker.start()
        self._deadline.wake()
        self._cv.notify_all()

    def static(self, name, *, revision, load):
        """Versioned local configuration. Loaders run outside the live sampling lock.

        For immutable atlas/skill data only. A session binds PID, process birth,
        client version and service generation. Give each asset its own revision.
        """
        if not isinstance(name, str) or not name or type(revision) not in (str, int):
            raise ValueError("Missing configuration name or revision.")
        key = (self.identity, name, revision)
        with self._config_lock:
            with self._cv:
                self._ensure_open()
                if key in self._configs:
                    self._configs.move_to_end(key)
                    return self._configs[key]
            value = freeze(load())
            with self._cv:
                self._ensure_open()
                self._configs[key] = value
                if len(self._configs) > 64:
                    self._configs.popitem(last=False)
            return value

    def subscribe(self, name, *, hz):
        if type(hz) not in (int, float) or not 1/3600 <= hz <= 60:
            raise ValueError("Expected 1/hour to 60 Hz.")
        self._prepare(name)
        with self._cv:
            self._ensure(name)
            token = object()
            self._subscriptions[name][token] = round(_SECOND / hz)
            self._reschedule(name)
            self._wake()
            return Subscription(self, name, token)

    def _prepare(self, name):
        prepare = getattr(self.source, "prepare", None)
        if prepare:
            with self._cv:
                self._ensure(name)
            # Resolve local decoders and configuration on the caller, never
            # inside the collector's game-clock window or its scheduling lock.
            prepare(name)

    @contextmanager
    def subscribe_many(self, rates):
        """Activate a task's topics together. Existing subscribers keep their own leases."""
        for name in rates:
            self._prepare(name)
        with ExitStack() as handles:
            with self._cv:
                for name, rate in rates.items():
                    handles.enter_context(self.subscribe(name, hz=rate))
            yield self

    def unsubscribe(self, handle):
        with self._cv:
            if isinstance(handle, Subscription):
                if handle._service is not self:
                    raise ValueError("Different service.")
                name, token = handle.name, handle._token
            else:
                name = handle
                subs = self._subscriptions[name]
                if len(subs) > 1:
                    raise ValueError("Multiple subscribers. Close the individual handle.")
                token = next(iter(subs), None)
            if self._subscriptions[name].pop(token, None) is not None:
                self._reschedule(name)
                if name not in self._period and name in self._inflight and not self._demand[name]:
                    self._invalid[name] += 1
                self._deadline.wake()
                self._cv.notify_all()

    def _reschedule(self, name):
        subs = self._subscriptions[name]
        if not subs:
            self._period.pop(name, None)
            self._due.pop(name, None)
            return
        new = min(subs.values())
        old = self._period.get(name)
        self._period[name] = new
        if old is None:
            self._due[name] = monotonic_ns()
        elif old != new:
            self._due[name] = max(monotonic_ns(), self._due[name] - old + new)

    def _get(self, name, max_age_ms, after_seq, after_ns, complete):
        spec = self.topics[name]
        ttl = _millis(spec.max_age_ms)
        if max_age_ms is not None:
            ttl = min(ttl, _millis(max_age_ms))
        fence, busy = self._sync()
        frame = self._latest.get(name)
        if (frame is None or self._closed or self._failure
                or busy or frame.seq <= after_seq
                or frame.sampled_ns <= max(fence, after_ns) or (complete and not frame.complete)
                or monotonic_ns() - frame.sampled_ns > ttl):
            return None
        return frame

    def latest(self, name, *, max_age_ms=None, after_seq=0, after_ns=0, require_complete=True):
        """Never extend a topic's hard lifetime, including when callers ask for a longer one."""
        with self._cv:
            return self._get(name, max_age_ms, after_seq, after_ns, require_complete)

    def wait_next(self, name, *, after_seq=0, after_ns=0, max_age_ms=None, timeout_ms=1000,
                  require_complete=True, after_revision=None):
        """Wait without polling. A change-only consumer can pass after_revision."""
        deadline = monotonic_ns() + _millis(timeout_ms)
        with self._cv:
            while not self._closed:
                self._ensure(name)
                frame = self._get(name, max_age_ms, after_seq, after_ns, require_complete)
                if frame and (after_revision is None or frame.revision > after_revision):
                    return frame
                left = deadline - monotonic_ns()
                if left <= 0:
                    break
                self._cv.wait(left / _SECOND)
        return None

    def read_once(self, name, *, max_age_ms=0, timeout_ms=1000, after_ns=0, require_complete=True):
        """Single flight for one-off reads. The default always starts after this request."""
        deadline = monotonic_ns() + _millis(timeout_ms, positive=True)
        self._prepare(name)
        with self._cv:
            self._ensure(name)
            if monotonic_ns() >= deadline:
                return None
            if _millis(max_age_ms):
                cached = self._get(name, max_age_ms, 0, after_ns, require_complete)
                if cached is not None:
                    return cached
            token = object()
            start = max(monotonic_ns(), after_ns)
            self._demand[name][token] = (start, deadline)
            self._wake()
            try:
                while not self._closed:
                    self._ensure(name)
                    left = deadline - monotonic_ns()
                    if left <= 0:
                        return None
                    if token not in self._demand[name]:
                        return self._get(name, max_age_ms or None, 0, start, require_complete)
                    self._cv.wait(left / _SECOND)
            finally:
                self._demand[name].pop(token, None)
                self._cv.notify_all()

    def invalidate(self, *names):
        """Revoke both completed observations and older reads still in flight."""
        with self._cv:
            for name in names or self.topics:
                self._ensure(name)
                self._invalid[name] += 1
                self._latest.pop(name, None)
                if name in self._links:
                    self._links[name].invalidate()
                if name in self._period:
                    self._due[name] = monotonic_ns()
            if self._deadline:
                self._deadline.wake()
            self._cv.notify_all()

    def export(self, name, *, capacity=65536):
        """Open a persistent, read-only shared channel. Subscribe separately to drive it."""
        from .read_channel import Publisher
        with self._cv:
            self._ensure(name)
            if name not in self._links:
                self._links[name] = Publisher(self.identity, name, self.topics[name], capacity=capacity)
            return self._links[name].descriptor

    def stats(self):
        with self._cv:
            return dict(failure=self._failure, closed=self._closed, epoch=self._epoch,
                        topics={k: dict(v, subscribers=len(self._subscriptions[k]),
                                        hz=round(_SECOND/self._period[k], 5) if k in self._period else 0)
                                for k, v in self._counts.items()},
                        recent=tuple(self._recent))

    def _plan(self):
        # Keep the original cadence even if a slow read spans several deadlines.
        # Simultaneous subscriptions arriving within a millisecond share a group.
        while not self._closed and not self._failure:
            now = monotonic_ns()
            due = self._due.copy()
            for name, entries in self._demand.items():
                for start, deadline in entries.values():
                    if deadline > now:
                        due[name] = min(due.get(name, start), start)
            ready = [k for k, when in due.items() if when <= now]
            if not ready:
                if due:
                    self._deadline.wait(self._cv, min(due.values())-now)
                else:
                    self._cv.wait()
                continue
            ready.extend(k for k, when in due.items() if now < when <= now + _MS and k in self._period)
            ready.sort(key=lambda k: (due[k] + self.topics[k].priority * 5 * _MS, self.topics[k].number))
            pace = getattr(self.source, "pace", None)
            if pace and not any(self._demand.values()):
                ready, wait = pace(ready, due, self._period, now)
                if wait > 0:
                    self._deadline.wait(self._cv, wait)
                    continue
            names = tuple(self.source.select(tuple(ready)))
            if (not names or names[0] != ready[0] or not set(names).issubset(ready)
                    or len(set(names)) != len(names)):
                raise ValueError("Invalid collector plan.")
            # Keep a due group together. Splitting off a companion topic just
            # before the clock gate opens would occupy an entire extra frame.
            allowed = max(self._not_before.get(self.topics[k].clock_group, 0) for k in names)
            if allowed > now and hasattr(self.source, "transmission_ns"):
                # Time spent sending a long group already spaces the polls.
                # Only wait for the residual. Actual clocks are still verified.
                allowed -= self.source.transmission_ns(names)
            if allowed > now:
                self._deadline.wait(self._cv, allowed-now)
                continue
            for k in names:
                if k in self._period and self._due[k] <= now + _MS:
                    period = self._period[k]
                    skipped = max(0, (now - self._due[k]) // period)
                    self._counts[k]["skipped"] += skipped
                    if not self._demand[k]:
                        due[k] = self._due[k] + skipped * period
                    self._due[k] += (1 + skipped) * period
            self._inflight = names
            return names, due, self._invalid.copy()
        return None

    def _run(self):
        try:
            while True:
                with self._cv:
                    plan = self._plan()
                if plan is None:
                    return
                names, due, invalid = plan
                started = monotonic_ns()
                try:
                    values, transfers = self.source.collect(names)
                    acquired = monotonic_ns()
                    values = {k: Observation(freeze(v.data), v.game_s, v.map_id, v.complete,
                                             v.reason, freeze(v.wire)) for k, v in values.items() if k in names}
                except BindingChanged:
                    raise
                except Exception as exc:
                    acquired = monotonic_ns()
                    transfers = ()
                    reason = getattr(exc, "code", type(exc).__name__)
                    values = {k: Observation(None, None, None, False, reason) for k in names}
                with self._cv:
                    if self._closed:
                        return
                    if self.source.identity != self.identity:
                        raise BindingChanged("Source changed during collection.")
                    self._commit(names, due, invalid, started, acquired, values, transfers)
                    self._inflight = ()
                    self._cv.notify_all()
        except Exception as exc:
            with self._cv:
                self._failure = (str(exc) if isinstance(exc, BindingChanged) else "") or type(exc).__name__
                self._inflight = ()
                self._latest.clear()
                for link in self._links.values():
                    link.invalidate()
                self._cv.notify_all()

    def _commit(self, names, due, invalid, started, acquired, values, transfers):
        published = monotonic_ns()
        fence, busy = self._sync()
        current = []
        for name in names:
            requests = self._demand[name]
            served = [k for k, (t, _) in requests.items() if t < started]
            live = any(requests[k][1] > published for k in served)
            for k in served:
                requests.pop(k)
            counts = self._counts[name]
            counts["sampled"] += 1
            if (busy or fence >= started or invalid[name] != self._invalid[name]
                    or (not live and name not in self._period)):
                counts["discarded"] += 1
            else:
                current.append(name)
        if not current:
            return
        values = {k: v for k, v in values.items() if k in current}
        levels = {v.map_id for v in values.values() if v.map_id}
        if len(levels) > 1:
            raise BindingChanged("Mixed maps in one read.")
        level = next(iter(levels), None)
        clocks = [v.game_s for v in values.values() if v.game_s is not None]
        if level and self._level and level != self._level:
            self._epoch += 1
            self._latest.clear()
            self._game_s = None
            for link in self._links.values():
                link.invalidate()
        if clocks:
            if any(not isfinite(t) or t < 0 or self._game_s is not None and t < self._game_s - .005
                   for t in clocks):
                raise BindingChanged("Invalid or regressing game clock.")
            self._game_s = max(clocks)
        self._level = level or self._level
        io_end = transfers[-1].finished_ns if transfers else acquired
        for name in current:
            counts = self._counts[name]
            spec = self.topics[name]
            val = values.get(name) or Observation(None, None, level, False, "missing_result")
            if spec.clock_group and val.game_s is not None:
                # Only affect back-to-back recovery reads. Don't move the
                # original deadline, lengthen TTLs, or count the same frame twice.
                self._not_before[spec.clock_group] = io_end + min(8*_MS, self._period.get(name, _SECOND)//4)
            if published - started > spec.max_age_ms * _MS:
                counts["late"] += 1
            if not val.complete:
                counts["incomplete"] += 1
            previous = self._latest.get(name)
            change = spec.change_key
            if (previous is None or change is None or previous.complete != val.complete
                    or previous.value.reason != val.reason
                    or (val.data is None) != (previous.data is None)
                    or (val.data is not None and previous.data is not None
                        and change(previous.data) != change(val.data))):
                self._revision[name] += 1
            self._seq[name] += 1
            timing = Timing(max(0, started - due[name])/_MS, (io_end-started)/_MS,
                            (published-io_end)/_MS, tuple(transfers))
            frame = Snapshot(name, self.identity, self._epoch, self._seq[name], self._revision[name],
                             started, published, val, timing)
            self._latest[name] = frame
            self._recent.append((name, frame.seq, frame.complete, val.reason, timing))
            link = self._links.get(name)
            if link:
                try:
                    if not link.publish(frame):
                        raise ValueError("Publication rejected.")
                    barrier, writing = self._fence()
                    if writing or barrier >= started:
                        link.invalidate()
                except Exception:
                    counts["publish_failed"] += 1
                    link.invalidate()

    def close(self):
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._latest.clear()
            self._configs.clear()
            for link in self._links.values():
                link.close()
            self._links.clear()
            if self._deadline:
                self._deadline.wake()
            self._cv.notify_all()
        if self._worker and self._worker is not current_thread():
            self._worker.join()
        with self._cv:
            if self._deadline:
                self._deadline.close()
        close = getattr(self.source, "close", None)
        if close:
            close()
