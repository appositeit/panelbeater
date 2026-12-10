# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""A batch that fails part-way files what it already scanned.

A Wi-Fi batch lost its connection on the 32nd side and the daemon discarded the
31 good ones. Run from the repository root:  python3 -m pytest tests
"""

from __future__ import annotations

from types import SimpleNamespace

from panelbeater import daemon

CFG = SimpleNamespace(
    get=lambda key, default=None: default, num=lambda key, default=0: default
)


def test_network_capture_keeps_sides_scanned_before_a_dropped_connection(monkeypatch):
    def drops_after_three(host, host_id, out_prefix, **kw):
        for i in range(1, 4):
            with open(f"{out_prefix}-{i:04d}.jpg", "wb") as fh:
                fh.write(b"jpeg")
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(daemon, "scan_to_dir", drops_after_three)
    msgs: list[str] = []
    pages, work = daemon.capture(CFG, "scanner", "00" * 8, log=msgs.append)
    try:
        assert [p.rsplit("-", 1)[1] for p in pages] == [
            "0001.jpg",
            "0002.jpg",
            "0003.jpg",
        ]
        assert any("filing the 3 side(s) already scanned" in m for m in msgs)
    finally:
        daemon.cleanup(work)


def test_network_capture_with_nothing_scanned_files_nothing(monkeypatch):
    def fails_at_once(host, host_id, out_prefix, **kw):
        raise ConnectionResetError(104, "Connection reset")

    monkeypatch.setattr(daemon, "scan_to_dir", fails_at_once)
    msgs: list[str] = []
    pages, work = daemon.capture(CFG, "scanner", "00" * 8, log=msgs.append)
    daemon.cleanup(work)
    assert pages == []
    assert msgs == ["  scan failed: [Errno 104] Connection reset"]
