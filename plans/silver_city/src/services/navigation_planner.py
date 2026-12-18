"""Offline world-space planning. One persistent Detour worker per active route session."""
from __future__ import annotations

import json
import subprocess
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import Any, Sequence

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DATA = _ROOT / "data/extracted/pc-1.0.0.25/navigation"
_WORKER = _ROOT / "map-viewer/scripts/navigation-worker.mjs"


class NavigationPlanner:
    """All points are feet in Unreal world XYZ centimetres. No game or input access."""

    def __init__(self, data: Path | str = _DEFAULT_DATA, *, node: str = "node"):
        data = Path(data).resolve()
        if not (data / "navigation-index.json").is_file():
            raise FileNotFoundError(f"Build navigation_coverage.py first for {data}")
        self._data = data
        self._lock = Lock()
        self._process = subprocess.Popen(
            [node, str(_WORKER), str(data)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self.info = self._receive()
        except BaseException:
            self.close()
            raise

    def _receive(self) -> dict[str, Any]:
        line = self._process.stdout.readline()
        if not line:
            raise RuntimeError("Offline navigation worker exited without a result")
        return json.loads(line)

    def _request(self, op: str, **args: Any) -> dict[str, Any]:
        line = json.dumps(dict(args, op=op), allow_nan=False)
        with self._lock:
            self._process.stdin.write(line + "\n")
            self._process.stdin.flush()
            return self._receive()

    def locate(self, feet_cm: Sequence[float], **options: Any) -> dict:
        return self._request("locate", feet_cm=feet_cm, **options)

    def surfaces(self, feet_cm: Sequence[float], **options: Any) -> dict:
        """Inspect the vertical column without picking a destination or changing the route."""
        return self._request("surfaces", feet_cm=feet_cm, **options)

    @cached_property
    def _unplaced(self) -> list | None:
        report = self._data / "navigation-gaps.json"
        if not report.is_file():
            return None
        data = json.loads(report.read_text(encoding="utf-8"))
        if data.get("mesh_revision") != self.info["mesh_revision"]:
            return None
        return data["unplaced_cells"]

    def coverage(self, feet_cm: Sequence[float]) -> dict:
        """Diagnostic only. A partition may contain effects or lights without any ground."""
        hit = self.locate(feet_cm)
        if hit["status"] == "invalid_coordinate":
            return hit
        x, y, z = feet_cm
        hit["unplaced_cells"] = None if self._unplaced is None else [
            {"asset": asset, "grid": grid, "reason": reason}
            for asset, grid, reason, x0, x1, y0, y1, z0, z1 in self._unplaced
            if x0 <= x <= x1 and y0 <= y <= y1 and z0 <= z <= z1
        ]
        return hit

    def connections(self, surface: int) -> dict:
        return self._request("connections", surface=surface)

    def spline_hooks(self, setup_id: int | None = None) -> dict:
        """Inspect directed endpoint links. One setup includes the rails and rejected directions."""
        return self._request("spline_hooks", **({} if setup_id is None else {"setup_id": setup_id}))

    def vault(self, link_id: str) -> dict:
        """Inspect one directed crossing candidate. This never grants permission."""
        return self._request("vault", link_id=link_id)

    def region(self, surface: int) -> dict:
        """All polygons and directed walk portals in the connected local region."""
        return self._request("region", surface=surface)

    def plan(self, feet_cm: Sequence[float], goal_cm: Sequence[float], **options: Any) -> dict:
        """Use spline_hooks='observed' or 'estimated' for endpoint-only preview routes.

        With no preview option, special links still need explicit, fresh link_states.
        An explicit capabilities list must include SMFP to consider a sliding hook.
        """
        return self._request("plan", feet_cm=feet_cm, goal_cm=goal_cm, **options)

    def update(self, route_revision: int, feet_cm: Sequence[float], *, grounded: bool, **changes: Any) -> dict:
        return self._request("update", route_revision=route_revision, feet_cm=feet_cm, grounded=grounded, **changes)

    def probe(self, route_revision: int, feet_cm: Sequence[float], **options: Any) -> dict:
        """Check a candidate straight walk against the active corridor, including the end layer."""
        return self._request("probe", route_revision=route_revision, feet_cm=feet_cm, **options)

    def cancel(self) -> dict:
        return self._request("cancel")

    def close(self) -> None:
        with self._lock:
            proc = self._process
            try:
                proc.stdin.close()
                proc.wait(timeout=3)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            finally:
                proc.stdout.close()

    def __enter__(self) -> NavigationPlanner:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
