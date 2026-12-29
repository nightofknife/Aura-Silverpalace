"""Offline world-space planning. One persistent Detour worker per active route session."""
from __future__ import annotations

import json
import os
from math import dist, isfinite
import subprocess
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import Any, Sequence

_ROOT = Path(__file__).resolve().parents[2]
_PC_WORLD = _ROOT / "data/extracted/pc-1.0.0.28"
DEFAULT_PC_NAVIGATION = _PC_WORLD / "navigation-walk-v9"
# The v7 export owns the original .work/recast collision triangles used by
# material sight and historical replays. Never use it as a navigation fallback.
_PC_DATA = _PC_WORLD / "navigation-obstacles-v7"
_WORKER = _ROOT / "map-viewer/scripts/navigation-worker.mjs"


class NavigationPlanner:
    """All points are feet in Unreal world XYZ centimetres. No game or input access."""

    def __init__(self, data: Path | str = DEFAULT_PC_NAVIGATION, *, node: str = "node", actor=None,
                 character: str = "Munin", route_style: str | None = None, rollout_workers: int = 0):
        if route_style not in (None, "stable", "short", "fastest"):
            raise ValueError("Unknown navigation style")
        if type(rollout_workers) is not int or not 0 <= rollout_workers <= 8:
            raise ValueError("Expected 0 to 8 PC prediction workers")
        self._rollout_workers = rollout_workers
        self._pool = None
        self.route_style = route_style
        self.actor = actor
        self.character = character
        self._scorer = None
        data = Path(data).resolve()
        if not (data / "navigation-index.json").is_file():
            raise FileNotFoundError(f"Missing navigation-index.json in {data}. Install the navigation data "
                                    "or build it following docs/research/pc-precision-navigation.md")
        self._data = data
        if node == "node":
            from .runtime_paths import navigation_node
            node = navigation_node()
        self.node = node
        self._lock = Lock()
        self._process = subprocess.Popen(
            [node, str(_WORKER), str(data)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self._open_workers()
            self.info = self._receive()
        except BaseException:
            self.close()
            raise

    def _open_workers(self):
        if self._rollout_workers and self.actor is not None and self._pool is None:
            from .route_actor import RouteActor
            from .route_rollouts import open_workers
            from .fixed_walker import FixedWalker
            if type(self.actor) in (RouteActor, FixedWalker):
                self._pool = open_workers(self.actor, self.character, self._rollout_workers)

    def bind_actor(self, actor):
        """Use the same PC controller for driving and independent route predictions."""
        from .fixed_walker import FixedWalker
        with self._lock:
            if self.actor is None:
                self.actor = actor if actor is not None else FixedWalker()
                self._scorer = None
                self._open_workers()
            if actor is not None and actor.name != self.actor.name:
                raise ValueError("The drive controller must match the planner controller")
            return actor if actor is not None else self.actor

    def _receive(self) -> dict[str, Any]:
        line = self._process.stdout.readline()
        if not line:
            raise RuntimeError("Offline navigation worker exited without a result")
        return json.loads(line)

    def _check_trace(self, index, trace):
        # Only called while the enclosing request owns the planning lock.
        line = json.dumps(dict(op="motion_probe", index=index, trace=trace), allow_nan=False)
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()
        return self._receive()["clear"]

    def _request(self, op: str, **args: Any) -> dict[str, Any]:
        line = json.dumps(dict(args, op=op), allow_nan=False)
        with self._lock:
            self._process.stdin.write(line + "\n")
            self._process.stdin.flush()
            reply = self._receive()
            while reply.get("status") == "motion_scoring":
                # Keep the entire multi-round prediction on a single serialized RPC.
                try:
                    if self._scorer is None:
                        from .navigation_time import MotionScorer
                        self._scorer = MotionScorer(self.actor, character=self.character, pool=self._pool)
                    scores = self._scorer.evaluate(reply["walks"], check=self._check_trace)
                    line = json.dumps(dict(op="motion_scores", **scores), allow_nan=False, separators=(",", ":"))
                except BaseException as exc:
                    self._process.stdin.write(json.dumps(dict(op="motion_scores", error=str(exc))) + "\n")
                    self._process.stdin.flush()
                    failure = self._receive()
                    if isinstance(exc, (OSError, ImportError, ValueError, RuntimeError)):
                        return failure
                    raise
                self._process.stdin.write(line + "\n")
                self._process.stdin.flush()
                reply = self._receive()
            return reply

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

    def rapid_ascents(self, setup_id: int | None = None) -> dict:
        """Inspect one-way ascent triggers, aim markers, radii and projected landing surfaces."""
        return self._request("rapid_ascents", **({} if setup_id is None else {"setup_id": setup_id}))

    def rapid_descents(self, setup_id: int | None = None) -> dict:
        """Inspect directed upper-floor stands, oriented trigger boxes and descent landings."""
        return self._request("rapid_descents", **({} if setup_id is None else {"setup_id": setup_id}))

    def spline_hooks(self, setup_id: int | None = None) -> dict:
        """Inspect directed endpoint links. One setup includes the rails and rejected directions."""
        return self._request("spline_hooks", **({} if setup_id is None else {"setup_id": setup_id}))

    def fixed_hooks(self, setup_id: int | None = None) -> dict:
        """Fixed hook stances, projected stops and rejected devices on this mesh."""
        return self._request("fixed_hooks", **({} if setup_id is None else {"setup_id": setup_id}))

    def fixed_landing(self, device: str, feet_cm: Sequence[float], **options: Any) -> dict:
        """Recheck a type 2 projection or type 3 compensated stop from actual feet."""
        return self._request("fixed_landing", device=device, feet_cm=feet_cm, **options)

    def plan_device(self, feet_cm: Sequence[float], kind: str, *, setup_id=None, direction=None,
                    mode="observed", goal_cm=None, max_walk_cm=25000, check=None,
                    camera_yaw=None, camera_pitch=None, character_yaw=None, allowed_links=None) -> dict:
        """Choose a reachable approach for one explicitly requested device test.

        Only the chosen link may interrupt walking. This replaces the current route.
        An omitted destination means stop after the device has settled.
        """
        from .device_navigation import MODES
        if (kind not in MODES or mode not in ("observed", "estimated")
                or direction is not None and (kind != "SMFP" or direction not in ("A_to_B", "B_to_A"))
                or type(max_walk_cm) not in (float, int) or not isfinite(max_walk_cm) or max_walk_cm < 0):
            raise ValueError("Invalid device test request")
        start = self.locate(feet_cm)
        if start["status"] != "ok":
            return start
        catalog = getattr(self, MODES[kind])(setup_id)
        if catalog["status"] != "ok":
            return catalog
        options = {MODES[kind]: mode, "grounded": True, "route_style": self.route_style or "stable",
                   "capabilities": [kind]}
        timed = self.route_style == "fastest"
        if timed:
            for k, value in (("camera_yaw", camera_yaw), ("camera_pitch", camera_pitch),
                             ("character_yaw", character_yaw)):
                if value is not None:
                    options[k] = value
        best = None
        seconds = float("inf")
        limit = max_walk_cm
        def lower(link):
            return dist(start["feet_cm"][:2], link["trigger_cm"][:2])

        for link in sorted(catalog["links"], key=lower):
            if lower(link) > limit + .01:
                break
            if (allowed_links is not None and link["link_id"] not in allowed_links
                    or mode == "observed" and link["evidence"] != "pc_observed"
                    or direction is not None and direction != link.get("direction")):
                continue
            if check:
                check()
            goal = link["landing_cm"] if goal_cm is None else goal_cm
            result = self.plan(feet_cm, goal, via_device=link["link_id"], **options)
            if result["status"] != "ok":
                continue
            length = result["segments"][0]["length_cm"]
            if timed and length <= limit and result["estimated_seconds"] < seconds:
                best, seconds = (link["link_id"], goal), result["estimated_seconds"]
            elif not timed and length <= limit:
                best, limit = (link["link_id"], goal), length
        if best is None:
            return {**self.cancel(), "status": "coverage_unknown", "reason": "no_reachable_device"}
        return self.plan(feet_cm, best[1], via_device=best[0], **options)

    def vault(self, link_id: str) -> dict:
        """Inspect one directed crossing candidate. This never grants permission."""
        return self._request("vault", link_id=link_id)

    def region(self, surface: int) -> dict:
        """All polygons and directed walk portals in the connected local region."""
        return self._request("region", surface=surface)

    def plan(self, feet_cm: Sequence[float], goal_cm: Sequence[float], **options: Any) -> dict:
        """Select rapid_ascents, rapid_descents, fixed_hooks or spline_hooks in observed/estimated mode.

        via_devices fixes the ordered link IDs, with a planned walk between each pair.
        With no preview option, special links still need explicit, fresh link_states.
        An explicit capabilities list must include SMHook for fixed hooks (2, 3) or SMFP for a sliding hook.
        """
        if self.route_style is not None:
            options.setdefault("route_style", self.route_style)
        return self._request("plan", feet_cm=feet_cm, goal_cm=goal_cm, **options)

    def preview(self, feet_cm: Sequence[float], goal_cm: Sequence[float], **options: Any) -> dict:
        """Score an alternative start with explicit capabilities, without publishing a route."""
        if self.route_style is not None:
            options.setdefault("route_style", self.route_style)
        return self._request("preview", feet_cm=feet_cm, goal_cm=goal_cm, **options)

    def arrival_bounds(self, origins_cm, goal_cm, **options):
        """Optimistic sprint times, including enabled shortcuts. No collision or reachability claim."""
        return self._request("arrival_bounds", origins_cm=origins_cm, goal_cm=goal_cm, **options)

    def update(self, route_revision: int, feet_cm: Sequence[float], *, grounded: bool, **changes: Any) -> dict:
        return self._request("update", route_revision=route_revision, feet_cm=feet_cm, grounded=grounded, **changes)

    def walk_heights(self, route, points, corridor):
        return self._request("walk_heights", route_revision=route["route_revision"], points=points,
                             corridor=corridor, landing_token=route.get("landing_token"))

    def validate_trace(self, route_revision: int, leg: int, trace: Sequence[float]) -> dict:
        """Sweep simulated XYZ samples on the active walk. Does not advance or replace the plan."""
        return self._request("validate_trace", route_revision=route_revision, leg=leg, trace=trace)

    def local_walk(self, route_revision: int, feet_cm, traces, *, costs_cm=None, local_token=None) -> dict:
        """Check ranked local alternatives from the observed feet, without replacing the route."""
        scores = {} if costs_cm is None else {"costs_cm": costs_cm}
        if local_token is not None:
            scores["local_token"] = local_token
        return self._request("local_walk", route_revision=route_revision, feet_cm=feet_cm, traces=traces, **scores)

    def local_bypass(self, route_revision: int, feet_cm, joins, obstacles, *, radius_cm, height_cm,
                     local_token=None) -> dict:
        """Find a same-floor connector. Only its token permits a future local walk to join it."""
        return self._request("local_bypass", route_revision=route_revision, feet_cm=feet_cm,
                             joins=joins, obstacles=obstacles, radius_cm=radius_cm,
                             height_cm=height_cm, local_token=local_token)

    def ground_trace(self, route_revision: int, points) -> dict:
        """Sweep a single continuous walkable piece, without advancing the trip."""
        return self._request("ground_trace", route_revision=route_revision, points=points)

    def prepare_landing(self, route_revision: int, link_id: str, feet_cm: Sequence[float], **changes: Any) -> dict:
        """Preview the next walk during flight, leaving the active direction suspended."""
        return self._request("prepare_landing", route_revision=route_revision, link_id=link_id,
                             feet_cm=feet_cm, **changes)

    def probe(self, route_revision: int, feet_cm: Sequence[float], **options: Any) -> dict:
        """Check a candidate straight walk against the active corridor, including the end layer."""
        return self._request("probe", route_revision=route_revision, feet_cm=feet_cm, **options)

    def cancel(self) -> dict:
        return self._request("cancel")

    def close(self) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.shutdown(wait=True, kill_workers=True)
                self._pool = None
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


class FastestPlanner(NavigationPlanner):
    """PC controller time search including observed devices in offline previews.

    An explicit capability list always wins. DeviceTravel supplies the trip's
    enabled device modes and verifies live eligibility independently.
    """

    def __init__(self, data: Path | str = DEFAULT_PC_NAVIGATION, *, node: str = "node", actor=None, character="Munin",
                 rollout_workers: int | None = None):
        if rollout_workers is None:
            cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
            rollout_workers = min(4, cpus // 2) if cpus >= 4 else 0
        super().__init__(data, node=node, actor=actor, character=character, route_style="fastest",
                         rollout_workers=rollout_workers)

    def plan(self, feet_cm: Sequence[float], goal_cm: Sequence[float], **options: Any) -> dict:
        from .device_navigation import MODES, REVISIONS
        if (options.get("route_style", self.route_style) == "fastest" and "capabilities" not in options
                and "link_states" not in options and not any(mode in options for mode in MODES.values())):
            available = [kind for kind in MODES if self.info.get(REVISIONS[kind])]
            options.update({MODES[kind]: "observed" for kind in available})
            options["capabilities"] = available
        return super().plan(feet_cm, goal_cm, **options)
