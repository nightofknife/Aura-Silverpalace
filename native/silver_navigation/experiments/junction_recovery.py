"""A bounded, coordinate-independent recovery for the experiment only."""
import numpy as np
from junction import stations, at
from routing import _score


def signature(points):
    line=np.asarray(points)
    return at(line,np.linspace(0,stations(line)[-1],61))


def recover(nav,request,scorer,first):
    """Only after a failed precision batch. Reject resampled versions of the
    failed winner. Check at most one additional, diverse three-way batch."""
    if first.get('reason')!='no_feasible_prediction':
        return None,()
    result=nav.plan(**request,limit=48)
    alternatives=result['candidates']
    if not alternatives:
        return None,()
    seen=[signature(c['walk']['points']) for c in alternatives[:first['attempts']]]
    pool=[]
    for c in alternatives[first['attempts']:]:
        samples=signature(c['walk']['points'])
        # A materially different curve must deviate by more than one
        # character diameter somewhere along its normalized arc length.
        if any(np.linalg.norm(samples-p,axis=1).max()<90 for p in seen):
            continue
        seen.append(samples)
        pool.append(c)
        if len(pool)==3:
            break
    if not pool:
        return None,()
    observed=scorer.evaluate([c['walk']for c in pool])
    assert observed['cached']==0
    accepted=[]
    for c,r in zip(pool,observed['results'],strict=True):
        if r['status']!='reached' or not r['trace']:
            continue
        verified=nav.validate(c,r['trace'])
        if verified['status']=='ok':
            accepted.append((_score(c,r,verified),c))
    chosen=min(accepted,key=lambda p:p[0])[1] if accepted else None
    return chosen,tuple(c['index'] for c in pool)


def crossing(surf,net,q,mode):
    """Additional pedestrian preference for the early split policy."""
    from junction_fork import lookup
    c,reason,length=lookup(surf,net,q,'advance')
    if c:
        m=c['metrics']
        if 3*m['across_cm']<2*m['lane_cm']:
            return None,'oblique',0.
    return c,reason,length
