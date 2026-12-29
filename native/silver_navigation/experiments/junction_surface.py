"""Offline survey and full static P4 proof for the independent junction lab."""
import ctypes as ct
from pathlib import Path
import sys
import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from bindings import Vec, Metrics, ptr, F, U, values


def vector(v):
    x=np.ascontiguousarray(v,dtype=np.float64)
    if x.ndim!=2 or x.shape[1]!=3 or not np.isfinite(x).all():
        raise ValueError('Expected finite XYZ points')
    return x


class Surface:
    def __init__(self,library,folder,revision):
        lib=ct.CDLL(str(Path(library).resolve()))
        self.lib=lib
        ctx=ct.c_void_p
        for name,ret,args in [
                ('open',ctx,[ct.c_char_p,ct.c_char_p]),('close',None,[ctx]),
                ('survey',ct.c_int,[ctx,ptr(Vec),U,ptr(F)]),
                ('curve',ct.c_int,[ctx,ptr(Vec),U,F,ptr(Metrics),ptr(ptr(Vec)),ptr(ptr(U)),
                                   ptr(ptr(U)),ptr(ptr(F)),ptr(F)])]:
            fn=getattr(lib,'junction_'+name)
            fn.argtypes,fn.restype=args,ret
        self.ctx=lib.junction_open(str(Path(folder).resolve()).encode(),revision.encode())
        if not self.ctx:
            raise RuntimeError('Cannot open experimental map or revision mismatch')

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.lib.junction_close(self.ctx)
        self.ctx=None

    def survey(self,points):
        a=vector(points)
        r=np.empty((len(a),5),dtype=np.float64)
        if self.lib.junction_survey(self.ctx,a.ctypes.data_as(ptr(Vec)),len(a),r.ctypes.data_as(ptr(F))):
            raise RuntimeError('Surface survey failed')
        return r

    def curve(self,points,yaw,detail=True):
        a=vector(points)
        m=Metrics()
        p,faces,offsets,h=ptr(Vec)(),ptr(U)(),ptr(U)(),ptr(F)()
        score=F()
        rc=self.lib.junction_curve(self.ctx,a.ctypes.data_as(ptr(Vec)),len(a),float(yaw),ct.byref(m),
                                   ct.byref(p),ct.byref(faces),ct.byref(offsets),ct.byref(h),ct.byref(score))
        if rc<0:
            raise RuntimeError('Invalid curve request')
        if rc:
            return None
        route=dict(metrics=values(m),score=score.value)
        if detail:
            route['corridor']=faces[:m.faces]
            route['walk']=dict(points=[list(p[i]) for i in range(m.vertices)],
                               heights=[h[offsets[i]:offsets[i+1]] for i in range(m.vertices-1)],
                               radius=35,tolerance=40,walk_step_cm=45,rolling=True,pose=[yaw,-11,yaw,0,0,'Walk'])
        return route
