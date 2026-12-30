"""Read-only C ABI for the standalone PC V9 ground planner. No game client."""
from __future__ import annotations

import ctypes as ct
from contextlib import contextmanager
import json
import math
from pathlib import Path
from threading import RLock
from time import perf_counter

U, F, Vec = ct.c_uint32, ct.c_double, ct.c_double * 3
ptr = ct.POINTER
Fields = ct.Structure
STATUS = ('ok', 'invalid_request', 'outside_coverage', 'surface_ambiguous',
          'coverage_unknown', 'no_ground_profile', 'invalid_trace', 'search_budget', 'planner_error')


def fields(t, keys):
    return [(key, t) for key in keys.split()]


class Point(Fields):
    _fields_ = fields(F, 'x y z')


class Request(Fields):
    _fields_ = fields(Vec, 'start goal') + fields(F, 'yaw_deg speed') + fields(U, 'from_surface to_surface limit workers')


class Metrics(Fields):
    _fields_ = (fields(F, 'length_cm estimate_s lane_cm road_cost_cm terrain_cost_cm margin_cm peak_turn_deg '
                          'min_radius_cm heading_change_deg along_cm across_cm skew_cm lane_seconds slow_seconds') +
                fields(U, 'vertices faces samples curves kind'))


class Stats(Fields):
    _fields_ = (fields(F, 'locate_ms search_ms shape_ms total_ms anchors_ms sweep_ms refine_ms')
                + fields(U, 'expansions topologies candidates shortcuts rejected inspected'))

class NetworkStats(Fields):
    _fields_ = (fields(F, 'cached_cm primary_cm secondary_cm lead_cm tail_cm '
                           'label_ms connector_ms graph_ms assemble_ms link_cm')
                + fields(U, 'loaded mode head_labels tail_labels head_options tail_options '
                            'searches expanded cached_edges patches checks alternatives '
                            'fallback labels_used intervals crossings link_edges'))


class StreetStats(Fields):
    _fields_ = (fields(F,'elapsed_ms join_ms search_ms shape_ms span_cm retained_cm')
                + fields(U,'loaded mode nodes edges entrances exits expansions proposals sweeps hit '
                           'rejected_geometry rejected_radius rejected_road rejected_margin rejected_detour'))

STREET_POLICIES={'off':0,'cross':1,'early':2}


class Audit(Fields):
    _fields_ = (fields(F, 'clearance_cm slack_cm lane_cm terrain_cost_cm length_cm along_cm across_cm skew_cm road_cost_cm')
                + fields(U, 'samples fault_sample'))


def values(struct):
    return {k: getattr(struct, k) for k, _ in struct._fields_}


def library(path):
    lib = ct.CDLL(str(Path(path).resolve()))
    ctx, string, result = ct.c_void_p, ct.c_char_p, ct.c_int
    for name, ret, args in [
        ('version', U, []), ('open', ctx, [string, string, string, U]),
        ('close', None, [ctx]), ('error', string, [ctx]),
        ('locate', result, [ctx, Point, U, ptr(Vec), ptr(U)]),
        ('portal', result, [ctx, U, U, ptr(Vec), ptr(Vec), ptr(Vec), ptr(F), ptr(U)]),
        ('plan', result, [ctx, ptr(Request), ptr(Stats)]),
        ('candidate', result, [ctx, U, ptr(Metrics), ptr(ptr(Vec)), ptr(ptr(U)), ptr(ptr(U)), ptr(ptr(F))]),
        ('validate', result, [ctx, U, ptr(Vec), U, ptr(Audit)])]:
        fn = getattr(lib, 'sc_' + name)
        fn.argtypes, fn.restype = args, ret
    if lib.sc_version() != 2:
        raise RuntimeError('Unsupported planner ABI')
    if hasattr(lib,'sc_street_policy'):
        lib.sc_street_policy.argtypes,lib.sc_street_policy.restype=[ctx,U],result
        lib.sc_street_report.argtypes=[ctx,U,ptr(StreetStats),ptr(ptr(U)),ptr(U)]
        lib.sc_street_report.restype=result
    if hasattr(lib, 'sc_network_report'):
        lib.sc_network_report.argtypes, lib.sc_network_report.restype = [ctx, ptr(NetworkStats)], result
    return lib


def xyz(point):
    if len(point) != 3 or not all(math.isfinite(x) for x in point):
        raise ValueError('Expected finite world XYZ cm')
    return Vec(*point)


class NativePlanner:
    """Static route alternatives, independent of the existing production dispatcher."""
    def __init__(self, dll, directory, *, revision=None, street_policy='auto'):
        directory = Path(directory).resolve()
        self.lib = library(dll)
        self.meta = json.loads((directory / 'inputs.json').read_bytes())
        error = ct.create_string_buffer(512)
        self.revision = revision or self.meta['revision']
        if self.meta['revision'] != self.revision:
            raise ValueError('Wrong input manifest')
        self.lock = RLock()
        self.current = 0
        self.ctx = self.lib.sc_open(str(directory).encode(), self.revision.encode(), error, len(error))
        if not self.ctx:
            raise RuntimeError(error.value.decode(errors='replace'))
        self.has_street_api=hasattr(self.lib,'sc_street_report')
        try:
            if street_policy!='auto':
                if street_policy not in STREET_POLICIES:
                    raise ValueError('Unknown street policy')
                if self.has_street_api:
                    if self.lib.sc_street_policy(self.ctx,STREET_POLICIES[street_policy]):
                        raise ValueError('Street index is unavailable')
                elif street_policy!='off':
                    raise ValueError('This library has no street index')
            self.street_info=self._street_report()
            if (directory/'streets.bin').exists() and not self.street_info['loaded']:
                raise ValueError('Street index was not loaded')
            if (directory / 'network.bin').exists() and not self.street_info.get('network', {}).get('loaded'):
                raise ValueError('Joined network index was not loaded')
        except BaseException:
            self.close()
            raise

    def _street_report(self,index=0):
        if not self.has_street_api:
            return dict(loaded=0,hit=0,mode=0,edge_ids=[])
        state,order,n=StreetStats(),ptr(U)(),U()
        if self.lib.sc_street_report(self.ctx,index,ct.byref(state),ct.byref(order),ct.byref(n)):
            raise RuntimeError('Unable to query street usage')
        report = dict(**values(state), edge_ids=order[:n.value] if n.value else [])
        if hasattr(self.lib, 'sc_network_report'):
            network = NetworkStats()
            if self.lib.sc_network_report(self.ctx, ct.byref(network)):
                raise RuntimeError('Unable to query network usage')
            report['network'] = values(network)
        return report

    @contextmanager
    def plain_search(self):
        """Temporarily use ordinary ground planning for a rejected street candidate."""
        with self.lock:
            saved=self._street_report()['mode']
            if saved and self.lib.sc_street_policy(self.ctx,0):
                raise RuntimeError('Cannot start ordinary search')
            try:
                yield
            finally:
                if saved and self.lib.sc_street_policy(self.ctx,saved):
                    raise RuntimeError('Cannot restore street mode')

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self.lock:
            if self.ctx:
                self.lib.sc_close(self.ctx)
                self.ctx = None

    def locate(self, point, surface=0):
        with self.lock:
            snap, ref = Vec(), U()
            rc = self.lib.sc_locate(self.ctx, Point(*xyz(point)), surface, ct.byref(snap), ct.byref(ref))
            if rc:
                return dict(status=STATUS[rc])
            return dict(status='ok', feet_cm=list(snap), surface=ref.value)

    def portal(self, source, destination):
        with self.lock:
            a, b, anchor, gap, region = Vec(), Vec(), Vec(), F(), U()
            rc = self.lib.sc_portal(self.ctx, source, destination, ct.byref(a), ct.byref(b),
                                    ct.byref(anchor), ct.byref(gap), ct.byref(region))
            if rc:
                return dict(status=STATUS[rc])
            return dict(status='ok', source=source, destination=destination, region=region.value,
                        endpoints_cm=[list(a), list(b)], anchor_cm=list(anchor), margin_cm=gap.value)

    def _candidate(self, i, pose, rolling):
        m = Metrics()
        a, b, c, h = ptr(Vec)(), ptr(U)(), ptr(U)(), ptr(F)()
        rc = self.lib.sc_candidate(self.ctx, i, ct.byref(m), ct.byref(a), ct.byref(b), ct.byref(c), ct.byref(h))
        if rc:
            raise RuntimeError(STATUS[rc])
        walk = dict(points=[list(a[k]) for k in range(m.vertices)], heights=[h[c[k]:c[k+1]] for k in range(m.vertices-1)],
                    radius=35, tolerance=40, walk_step_cm=45, rolling=rolling, pose=list(pose))
        return dict(index=i, revision=self.current, metrics=values(m), walk=walk, corridor=b[:m.faces])

    def plan(self, feet_cm, goal_cm, *, camera_yaw=None, camera_pitch=0., character_yaw=None, gait='Run',
             velocity_xy_cm_s=(0., 0.), limit=5, surface=0, goal_surface=0,
             rolling_walk=True, grounded=True, capabilities=(), max_transfers=0, workers=0):
        if capabilities or max_transfers or not grounded:
            raise ValueError('Native planner accepts grounded walks only')
        if len(velocity_xy_cm_s) != 2 or not 1 <= limit <= 64 or gait not in ('Walk', 'Run', 'Sprint'):
            raise ValueError('Invalid pose or candidate count')
        if camera_yaw is None:
            camera_yaw = math.degrees(math.atan2(goal_cm[1] - feet_cm[1], goal_cm[0] - feet_cm[0]))
        if character_yaw is None:
            character_yaw = camera_yaw
        pose = [camera_yaw, camera_pitch, character_yaw, *velocity_xy_cm_s, gait]
        if not all(math.isfinite(v) for v in pose[:-1]) or abs(camera_pitch) > 90:
            raise ValueError('Invalid pose')
        with self.lock:
            t = perf_counter()
            query = Request(xyz(feet_cm), xyz(goal_cm), camera_yaw, math.hypot(*velocity_xy_cm_s),
                            surface, goal_surface, limit, workers)
            stats = Stats()
            self.current += 1
            rc = self.lib.sc_plan(self.ctx, ct.byref(query), ct.byref(stats))
            out = dict(status=STATUS[rc], mesh_revision=self.revision, route_revision=self.current, stats=values(stats),
                       candidates=[], reason=self.lib.sc_error(self.ctx).decode(errors='replace'),
                       street=self._street_report())
            if not rc:
                out['candidates'] = [self._candidate(i, pose, rolling_walk) for i in range(stats.candidates)]
            out['wall_s'] = perf_counter() - t
            return out

    def validate(self, candidate, trace):
        with self.lock:
            if self.current != candidate['revision']:
                return dict(status='discard_stale')
            if not trace or len(trace) % 3:
                raise ValueError('Expected a flat sequence of XYZ samples')
            points = (F * len(trace))(*trace)
            audit = Audit()
            rc = self.lib.sc_validate(self.ctx, candidate['index'], ct.cast(points, ptr(Vec)), len(trace)//3, ct.byref(audit))
            return dict(status=STATUS[rc], reason=self.lib.sc_error(self.ctx).decode(errors='replace'), **values(audit))
