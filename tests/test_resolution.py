# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""Scanning at a resolution other than 300 dpi.

Over Wi-Fi the resolution is two fields in the d4 block. At 600 dpi two more
things change, both measured on the iX1500 on 10/12/2026:

* A side must arrive in one READ. A 3 MB READ cut a 600 dpi side off at 9.7in,
  and the scanner refused to give the rest (sense 05/26/00).
* The JPEG header claims the scanner's maximum length, 8912 lines, and the
  data stops where the paper did; the geometry read after the side has the
  real count.

Run from the repository root:  python3 -m pytest tests
"""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from panelbeater import blank, scanning
from panelbeater.usb.scanner import UsbScanner

SIDE_DONE = bytes([0xF0, 0, 0x60]) + bytes(15)  # key 0, EOM + ILI


def jpeg(
    width: int,
    height: int,
    dpi: int = 300,
    claimed: int | None = None,
    noisy: bool = False,
) -> bytes:
    """A JPEG with some ink on it, its header optionally claiming more lines.

    noisy: random pixels, so a small test page is over the 10 KB below which
    scan_batch takes a side to have no image.
    """
    if noisy:
        a = np.random.default_rng(0).integers(
            0, 256, (height, width, 3), dtype=np.uint8
        )
    else:
        a = np.full((height, width, 3), 240, dtype=np.uint8)
    a[height // 4 : height // 2, width // 4 : width // 2] = 0
    out = io.BytesIO()
    Image.fromarray(a).save(out, "JPEG", dpi=(dpi, dpi))
    data = out.getvalue()
    if claimed:
        at = scanning.sof_offset(data)
        data = data[: at + 5] + claimed.to_bytes(2, "big") + data[at + 7 :]
    return data


def height_of(data: bytes) -> int:
    with Image.open(io.BytesIO(data)) as im:
        return im.height


# -- the d4 block ------------------------------------------------------------


def test_300_dpi_is_the_capture_unchanged():
    assert scanning.d4_params(300) == scanning.D4_CAPTURED


@pytest.mark.parametrize("dpi", [150, 200, 600])
def test_only_the_resolution_fields_change(dpi):
    got = scanning.d4_params(dpi)
    changed = [i for i in range(80) if got[i] != scanning.D4_CAPTURED[i]]
    assert set(changed) <= {0x22, 0x23, 0x24, 0x25}
    assert got[0x22:0x24] == got[0x24:0x26] == dpi.to_bytes(2, "big")


@pytest.mark.parametrize("dpi", [7, 400, 1200])
def test_a_resolution_the_scanner_does_not_offer_is_refused(dpi):
    # The scanner itself accepts any value in d4, even 7 and 5000, so the
    # check has to be ours.
    with pytest.raises(ValueError, match="150, 200, 300, 600"):
        scanning.d4_params(dpi)


# -- READ size ---------------------------------------------------------------


@pytest.mark.parametrize("dpi", [150, 200, 300])
def test_300_dpi_and_below_read_what_scansnap_home_reads(dpi):
    assert scanning.read_len(dpi) == 0x300000


def test_600_dpi_reads_four_times_as_much():
    assert scanning.read_len(600) == 0xC00000
    assert scanning.read_len(600) < 1 << 24  # the CDB's length field is 3 bytes


# -- the JPEG header ---------------------------------------------------------


def test_a_header_claiming_the_maximum_is_cut_to_the_lines_scanned():
    data = jpeg(64, 96, claimed=400)
    assert height_of(data) == 400
    assert height_of(scanning.fit_height(data, 96)) == 96


def test_a_header_rounded_up_to_a_whole_block_is_left_alone():
    # 300 dpi: 3672 lines scanned, 3680 in the header.
    data = jpeg(64, 96, claimed=104)
    assert scanning.fit_height(data, 96) == data


def test_no_line_count_leaves_the_jpeg_alone():
    data = jpeg(64, 96, claimed=400)
    assert scanning.fit_height(data, None) == data


def test_the_frame_header_is_found_past_a_segment_holding_its_bytes():
    # An APP1 segment whose payload happens to contain FF C0. Searching for
    # the bytes instead of walking the segments would rewrite this one.
    payload = b"Exif\x00\x00" + b"\xff\xc0\x00\x11\x08\x7f\x7f" * 4
    app1 = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    claimed = jpeg(64, 96, claimed=400)
    data = claimed[:2] + app1 + claimed[2:]
    assert scanning.sof_offset(data) == scanning.sof_offset(claimed) + len(app1)
    fixed = scanning.fit_height(data, 96)
    assert height_of(fixed) == 96
    assert fixed[2 : 2 + len(app1)] == app1


# -- a whole batch at 600 dpi --------------------------------------------------


class Scanner600:
    """One sheet at 600 dpi: header claims 400 lines, the paper had 96."""

    host = "scanner"
    mac = bytes(6)

    def __init__(self):
        self.d4 = b""
        self.read_lens: list[int] = []
        self.sheets = 1
        self.started = False
        self.pending = None

    def scsi(self, cdb, read_len=0, out=b"", collect=False, quiet=6.0):
        op = cdb[0]
        if op == 0xD4:
            self.d4 = out
        elif op == 0xE0:
            self.started = self.sheets > 0
            self.sheets -= 1
            if not self.started:
                self.pending = bytes([0xF0, 0, 3]) + bytes(9) + b"\x80\x03" + bytes(4)
        elif op == 0x03:
            reply, self.pending = self.pending or SIDE_DONE, None
            return 0, reply
        elif op == 0x28 and cdb[2] == 0x00:
            self.read_lens.append(int.from_bytes(cdb[6:9], "big"))
            return 0, b"\x00\x00" + jpeg(320, 96, dpi=600, claimed=400, noisy=True)
        elif op == 0x28:
            # Geometry: most width, most lines, width, lines, dpi.
            return 0, b"".join(
                v.to_bytes(4, "big") for v in (320, 400, 320, 96, 600)
            ) + bytes(12)
        return 0, bytes(read_len)


def test_a_600_dpi_batch(monkeypatch, tmp_path):
    monkeypatch.setattr(scanning.time, "sleep", lambda s: None)
    monkeypatch.setattr(scanning, "hopper_has_paper", lambda host, mac: False)
    fake = Scanner600()
    sides = scanning.scan_batch(
        fake, str(tmp_path / "page"), log=lambda m: None, resolution=600
    )
    assert sides == 2
    assert fake.d4[0x22:0x26] == bytes.fromhex("02580258")
    assert fake.read_lens == [0xC00000, 0xC00000]
    for p in sorted(tmp_path.glob("page-*.jpg")):
        with Image.open(p) as im:
            assert im.height == 96
            assert im.info["dpi"] == (600, 600)


# -- blank detection and USB pages ----------------------------------------------


def test_blank_detection_sizes_its_block_from_the_jpeg(tmp_path):
    p = tmp_path / "page.jpg"
    p.write_bytes(jpeg(1200, 1200, dpi=600))
    assert blank.max_block_ink(str(p)) == blank.max_block_ink(str(p), dpi=600)
    assert blank.max_block_ink(str(p)) != blank.max_block_ink(str(p), dpi=300)


def test_usb_pages_carry_their_resolution():
    # Without it img2pdf assumes 96 dpi: a 300 dpi page 27in wide in the PDF.
    s = UsbScanner(None, resolution=600)
    s.width_px = 40
    raw = bytes(range(256)) * (40 * 3 * 20 // 256 + 1)
    with Image.open(io.BytesIO(s.to_jpeg(raw[: 40 * 3 * 20]))) as im:
        assert im.info["dpi"] == (600, 600)
