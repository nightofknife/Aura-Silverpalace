"""Optional precision policy. Independent from control sessions and local avoidance.

The native ABI never imports a game service. A caller may supply an existing
offline evaluator. If a precision check is required but missing, no unchecked
candidate is marked as verified.
"""
from time import perf_counter
import math


def _score(candidate, prediction, audit):
    # Physical arrival is mandatory. The cost of traffic exposure is separate
    # from travel time, as are static margin and terrain penalties.
    gap = audit['slack_cm']
    clearance = 8 * max(0., 1 - gap / 48.) ** 2
    price = (audit['road_cost_cm'] + audit['terrain_cost_cm'] + 2.7*audit['skew_cm']
             + 3.0*audit['along_cm'])
    m = candidate['metrics']
    # A sharp bend can force a walk transition in the middle of a crossing.
    comfort = .30*m['slow_seconds'] + min(1.5, .055*max(0.,m['peak_turn_deg']-70*100/450))
    exposure = 2*max(0.,m['lane_seconds']-m['lane_cm']/701)
    return (gap < 0, prediction['seconds'] + price / 701 + clearance + comfort + exposure)


def _finish(entry, selected, result, elapsed, attempts, checked):
    m = selected['metrics']
    points = selected['walk']['points']
    seconds = result['seconds'] if result is not None else m['estimate_s']
    entry.update(status='ok', selected=selected, result=result, estimated_seconds=seconds,
                 cost_model='offline_replay' if checked else 'native_estimate',
                 checked=checked, attempts=attempts, wall_s=perf_counter()-elapsed,
                 segments=[dict(kind='walk', corners_cm=points, corridor=selected['corridor'],
                                length_cm=m['length_cm'], heights_cm=selected['walk']['heights'])])
    return entry


def _signature(candidate):
    points = candidate['walk']['points']
    distances = [0.]
    for a,b in zip(points,points[1:]):
        distances.append(distances[-1]+math.dist(a[:2],b[:2]))
    index=1
    out=[]
    for k in range(61):
        at=distances[-1]*k/60
        while index+1<len(points) and distances[index]<at:
            index+=1
        ratio=(at-distances[index-1])/max(1e-8,distances[index]-distances[index-1])
        a,b=points[index-1],points[index]
        out.append(tuple(x+ratio*(y-x)for x,y in zip(a,b)))
    return out


def _diverse(candidates,prior):
    seen=[_signature(c)for c in prior]
    batch=[]
    for c in candidates:
        points=_signature(c)
        if any(all(math.dist(a,b)<90. for a,b in zip(points,other))for other in seen):
            continue
        batch.append(c)
        seen.append(points)
        if len(batch)==3:
            break
    return batch


def resolve(planner, request, *, evaluate=None, precision='auto', limit=5):
    """Return one ground route or a diagnostic. 'required' checks every winner.

    evaluate(walks) -> list of predictions using the supplied rolling policy.
    The C++ sweep and independent 25 cm height proof always run, even in open space.
    """
    if precision not in ('auto', 'required'):
        raise ValueError('Expected auto or required')
    t = perf_counter()
    with planner.lock:
        query = planner.plan(**request, limit=limit)
        candidates = query.pop('candidates')
        query.update(core_s=query['wall_s'], precision_s=0., precision=precision, profile=[])
        if query['status'] != 'ok':
            return query
        if not candidates:
            raise RuntimeError('An empty successful plan is invalid')
        primary = candidates[0]
        if precision == 'auto' and not primary['metrics']['verify_motion']:
            return _finish(query, primary, None, t, 0, False)
        if evaluate is None:
            query.update(status='verification_required', reason='provide an offline evaluator')
            return query
        n = 0
        # Defer expensive simulation until needed, and only inspect weaker
        # alternatives when a whole batch has failed.
        street = query.get('street',{})
        attempted_streets = bool(street.get('hit'))
        allow_recovery = bool(street.get('mode'))
        tried=[]
        while n < len(candidates):
            subset = candidates[n:n+3]
            tried.extend(subset)
            started = perf_counter()
            predictions = evaluate([c['walk'] for c in subset])
            if len(predictions) != len(subset):
                raise RuntimeError('Missing precision results')
            winners = []
            for c, r in zip(subset, predictions):
                report = dict(index=c['index'], status=r['status'])
                query['profile'].append(report)
                if r['status'] != 'reached':
                    continue
                trace = r['trace']
                if not trace and c['metrics']['length_cm'] < .01:
                    trace = list(c['walk']['points'][0])
                audit = planner.validate(c, trace)
                report['audit'] = audit
                if audit['status'] == 'ok':
                    winners.append((_score(c, r, audit), c, r))
            query['precision_s'] += perf_counter()-started
            n += len(subset)
            if winners:
                _, selected, result = min(winners, key=lambda v: v[0])
                if attempted_streets and selected['index']!=0:
                    query['street']=planner._street_report(selected['index'])
                return _finish(query, selected, result, t, len(tried), True)
            if n < len(candidates):
                continue
            # Street geometry never eliminates a feasible ordinary route.
            # If the ordinary batch also misses, spend just one additional
            # batch on alternatives that actually take a different line.
            if attempted_streets or allow_recovery:
                plain = attempted_streets
                with planner.plain_search():
                    retry=planner.plan(**request,limit=limit if plain else 48)
                query['core_s']+=retry['wall_s']
                query['route_revision']=retry['route_revision']
                if plain:
                    attempted_streets=False
                    candidates=retry['candidates']
                    query['fallback']='street_motion_rejected'
                    street.update(hit=0,edge_ids=[],retained_cm=0.,span_cm=0.)
                else:
                    allow_recovery=False
                    candidates=_diverse(retry['candidates'],tried)
                    query['recovery']=[r['index']for r in candidates]
                n=0
        query.update(status='coverage_unknown', reason='no_feasible_prediction', wall_s=perf_counter()-t, attempts=len(tried))
        return query
