# Copyright (C) 2026 Roland Schneider
# SPDX-License-Identifier: GPL-2.0-or-later
"""Trim the white border the scanner leaves around a smaller sheet.

The iX1600 always scans the full A4 window over the network -- the vendor
software crops to the content client-side, which is why its output has no
border and ours did (issue #18). This finds the bounding box of dark pixels
and crops to it plus a small margin.

Requires Pillow and numpy, like blank removal. Without them autocrop is
skipped and every side is filed uncropped.
"""
from __future__ import annotations

from typing import Callable

DARK = 200          # grayscale below this counts as ink
MIN_HITS = 3        # rows/cols need this many ink pixels; kills dust specks
MARGIN_PX = 24      # kept around the content, ~5 mm at 300 dpi
FULL_SKIP = 0.98    # crop less than this fraction of the area: leave alone


def available() -> bool:
    try:
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


def content_box(path: str) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) of the ink, or None if nothing to crop."""
    import numpy as np
    from PIL import Image

    with Image.open(path) as im:
        w, h = im.size
        g = np.asarray(im.convert("L"))
    ink = g < DARK
    rows = np.count_nonzero(ink, axis=1)
    cols = np.count_nonzero(ink, axis=0)
    hit_r = np.nonzero(rows >= MIN_HITS)[0]
    hit_c = np.nonzero(cols >= MIN_HITS)[0]
    if len(hit_r) == 0 or len(hit_c) == 0:
        return None  # blank or noise-only: leave as is
    top, bottom = int(hit_r[0]), int(hit_r[-1]) + 1
    left, right = int(hit_c[0]), int(hit_c[-1]) + 1
    if (bottom - top) * (right - left) >= FULL_SKIP * w * h:
        return None  # already (nearly) full-page
    return (max(0, left - MARGIN_PX), max(0, top - MARGIN_PX),
            min(w, right + MARGIN_PX), min(h, bottom + MARGIN_PX))


def crop_pages(paths: list[str], log: Callable[[str], None] = print) -> list[str]:
    """Crop each side in place; returns the (unchanged) list of paths."""
    if not available():
        log("  autocrop needs Pillow and numpy; skipping")
        return paths
    from PIL import Image

    for p in paths:
        try:
            box = content_box(p)
            if box is None:
                continue
            with Image.open(p) as im:
                im.crop(box).save(p, quality=90)
            log(f"  cropped to content: {p}")
        except Exception as exc:  # noqa: BLE001 — never lose a scan to a crop
            log(f"  autocrop failed for {p}: {exc}")
    return paths
