"""Real-time, window-only MP4 recording alongside the red-vine driver."""
from contextlib import closing
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event, Thread
from time import monotonic

import numpy as np

from plans.aura_base.src.platform.windows.capture_backends import WindowsWgcCaptureBackend


_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _rgb(image):
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8
            or image.ndim != 3 or image.shape[2] != 3 or not image.size):
        raise ValueError("Expected a nonempty uint8 RGB image")
    return np.ascontiguousarray(image)


def _encoder(first, fps):
    exe = shutil.which("ffmpeg")
    if not exe:
        raise FileNotFoundError("ffmpeg.exe is required to record the game window")
    h, w = first.shape[:2]
    common = [
        exe, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{w}x{h}",
        "-framerate", str(fps), "-i", "pipe:0", "-an",
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2,scale=out_color_matrix=bt709,format=yuv420p",
        "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
        "-g", str(fps), "-bf", "0",
    ]
    hardware = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr",
                "-cq", "17", "-b:v", "7M", "-maxrate", "16M", "-bufsize", "32M"]
    software = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-threads", "4"]
    # Probe the actual resolution and encoder, including driver availability.
    # Probe frames never go to the destination or introduce a time offset.
    try:
        probe = subprocess.run(common + hardware + ["-frames:v", "1", "-f", "null", "-"],
                               input=first.tobytes(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               creationflags=_HIDDEN, timeout=8)
        use_hw = probe.returncode == 0
    except subprocess.TimeoutExpired:
        use_hw = False
    options = hardware if use_hw else software
    # A fragmented file remains playable up through the last complete GOP
    # even if the recorder is killed before the final trailer can be written.
    return options[1], common + options + [
        "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
        "-flush_packets", "1", "-f", "mp4", "pipe:1",
    ]


class Video:
    """One recording per context. Call check() between driver operations.

    render receives a writable RGB copy and seconds on the video timeline.
    The callback runs on the recorder thread and must return a fixed-size
    uint8 RGB frame. The driver retains exclusive ownership of input.
    """

    def __init__(self, target, path, render, fps=24):
        if type(fps) is not int or fps <= 0:
            raise ValueError("Expected a positive integer frame rate")
        self.target, self.path = target, Path(path)
        self.render, self.fps = render, fps
        self.frames = 0
        self.encoder = None
        self._ready = Event()
        self._stop = Event()
        self._error = None
        self._proc = None
        self._thread = Thread(target=self._run, name="red-vine-video", daemon=True)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            raise FileExistsError(self.path)
        self._thread.start()
        try:
            if not self._ready.wait(20):
                raise TimeoutError("WGC or the video encoder did not start")
            self.check()
        except BaseException as exc:
            self.__exit__(type(exc), exc, exc.__traceback__)
            raise
        return self

    def check(self):
        if self._error is not None:
            raise self._error

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        self._thread.join(15)
        if self._thread.is_alive():
            proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.kill()
            self._thread.join(5)
        if self._thread.is_alive():
            self._error = TimeoutError("Recording thread did not shut down")
        if exc is None:
            self.check()
        elif self._error is not None and self._error is not exc:
            exc.add_note(f"Recording also failed: {self._error}")
        return False

    def _run(self):
        try:
            # WGC is created, polled and closed on the same thread. No
            # target.operation(), desktop fallback, cursor input or audio.
            with closing(WindowsWgcCaptureBackend(self.target, dict(minimum_update_interval_ms=36))) as cap:
                initial = cap.capture()
                cached = _rgb(initial.image)
                first = _rgb(self.render(cached.copy(), 0.0))
                self.encoder, cmd = _encoder(first, self.fps)
                if self._stop.is_set():
                    return
                # Exclusive create also protects against a concurrent recorder
                # starting after the existence check in __enter__.
                with self.path.open("xb") as output, tempfile.TemporaryFile() as errors:
                    proc = self._proc = subprocess.Popen(
                        cmd, stdin=subprocess.PIPE, stdout=output, stderr=errors, creationflags=_HIDDEN)
                    try:
                        self._record(proc, cap, initial, cached, first)
                    finally:
                        try:
                            proc.stdin.close()
                        except BrokenPipeError:
                            pass
                        try:
                            status = proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                            raise
                        if status:
                            errors.seek(0)
                            detail = errors.read(2048).decode(errors="replace")
                            raise RuntimeError(f"FFmpeg {self.encoder} exited with {status}: {detail}")
        except BaseException as exc:
            self._error = exc
        finally:
            self._proc = None
            self._ready.set()

    def _record(self, proc, cap, initial, cached, first):
        generation = initial.frame_generation if initial.frame_generation is not None else -1
        session = int(initial.frame_id.split(":", 1)[0]) if initial.frame_id else None
        frame = first
        # Optional overlay lookbehind lives entirely on this thread. Frame IDs
        # and elapsed time refer to capture, never the encoder's delayed output.
        factory = getattr(self.render, "recording_buffer", None)
        buffer = factory(self.fps, first.nbytes) if factory else None

        def write(image):
            proc.stdin.write(memoryview(image).cast("B"))

        def submit():
            if buffer is None:
                write(frame)
            else:
                buffer.append(frame, self.frames)
                if len(buffer) > buffer.limit:
                    write(buffer.pop())
            self.frames += 1

        write(first)
        self.frames = 1
        # Starting FFmpeg and transferring its first raw frame can take
        # several frame intervals. The driver's clock starts at __enter__.
        start = monotonic()
        self._ready.set()
        try:
            while not self._stop.wait(max(0., start + self.frames / self.fps - monotonic())):
                # A late render must not shorten the recording. Fill skipped
                # presentation times with the last complete rendered frame.
                due = int((monotonic() - start) * self.fps)
                while self.frames < due and not self._stop.is_set():
                    submit()
                if self._stop.is_set():
                    break
                item = cap.capture_stream_frame(generation, expected_session_id=session)
                if item is not None:
                    generation = item["generation"]
                    session = item["session_id"]
                    cached = _rgb(item["capture"].image)
                frame = _rgb(self.render(cached.copy(), self.frames / self.fps))
                if frame.shape != first.shape:
                    raise ValueError("Rendered video dimensions changed during recording")
                submit()
        finally:
            if buffer is not None and proc.poll() is None:
                buffer.finish()
                while buffer:
                    write(buffer.pop())
