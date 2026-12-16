"""Recognize the keyboard world HUD without matching the 3D scene behind it."""
from functools import lru_cache

import cv2
import numpy as np


# Binary glyph masks from the 1.0.0.26 keyboard hints at 1280 x 720. Each
# integer describes a scanline, least significant bit first. Transparent icons
# and notifications vary with the world, the text inside a keycap does not.
_HINTS = {
    #         offset from right, y, width, rows
    "alt": (66, 64, 22, (0, 0x3040, 0x3040, 0x130e0, 0x7b0e0, 0x13090, 0x13190, 0x131f0,
                         0x13108, 0x33308, 0x77f9c, 0)),
    "esc": (66, 64, 22, (0, 0xfc, 0x88, 0x08, 0xb3408, 0x192478, 0x18c48, 0x1bc08, 0x1b008,
                         0x132488, 0x61cfc, 0)),
    "f1": (398, 64, 14, (0, 0, 0xecc, 0xc8c, 0xc0c, 0xc6c, 0xc4c, 0xc0c, 0xc0c, 0xc0c, 0, 0)),
    "tab": (62, 686, 22, (0, 0, 0x1c0ac, 0x18124, 0x79520, 0xd9420, 0xd9c20, 0xd9220, 0x59630, 0, 0)),
}


@lru_cache(maxsize=len(_HINTS))
def _glyph(name):
    _, _, width, rows = _HINTS[name]
    return np.uint8((np.array(rows)[:, None] >> np.arange(width)) & 1)


def _score(gray, name):
    right, y, width, rows = _HINTS[name]
    x = gray.shape[1] - right
    roi = gray[y - 4:y + len(rows) + 4, x - 4:x + width + 4]
    return float(cv2.matchTemplate(roi, _glyph(name), cv2.TM_CCOEFF_NORMED).max())


def _right_panel(image):
    height, width = image.shape[:2]
    if height < 360 or width < height:
        return None
    # Keep the right-side anchors and normalize by height. Never stretch an
    # ultrawide scene to 16:9.
    crop = image[:, -round(height * 440 / 720):]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    if height != 720:
        gray = cv2.resize(gray, (440, 720), interpolation=cv2.INTER_AREA if height > 720 else cv2.INTER_LINEAR)
    return gray


def world_hud(image):
    """Classify only positively identified states. Coordinates are client pixels."""
    gray = _right_panel(image)
    if gray is None or _score(gray, "tab") < .67:
        return "unknown"
    alt, esc = _score(gray, "alt"), _score(gray, "esc")
    if alt >= .70 and alt - esc >= .12:
        return "compact"
    if esc >= .70 and esc - alt >= .12 and _score(gray, "f1") >= .65:
        return "expanded"
    return "unknown"
