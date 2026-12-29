"""Read the published little-endian street graph for reports and audit tools."""
from pathlib import Path
import json
import struct

import numpy as np

KINDS=('sidewalk','junction','early','crossing','plaza','access')
NODE=np.dtype([('p','<f8',(3,)),('face','<u4'),('road','<u4'),('side','<u4'),('socket','<u4'),('gap','<f8')])
EDGE=np.dtype([(s,'<u4') for s in 'start end first count witness faces hub kind'.split()]+
              [(s,'<f4')for s in 'length entry exit room radius seconds lane road skew along cross ground'.split()])


class StreetData:
    def __init__(self,directory):
        self.directory=Path(directory)
        file=self.directory/'streets.bin'
        with file.open('rb')as f:
            magic,_,_,_,_,n,e,k,w,r,h,step,early=struct.unpack('<8s32s3Q8I',f.read(96))
            if magic!=b'SCPATH01' or (step,early)!=(1000,400):
                raise ValueError('Unknown street data layout')
            self.nodes=np.fromfile(f,dtype=NODE,count=n)
            self.edges=np.fromfile(f,dtype=EDGE,count=e)
            self.knots=np.fromfile(f,dtype='<f8',count=k*3).reshape((-1,3))
            self.faces=np.fromfile(f,dtype='<u4',count=w)
            self.offsets=np.fromfile(f,dtype='<u4',count=n+1)
            assert self.offsets[-1]==e and not f.read(1)
        self.meta=json.loads((self.directory/'streets.json').read_bytes())
        assert len(self.meta['strips'])==r and len(self.meta['junctions'])==h

    def line(self,i):
        edge=self.edges[i]
        k=edge['first']
        return np.vstack([self.nodes['p'][edge['start']],self.knots[k:k+edge['count']],
                          self.nodes['p'][edge['end']]])

    def components(self):
        # Weak connectivity for coverage summaries only. The runtime validates
        # each directed edge on the actual floor instead of relying on a label.
        parent=list(range(len(self.nodes)))
        def root(a):
            while parent[a]!=a:
                parent[a]=parent[parent[a]]
                a=parent[a]
            return a
        for x,y in zip(self.edges['start'].tolist(),self.edges['end'].tolist()):
            a,b=root(x),root(y)
            if a!=b:
                parent[max(a,b)]=min(a,b)
        return np.array([root(v) for v in range(len(parent))])
