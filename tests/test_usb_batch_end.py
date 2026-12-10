# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""When a USB batch ends.

The iX1500 pulls sheets into its own memory faster than they can be read out,
so its hopper sensor reads empty while sheets are still waiting inside it. A
batch that stopped on the sensor filed the first six sheets of an eleven-sheet
document and dropped the rest. The batch must end only when OBJECT POSITION is
refused, as ScanSnap Home does in captures/scansnap_home/usb.pcapng.

Run from the repository root:  python3 -m pytest tests
"""

from __future__ import annotations

from panelbeater.usb.scanner import UsbScanner

GOOD = bytes([0x53] + [0] * 12)
CHECK_CONDITION = bytes([0x53] + [0] * 8 + [0x02] + [0] * 3)
HOPPER_EMPTY_STATUS = bytes([0, 0, 0, 0x80] + [0] * 44)


def sense_bytes(key: int, asc: int, ascq: int) -> bytes:
    """REQUEST SENSE reply, laid out as in the capture."""
    data = bytearray(0x12)
    data[0] = 0xF0
    data[2] = key
    data[7] = 0x0A
    data[0x0C] = asc
    data[0x0D] = ascq
    return bytes(data)


class BufferingScanner:
    """A scanner that has already pulled every sheet into memory.

    Its hopper sensor reads empty from the start, but OBJECT POSITION succeeds
    once per buffered sheet. After that the feed is refused and sense reports
    whatever `end_sense` says.
    """

    def __init__(self, sheets: int, end_sense=(0x03, 0x80, 0x03)):
        self.buffered = sheets
        self.end_sense = end_sense
        self.pending_sense = (0, 0, 0)
        self.log: list[bytes] = []

    def hw_status(self, length: int = 0x20):
        self.log.append(b"\xc2\x00")
        return HOPPER_EMPTY_STATUS[:length], GOOD

    def command(self, cdb: bytes, read_len: int = 0, payload: bytes | None = None):
        op = cdb[0]
        self.log.append(bytes(cdb[:2]))
        if op == 0x31 and cdb[1] == 0x01:  # OBJECT POSITION feed
            if self.buffered == 0:
                self.pending_sense = self.end_sense
                return b"", CHECK_CONDITION
            self.buffered -= 1
            return b"", GOOD
        if op == 0x03:  # REQUEST SENSE
            data = sense_bytes(*self.pending_sense)
            self.pending_sense = (0, 0, 0)
            return data[:read_len], GOOD
        return b"", GOOD


class StubbedImaging(UsbScanner):
    """Skip setup and pixel handling; only the batch loop is under test."""

    def setup(self) -> None:
        self.width_px = 2612

    def read_sheet(self, timeout_s: float = 120.0) -> dict[int, bytes]:
        return {0x00: b"front", 0x80: b"back"}

    def to_jpeg(self, raw: bytes, quality: int = 90) -> bytes | None:
        return b"\xff" * 9000


def test_batch_reads_every_buffered_sheet_despite_empty_hopper_sensor(tmp_path):
    dev = BufferingScanner(sheets=11)
    sides = StubbedImaging(dev).scan_batch(str(tmp_path / "page"))
    assert sides == 22
    assert len(list(tmp_path.glob("page-*.jpg"))) == 22


def test_refused_feed_ends_batch_and_reads_sense(tmp_path):
    dev = BufferingScanner(sheets=2)
    scanner = StubbedImaging(dev)
    assert scanner.scan_batch(str(tmp_path / "page")) == 4
    assert scanner.last_fault == 0x03
    # The refused feed is followed by REQUEST SENSE, never by SCAN.
    feeds = [i for i, c in enumerate(dev.log) if c == b"\x31\x01"]
    assert len(feeds) == 3
    after = [c[0] for c in dev.log[feeds[-1] + 1 :]]
    assert after[0] == 0x03
    assert 0x1B not in after


def test_empty_hopper_on_first_sheet_scans_nothing(tmp_path):
    dev = BufferingScanner(sheets=0)
    scanner = StubbedImaging(dev)
    assert scanner.scan_batch(str(tmp_path / "page")) == 0
    assert scanner.last_fault == 0x03


def test_jam_is_reported_as_a_jam(tmp_path, capsys):
    dev = BufferingScanner(sheets=3, end_sense=(0x03, 0x80, 0x01))
    scanner = StubbedImaging(dev)
    assert scanner.scan_batch(str(tmp_path / "page")) == 6
    assert "sheet 4: paper jam" in capsys.readouterr().out


def test_unexpected_sense_stops_and_says_so(tmp_path, capsys):
    dev = BufferingScanner(sheets=1, end_sense=(0x05, 0x24, 0x00))
    scanner = StubbedImaging(dev)
    assert scanner.scan_batch(str(tmp_path / "page")) == 2
    out = capsys.readouterr().out
    assert "feed refused: status 0x02 sense key 0x5 asc 0x24 ascq 0x00" in out
    assert "sheet 2: feed refused" in out


def test_every_feed_is_preceded_by_get_hw_status(tmp_path):
    # Sides ended cleanly in 0x55 filler only while this was sent; without it
    # they ran to the 42MB ceiling with a blank tail. See start_sheet().
    dev = BufferingScanner(sheets=3)
    StubbedImaging(dev).scan_batch(str(tmp_path / "page"))
    feeds = [i for i, c in enumerate(dev.log) if c == b"\x31\x01"]
    assert len(feeds) == 4
    assert all(dev.log[i - 1] == b"\xc2\x00" for i in feeds)
