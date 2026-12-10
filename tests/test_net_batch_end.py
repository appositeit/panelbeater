# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""When a network batch ends.

Same trap as USB: the scanner buffers sheets ahead of the host, so its hopper
sensor reads empty with sheets still waiting inside it. ScanSnap Home, in
captures/enrolment_wifi2/lan.pcapng, ends a batch like this:

    c2      GET_HW_STATUS            hopper reads empty
    e0      start the next sheet     status 0
    03      REQUEST SENSE            03/80/03, hopper empty
    d6      close

Run from the repository root:  python3 -m pytest tests
"""

from __future__ import annotations

import pytest

from panelbeater import scanning

JPEG = b"\x00\x00\xff\xd8\xff\xe0" + b"x" * 12000 + b"\xff\xd9"
SIDE_DONE = bytes([0xF0, 0, 0x60]) + bytes(15)  # key 0, EOM + ILI


def sense(key: int, asc: int, ascq: int) -> bytes:
    data = bytearray(0x12)
    data[0] = 0xF0
    data[2] = key
    data[7] = 0x0A
    data[0x0C] = asc
    data[0x0D] = ascq
    return bytes(data)


class FakeSession:
    """A scanner holding `sheets` sheets, answering as the capture does."""

    host = "scanner"
    mac = bytes(6)

    def __init__(self, sheets: int, after_e0_empty=(0x03, 0x80, 0x03)):
        self.buffered = sheets
        self.after_e0_empty = after_e0_empty
        self.sheet_started = False
        self.pending = None
        self.log: list[str] = []
        self.speculative_reads = 0

    def scsi(self, cdb, read_len=0, out=b"", collect=False, quiet=6.0):
        op = cdb[0]
        if op == 0xE0:
            self.log.append("e0")
            self.sheet_started = self.buffered > 0
            if self.sheet_started:
                self.buffered -= 1
            else:
                self.pending = sense(*self.after_e0_empty)
            return 0, b""
        if op == 0x03:
            self.log.append("sense")
            reply, self.pending = self.pending or SIDE_DONE, None
            return 0, reply
        if op == 0x28 and cdb[2] == 0x00:
            self.log.append("read")
            if not self.sheet_started:
                self.speculative_reads += 1
                return 0, b""
            return 0, JPEG
        if op == 0x28:
            self.log.append("desc")
            return 0, bytes(0x20)
        self.log.append(f"{op:02x}")
        return 0, bytes(read_len)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(scanning.time, "sleep", lambda s: None)


def sensor(monkeypatch, fake: FakeSession, honest: bool) -> None:
    """honest: paper shows while any is buffered. Otherwise always empty."""
    monkeypatch.setattr(
        scanning,
        "hopper_has_paper",
        lambda host, mac: honest and fake.buffered > 0,
    )


def test_reads_every_buffered_sheet_despite_empty_hopper_sensor(tmp_path, monkeypatch):
    fake = FakeSession(sheets=11)
    sensor(monkeypatch, fake, honest=False)
    sides = scanning.scan_batch(fake, str(tmp_path / "page"), log=lambda m: None)
    assert sides == 22
    assert fake.speculative_reads == 0


def test_batch_ends_exactly_as_scansnap_home_does(tmp_path, monkeypatch):
    fake = FakeSession(sheets=1)
    sensor(monkeypatch, fake, honest=True)
    assert scanning.scan_batch(fake, str(tmp_path / "page"), log=lambda m: None) == 2
    # From captures/enrolment_wifi2/lan.pcapng, after the setup commands.
    assert fake.log[5:] == [
        "e0", "read", "sense", "desc", "read", "sense", "desc",
        "e0", "sense", "d6",
    ]  # fmt: skip


def test_paper_showing_means_e0_is_followed_by_a_read(tmp_path, monkeypatch):
    # The path the capture shows working is left exactly as it was: no
    # REQUEST SENSE between e0 and READ while the sensor reports paper.
    fake = FakeSession(sheets=3)
    sensor(monkeypatch, fake, honest=True)
    scanning.scan_batch(fake, str(tmp_path / "page"), log=lambda m: None)
    e0s = [i for i, c in enumerate(fake.log) if c == "e0"]
    assert [fake.log[i + 1] for i in e0s] == ["read", "read", "read", "sense"]


def test_fault_mid_batch_still_closes_with_e0_and_d6(tmp_path, monkeypatch):
    fake = FakeSession(sheets=3)
    sensor(monkeypatch, fake, honest=True)
    real = fake.scsi

    def jam_on_second_sheet(cdb, *a, **kw):
        status, data = real(cdb, *a, **kw)
        if cdb[0] == 0x03 and fake.buffered == 1 and data == SIDE_DONE:
            return status, sense(0x03, 0x80, 0x01)
        return status, data

    fake.scsi = jam_on_second_sheet
    msgs: list[str] = []
    scanning.scan_batch(fake, str(tmp_path / "page"), log=msgs.append)
    assert any("paper jam" in m for m in msgs)
    assert fake.log[-2:] == ["e0", "d6"]


def test_unexpected_sense_after_e0_stops_without_a_read(tmp_path, monkeypatch):
    fake = FakeSession(sheets=1, after_e0_empty=(0x05, 0x24, 0x00))
    sensor(monkeypatch, fake, honest=False)
    msgs: list[str] = []
    assert scanning.scan_batch(fake, str(tmp_path / "page"), log=msgs.append) == 2
    assert fake.speculative_reads == 0
    assert fake.log[-3:] == ["e0", "sense", "d6"]
    assert any("sense key 0x5 asc 0x24 ascq 0x00 after e0" in m for m in msgs)


def test_keepalive_runs_between_every_sheet(tmp_path, monkeypatch):
    # The registration lapses ~46s after the last renewal, mid-scan or not, so
    # a long batch has to renew it as it goes.
    fake = FakeSession(sheets=5)
    sensor(monkeypatch, fake, honest=False)
    calls: list[int] = []
    scanning.scan_batch(
        fake,
        str(tmp_path / "page"),
        log=lambda m: None,
        keepalive=lambda: calls.append(fake.buffered),
    )
    assert calls == [4, 3, 2, 1, 0]
