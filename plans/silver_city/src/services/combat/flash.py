"""Resolve conflicting hints with a briefly visible, window-local attack cross."""
from threading import Event, Thread
from time import monotonic


def flash_color(rgb):
    """Require intersecting bright strokes and a dominant coloured halo."""
    import cv2
    import numpy as np

    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8 or rgb.ndim != 3
            or rgb.shape[2] != 3 or rgb.shape[0] < 180 or rgb.shape[1] < 320):
        return None
    rgb = cv2.resize(rgb, (640, 360), interpolation=cv2.INTER_AREA)
    region = rgb[45:315, 40:600]
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    # Compare the centre of a line to both sides. This rejects UI borders,
    # broad explosions and most moving slash trails.
    vx = cv2.subtract(gray[:, 4:-4], cv2.max(gray[:, 8:], gray[:, :-8]))
    vy = cv2.subtract(gray[4:-4, :], cv2.max(gray[8:, :], gray[:-8, :]))
    rows = ((vy > 32) & (gray[4:-4, :] > 151)).sum(axis=1)
    y = int(rows.argmax())
    if rows[y] < 95:
        return None
    cols = ((vx > 32) & (gray[:, 4:-4] > 151)).sum(axis=0)
    x = int(cols.argmax())
    # Bloom may wash out the central vertical stroke while the horizontal
    # is still over 40% of the window. Require white at the intersection.
    height = int(cols[x])
    if height < 78 and (rows[y] < 256 or height < 58):
        return None
    y += 4
    x += 4
    pixels = region[max(0, y-27):y+27, max(0, x-27):x+27].reshape(-1, 3)
    red, green, blue = pixels.astype(np.int16).T
    hot = red >= 190
    if height < 78 and np.count_nonzero(hot & (green >= 205) & (blue >= 148)) < .38*len(pixels):
        return None
    pink = np.count_nonzero(hot & (red-green >= 35) & (blue-green >= -10))
    gold = np.count_nonzero(hot & (green-blue >= 14) & (green >= 148) & (red-green <= 80))
    if pink >= len(pixels)*.27 and pink > gold * 1.4:
        return "red"
    if gold >= len(pixels)*.29 and gold > pink * 2:
        return "yellow"
    return None


class FlashBuffer:
    """One immutable reading shared with the recorder. Never holds a screenshot."""
    def __init__(self):
        self._signal = None

    def feed(self, rgb, *, at=None):
        stamp = monotonic() if at is None else at
        color = flash_color(rgb)
        if color is not None:
            # A bright cross can intersect a purple attack trail as it
            # fades. Do not let the final tinted frame invert this pulse.
            last = self._signal
            if last and (stamp < last[0] or (color != last[1] and stamp-last[0] < .155)):
                return
            self._signal = (stamp, color)

    def __call__(self, now):
        value = self._signal
        if value and 0 <= now-value[0] <= .50:
            return value[1], round((now-value[0])*1000)
        return None, None


class WindowFlash(FlashBuffer):
    """Optional WGC on the bound window, started only for supported instance fights."""
    def __init__(self, target):
        super().__init__()
        self.target = target
        self._stop = Event()
        self._thread = None

    def __call__(self, now):
        if self._thread is None:
            self._thread = Thread(target=self._capture, daemon=True, name="combat-flash")
            self._thread.start()
        return super().__call__(now)

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(1.)

    def _capture(self):
        try:
            from contextlib import closing
            from .....aura_base.src.platform.windows.capture_backends import WindowsWgcCaptureBackend
            with closing(WindowsWgcCaptureBackend(self.target, dict(minimum_update_interval_ms=30))) as cap:
                initial = cap.capture()
                generation = initial.frame_generation if initial.frame_generation is not None else -1
                session = int(initial.frame_id.split(":", 1)[0]) if initial.frame_id else None
                while not self._stop.wait(.023):
                    item = cap.capture_stream_frame(generation, expected_session_id=session)
                    if item is None:
                        continue
                    generation, session = item["generation"], item["session_id"]
                    frame = item["capture"]
                    # Stream timestamps belong to the packet. Unlike
                    # capture(), the nested image has no capture timestamp.
                    stamp = item["arrived_at_monotonic"]
                    if (not frame.stale and stamp is not None and 0 <= monotonic()-stamp < .135):
                        self.feed(frame.image, at=stamp)
        except Exception:
            # An unavailable colour is not permission to act. The bridge
            # is still authoritative for identity, timing and controls.
            self._signal = None
