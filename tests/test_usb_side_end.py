# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""Where a USB side ends.

The READ that reaches the end of a side comes back CHECK CONDITION, and the
REQUEST SENSE after it has EOM and ILI set, with the bytes NOT delivered in
the information field. ScanSnap Home does exactly this in
captures/scansnap_home/usb.pcapng. The padding after the page varies between
sessions: 0x55 filler in some, zeros in others (10/12/2026). Watching for
filler alone ran every zero-padded side to the 42 MB ceiling.

Run from the repository root:  python3 -m pytest tests
"""

from __future__ import annotations

import pytest

from panelbeater.usb.scanner import UsbScanner

GOOD = bytes([0x53] + [0] * 12)
CHECK_CONDITION = bytes([0x53] + [0] * 8 + [0x02] + [0] * 3)
INK = 0x80  # image bytes: neither filler nor zero


def sense_bytes(key=0, asc=0, ascq=0, eom=False, ili=False, info=0) -> bytes:
    data = bytearray(0x12)
    data[0] = 0xF0
    data[2] = key | (0x40 if eom else 0) | (0x20 if ili else 0)
    data[3:7] = info.to_bytes(4, "big")
    data[7] = 0x0A
    data[0x0C] = asc
    data[0x0D] = ascq
    return bytes(data)


class SideScanner:
    """Serves `sides` bytes of image per window, then pads like the scanner."""

    def __init__(self, sides: dict[int, int], padding: int, fault=None):
        self.left = dict(sides)
        self.padding = padding
        self.fault = fault  # (key, asc, ascq) to raise on the first READ
        self.pending = None
        self.reads = 0

    def command(self, cdb: bytes, read_len: int = 0, payload: bytes | None = None):
        op = cdb[0]
        if op == 0x03:
            data, self.pending = self.pending or sense_bytes(), None
            return data[:read_len], GOOD
        if op != 0x28:
            return b"", GOOD
        self.reads += 1
        w = cdb[5]
        n = int.from_bytes(cdb[6:9], "big")
        if self.fault:
            self.pending, self.fault = sense_bytes(*self.fault), None
            return bytes([self.padding]) * n, CHECK_CONDITION
        left = self.left[w]
        if left > n:
            self.left[w] -= n
            return bytes([INK]) * n, GOOD
        # The side ends inside this READ. The transfer is still n bytes long.
        self.left[w] = 0
        self.pending = sense_bytes(eom=True, ili=True, info=n - left)
        return bytes([INK]) * left + bytes([self.padding]) * (n - left), CHECK_CONDITION


def scanner_for(dev) -> UsbScanner:
    s = UsbScanner(dev, resolution=300)
    s.width_px = 2612
    return s


@pytest.mark.parametrize("padding", [0x00, 0x55], ids=["zeros", "filler"])
def test_a_side_ends_at_the_reads_check_condition(padding):
    sizes = {0x00: 3 * 0xFFEE + 1234, 0x80: 2 * 0x10000 + 4321}
    dev = SideScanner(sizes, padding)
    sides = scanner_for(dev).read_sheet(timeout_s=5)
    assert {w: len(b) for w, b in sides.items()} == sizes
    assert all(set(b) == {INK} for b in sides.values())
    assert dev.reads == 4 + 3  # no READ past each side's end


def test_a_side_that_fills_its_last_read_exactly():
    sizes = {0x00: 2 * 0xFFEE, 0x80: 2 * 0x10000}
    dev = SideScanner(sizes, 0x00)
    sides = scanner_for(dev).read_sheet(timeout_s=5)
    assert {w: len(b) for w, b in sides.items()} == sizes


def test_a_fault_during_a_side_is_kept_and_reported(capsys):
    dev = SideScanner({0x00: 100_000, 0x80: 100_000}, 0x00, fault=(0x03, 0x80, 0x01))
    s = scanner_for(dev)
    s.read_sheet(timeout_s=5)
    assert s.last_fault == 0x01
    assert "READ refused, sense key 0x3 asc 0x80 ascq 0x01" in capsys.readouterr().out
