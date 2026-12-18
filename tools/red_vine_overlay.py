"""Selection probabilities and a real-time overlay for the game window."""
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from queue import Empty, SimpleQueue
import os

import cv2
import numpy as np
from PIL import Image, ImageFont, ImageDraw

from plans.silver_city.src.services.red_vine import market, record_query
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS

MINT = (162, 255, 196)
INK = (10, 43, 33)
HAND_T = 0.06


def softmax(rows, temperature):
    values = np.asarray([value for _, value in rows], dtype=np.float64)
    if not np.isfinite(values).all() or temperature <= 0:
        raise ValueError("Invalid scores")
    weights = np.exp((values - values.max()) / temperature)
    return weights / weights.sum()


def market_refs(move):
    op, i, j, mask = move
    if op == market.SWAP:
        return [('joker', i), ('joker', j)]
    if op == market.REPLACE:
        return [('joker', j), ('item', i)]
    if op == market.USE:
        return [('seal', i)] + [('hand', k) for k in range(mask.bit_length()) if mask & (1 << k)]
    if op == market.BUY:
        return [('item', i)]
    if op == market.SELL:
        return [('joker', i)]
    if op == market.SELL_SEAL:
        return [('seal', i)]
    return [('refresh' if op == market.REFRESH else 'next', 0)]


def marginals(rows, hand=False):
    # Selection probability for this object AND the indicated action type.
    # Sum probabilities over all legal combinations that contain the object.
    weights = softmax(rows, HAND_T if hand else 1.)
    def split(m):
        return (m.op, [('hand', i) for i in m.slots]) if hand else (m[0], market_refs(m))
    chosen, refs = split(rows[0][0])
    probs = dict.fromkeys(refs, 0.)
    for (move, _), p in zip(rows, weights):
        op, keys = split(move)
        if op == chosen:
            for obj in keys:
                if obj in probs:
                    probs[obj] += float(p)
    return probs


@lru_cache(maxsize=12)
def font(size):
    return ImageFont.truetype(str(Path(os.environ['WINDIR']) / 'Fonts/msyhbd.ttc'), size)


@lru_cache(maxsize=256)
def tag(text, size, dark=False):
    face = font(size)
    left, top, right, bottom = face.getbbox(text)
    w,h = right-left+14, size+10
    im = Image.new("RGBA",(w,h))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((0,0,w-1,h-1), radius=5, fill=INK+(237,) if dark else MINT+(251,))
    draw.text((7-left,(h-bottom-top)//2-1),text,font=face,fill=MINT if dark else INK)
    return np.asarray(im)


def paste(rgb, label, x, y):
    h,w = label.shape[:2]
    x = max(0, min(int(x), rgb.shape[1]-w))
    y = max(0, min(int(y), rgb.shape[0]-h))
    dst = rgb[y:y+h, x:x+w]
    a = label[:,:,3:].astype(np.float32) / 255
    dst[:] = dst*(1-a)+label[:,:,:3]*a


def draw(rgb, boxes):
    height,width=rgb.shape[:2]
    if not boxes:
        return
    polys=[]
    for coords,p in boxes:
        pts=np.rint(np.array(coords).reshape(4,2)*[width,height]).astype(np.int32)
        polys.append((pts,p))
    x,y,w,h=cv2.boundingRect(np.concatenate([pts for pts,_ in polys]))
    x,y=max(0,x-5),max(0,y-5)
    roi=rgb[y:y+h+12,x:x+w+12]
    tint=roi.copy()
    for pts,p in polys:
        cv2.fillConvexPoly(tint,pts-np.array([x,y],np.int32),MINT,cv2.LINE_AA)
    cv2.addWeighted(roi,.84,tint,.16,0,dst=roi)
    for pts,p in polys:
        cv2.polylines(rgb,[pts],True,INK,5,cv2.LINE_AA)
        cv2.polylines(rgb,[pts],True,MINT,3,cv2.LINE_AA)
    for pts,p in polys:
        s='<0.1%' if p<.001 else f'{p:.1%}'
        label=tag(s,16)
        center=pts[:2,0].mean()
        paste(rgb,label,center-label.shape[1]/2,max(1,pts[:2,1].min()-label.shape[0]+2))


@dataclass
class _Frame:
    index: int
    rgb: np.ndarray
    level: int
    thumb: np.ndarray
    marks: tuple = ()


@dataclass(frozen=True)
class _Selection:
    index: int
    rid: int
    action: str
    boxes: list
    serial: int


def _stable(anchor, frame, boxes):
    """Compare the scene and every individual object to the decision frame.

    Comparing against the anchor, not adjacent frames, also stops on a
    gradual transition. The lower-left caption is not a geometry source.
    """
    if anchor.level != frame.level:
        return False
    diff = cv2.absdiff(anchor.thumb, frame.thumb)
    if diff.mean() > 12:
        return False
    h, w = diff.shape[:2]
    for coords, _ in boxes:
        points = np.array(coords) * (w, h)
        x, y = np.maximum(points.min(0).astype(int), 0)
        right, bottom = np.ceil(points.max(0)).astype(int)
        patch = diff[y:bottom, x:right]
        if not patch.size or patch.mean() > 9 or np.count_nonzero(patch > 32) > .08 * patch.size:
            return False
    return True


class _Highlights:
    """Delay encoding a short span without delaying capture or gameplay."""

    def __init__(self, overlay, fps, frame_bytes):
        self.overlay = overlay
        self.pending = deque()
        self.limit = max(1, min(round(fps * .55), (40 << 20) // frame_bytes))
        self.tail = round(fps * .55)
        self.anchor = None
        self.last = -1

    def __len__(self):
        return len(self.pending)

    def append(self, rgb, index):
        self.finish()
        frame = _Frame(index, rgb, self.overlay.level, cv2.resize(rgb, (256, 144), interpolation=cv2.INTER_AREA))
        self._extend(frame)
        self.pending.append(frame)

    def _extend(self, frame):
        if self.anchor is not None:
            at, reference, marks = self.anchor
            if frame.index-at <= self.tail:
                frame.marks = tuple(m for m in marks if _stable(reference, frame, m.boxes))
            # Once a card moves or disappears, never relight it automatically.
            self.anchor = (at, reference, frame.marks) if frame.marks else None

    def finish(self):
        # Only this thread touches past frames. The driver simply posts a
        # decision for the latest complete capture before dispatching input.
        while True:
            try:
                mark = self.overlay.events.get_nowait()
            except Empty:
                return
            anchor = next((f for f in reversed(self.pending) if f.index == mark.index), None)
            if anchor is None or anchor.level != mark.rid // 100:
                continue
            # PASS and reorder can be decided on exactly the same frame.
            concurrent = self.last == mark.index
            for f in reversed(self.pending):
                if f.index > mark.index:
                    continue
                if not concurrent and f.index <= self.last:
                    break
                if f is not anchor and not _stable(anchor, f, mark.boxes):
                    break
                if concurrent and not any(m.index == mark.index for m in f.marks):
                    break
                f.marks = f.marks + (mark,) if concurrent else (mark,)
            self.last = mark.index
            self.anchor = (mark.index, anchor, anchor.marks)
            # A decision can arrive while the recorder is encoding an older
            # frame. Check any intervening captures in chronological order.
            for f in self.pending:
                if f.index > mark.index:
                    f.marks = ()
                    self._extend(f)

    def pop(self):
        f = self.pending.popleft()
        if not f.marks:
            return f.rgb
        # A repeated WGC frame may have several presentation timestamps.
        # Mark a copy so one annotation cannot bleed into any other frame.
        rgb = f.rgb.copy()
        text = ' / '.join(m.action for m in f.marks)
        self.overlay.caption(rgb, f.level, f.marks[0].rid, text)
        for mark in f.marks:
            draw(rgb, mark.boxes)
            if mark.action not in self.overlay.samples:
                self.overlay.samples.add(mark.action)
                Image.fromarray(rgb).save(self.overlay.directory/f'example-{mark.serial:04d}.png',
                                          compress_level=1)
        return rgb


class Overlay:
    def __init__(self, task, directory):
        self.live=task.live
        self.directory=directory
        self.level=None
        self.rid=0
        self.events=SimpleQueue()
        self.video=None
        self.samples=set()
        self.serial=0

    def recording_buffer(self, fps, frame_bytes):
        return _Highlights(self, fps, frame_bytes)

    def __call__(self, rgb, elapsed):
        self.caption(rgb, self.level, self.rid)
        return rgb

    @staticmethod
    def caption(rgb, level, rid, action=None):
        if level:
            text=f'红藤秘弈   {level}'
            if rid//100==level:
                text+=f'   /   {rid%100:02d} · {len(ROOMS[level].targets):02d}'
            if action:
                text+=f'    {action}  ·  选入概率'
            paste(rgb,tag(text,14,True),10,rgb.shape[0]-26)

    def before_hand(self, stamp, s):
        self.rid=s.round_id

    def hand(self, frame, ranked):
        chosen=ranked[0][0]
        self.show(frame, '出牌' if chosen.op=='play' else '弃牌', marginals(ranked,True))

    def market(self, frame, phase, ranked):
        self.rid=frame.campaign.round_id
        op=ranked[0][0][0]
        if op==market.PASS and phase!=0:
            return
        label=('结束选购','更换','购买','出售','出售印章','替换','调序','使用印章')[op]
        self.show(frame,label,marginals(ranked))

    def show(self,frame,action,probabilities):
        self.video.check()
        self.rid=frame.campaign.round_id
        refs=list(probabilities)
        raw=self.live._request(record_query.geometry(frame.raw,refs))
        size,*rows=raw.split(';')
        w,h=map(float,size.split(','))
        if len(rows)!=len(refs):
            raise RuntimeError('Missing object geometry')
        boxes=[]
        for row,ref in zip(rows,refs):
            coords=np.array(list(map(float,row.split(',')))).reshape(4,2)
            if not np.isfinite(coords).all() or abs(cv2.contourArea(coords.astype(np.float32)))<64:
                raise RuntimeError('Invalid object geometry')
            boxes.append(((coords/[w,h]).tolist(),probabilities[ref]))
        self.serial+=1
        captured=self.video.frames
        self.events.put(_Selection(captured-1,self.rid,action,boxes,self.serial))
        self.live.log(dict(event='overlay',round_id=self.rid,action=action,refs=refs,boxes=boxes,
                           frame=captured))
        self.video.check()
