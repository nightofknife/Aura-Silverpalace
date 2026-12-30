"""Extra crossing comparison for the junction experiment."""


def crossing(surf,net,q,mode):
    """Additional pedestrian preference for the early split policy."""
    from junction_fork import lookup
    c,reason,length=lookup(surf,net,q,'advance')
    if c:
        m=c['metrics']
        if 3*m['across_cm']<2*m['lane_cm']:
            return None,'oblique',0.
    return c,reason,length
