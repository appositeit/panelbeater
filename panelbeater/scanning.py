# Copyright (C) 2026 Jenna Nelson
# SPDX-License-Identifier: GPL-2.0-or-later
"""Running a scan batch over the network transport.

The scanner returns JPEG directly, so there is no image decoding here -- the
bytes are written out as they arrive.
"""

from __future__ import annotations

import time
from typing import Callable

from .protocol import hw_status
from .session import Session

# The d4 scan-parameter block, captured from ScanSnap Home at 300 dpi colour
# (captures/enrolment_wifi2/lan.pcapng). Only the resolution is changed; the
# rest is sent as captured. Known fields:
#   0x22-0x23  x resolution, dpi            0x012c = 300
#   0x24-0x25  y resolution, dpi
#   0x2c-0x2d  width, 1/1200 inch           0x28d0 = 10448 = 8.71in
#   0x30-0x31  length, 1/1200 inch          0x45a4 = 17828 = 14.86in
# Width and length are in 1/1200 inch whatever the resolution. The first 32
# bytes are not decoded. Zeroing the bytes past 32, which a capture read
# without reassembling the TCP stream shows as padding, makes d4 fail.
D4_CAPTURED = bytes.fromhex(
    "00030101d000c1808080908080008001000000000000000000000000000000300010012c012c0581"
    "0000000028d0000045a4000000000000000000000000000000000000000000000000000000000000"
)
assert len(D4_CAPTURED) == 80, "d4 parameter block must be exactly 80 bytes"
D4_RESOLUTION = 0x22

# What ScanSnap Home offers for colour: Normal, Fine, Superfine, Excellent.
RESOLUTIONS = (150, 200, 300, 600)

# Bytes ScanSnap Home asks for in a side's image READ, at 300 dpi.
READ_LEN = 0x300000


def d4_params(resolution: int = 300) -> bytes:
    """The d4 block for a scan at `resolution` dpi in both axes."""
    if resolution not in RESOLUTIONS:
        raise ValueError(
            f"resolution {resolution} is not one the scanner offers over Wi-Fi "
            f"({', '.join(map(str, RESOLUTIONS))})"
        )
    buf = bytearray(D4_CAPTURED)
    for at in (D4_RESOLUTION, D4_RESOLUTION + 2):
        buf[at : at + 2] = resolution.to_bytes(2, "big")
    return bytes(buf)


def as_jpeg(raw: bytes) -> bytes | None:
    """Image data arrives with a couple of leading bytes before the SOI."""
    i = raw.find(b"\xff\xd8\xff")
    if i < 0:
        return None
    j = raw.rfind(b"\xff\xd9")
    return raw[i : j + 2] if j > i else raw[i:]


def decode_sense(b: bytes) -> tuple[int, int, int, bool, bool] | None:
    """REQUEST SENSE, per sane-backends fujitsu-scsi.h.

    Byte 2 holds the sense key plus the EOM and ILI flags; ASC and ASCQ are at
    0x0c and 0x0d.
    """
    if len(b) < 0x0E:
        return None
    return (b[2] & 0x0F, b[0x0C], b[0x0D], bool(b[2] & 0x40), bool(b[2] & 0x20))


SENSE_CDB = bytes([0x03, 0, 0, 0, 0x12, 0])


def read_len(resolution: int) -> int:
    """Bytes to ask for in a side's image READ at `resolution` dpi.

    A side has to come in ONE READ. After a READ that fills its buffer the
    scanner answers REQUEST SENSE with ILLEGAL REQUEST (05/26/00) and the rest
    of the side is lost, so there is no reading it in pieces (measured
    10/12/2026: a 600 dpi side cut off at 9.7in by a 3 MB READ).

    ScanSnap Home's 3 MB is kept for 300 dpi and below. Above that the request
    grows with the pixel count: 12 MB at 600 dpi, where a side of text runs to
    3-4 MB.
    """
    return max(READ_LEN, READ_LEN * resolution * resolution // (300 * 300))


def read_side(
    s: Session, side: int, last: int, length: int
) -> tuple[bytes, tuple | None]:
    """One side's image in one READ, then REQUEST SENSE: (data, decoded sense).

    After a complete side the sense has EOM and ILI set, and its information
    field holds the part of the READ left unused (2,405,722 of 3 MB for a
    740,006-byte side in the vendor capture).
    """
    cdb = bytes([0x28, 0, 0, 0x02, 0, side, *length.to_bytes(3, "big"), 0, last, 0])
    _st, data = s.scsi(cdb, length, collect=True, quiet=20)
    _, sense = s.scsi(SENSE_CDB, 0x12)
    return data, decode_sense(sense)


def read_lines(s: Session, side: int) -> int | None:
    """How many lines the scanner actually scanned on the side just read.

    ScanSnap Home reads these 32 bytes after every side: width and length
    twice, then the resolution. At 300 dpi, 0a30 1168 0a30 0e58 012c is
    2608 x 4456, the most the scanner would scan, then 2608 x 3672, what it
    did.
    """
    _, desc = s.scsi(bytes([0x28, 0, 0x80, 0, 0, side, 0, 0, 0x20, 0, 0, 0]), 0x20)
    if len(desc) < 16:
        return None
    return int.from_bytes(desc[12:16], "big")


def sof_offset(jpg: bytes) -> int | None:
    """Where a JPEG's frame header (SOF0-SOF2) starts, or None."""
    i = 2
    while i + 4 <= len(jpg) and jpg[i] == 0xFF:
        marker = jpg[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            return i
        if marker == 0xDA:  # start of scan: there was no frame header
            return None
        i += 2 + int.from_bytes(jpg[i + 2 : i + 4], "big")
    return None


def fit_height(jpg: bytes, lines: int | None) -> bytes:
    """Correct a JPEG whose header claims more lines than were scanned.

    At 600 dpi the scanner encodes as it scans, before it knows how long the
    paper is, so the frame header declares its maximum (8912 lines, 14.85in)
    and the data stops where the paper did. Decoders fill the difference with
    flat grey: a 12.2in page came out 14.85in with 2.6in of grey under it.
    Rewriting the header's height to the real line count crops that off
    without re-encoding.

    At 300 dpi the header is right, rounded up to a whole 16-line block (3680
    lines for 3672 scanned), and is left alone.
    """
    at = sof_offset(jpg)
    if at is None or not lines:
        return jpg
    height = int.from_bytes(jpg[at + 5 : at + 7], "big")
    if height - lines < 16:
        return jpg
    return jpg[: at + 5] + lines.to_bytes(2, "big") + jpg[at + 7 :]


# (key, asc, ascq) -> (why the batch stopped, was it a clean finish).
BATCH_END = {
    (0x03, 0x80, 0x03): ("hopper empty", True),
    (0x03, 0x80, 0x01): ("paper jam", False),
    (0x03, 0x80, 0x02): ("cover open", False),
    (0x03, 0x80, 0x04): ("unusual paper", False),
    (0x03, 0x80, 0x07): ("double feed", False),
    (0x03, 0x80, 0x08): ("no paper picked", False),
}


def hopper_has_paper(host: str, mac: bytes) -> bool:
    """Is another sheet waiting?

    Asked on a SEPARATE connection. The scan connection has to carry the
    d5/d8/e9/d4 sequence and nothing in front of it, or d4 fails with -1.
    """
    try:
        g = hw_status(host, mac)
    except OSError:
        return False
    return len(g) > 4 and not (g[3] & 0x80)


def scan_batch(
    s: Session,
    out_prefix: str,
    max_sheets: int = 100,
    log: Callable[[str], None] = print,
    keepalive: Callable[[], None] | None = None,
    resolution: int = 300,
) -> int:
    """Scan every sheet in the hopper. Returns the number of sides written.

    The caller must already have registered, opened a session, selected a
    profile and called connect(). `keepalive`, if given, is called between
    sheets: the registration has to be renewed during a long batch or the
    scanner drops the job.
    """
    setup = [
        ("d5 (01)", [0xD5, 0, 0, 0x01, 0x08, 0x08], 8, bytes(8)),
        ("d8 begin", [0xD8, 0, 0, 0, 0, 0], 0, b""),
        ("e9 config", [0xE9, 0, 0, 0, 0, 0, 0, 0x20, 0, 0], 0, b""),
        ("d4 params", [0xD4, 0, 0, 0, 0x50, 0], 0, d4_params(resolution)),
        ("d5 (00)", [0xD5, 0, 0, 0x00, 0x08, 0x08], 8, bytes(8)),
    ]
    for label, cdb, rl, out in setup:
        st, _ = s.scsi(bytes(cdb), rl, out)
        log(f"  {label:<10} {st}")
        if st != 0:
            log(f"  aborting: {label} failed")
            return 0

    time.sleep(2)
    length = read_len(resolution)

    # Sides are numbered sequentially rather than named, so a plain
    # lexicographic glob puts them in page order. "-back" sorts before
    # "-front", which silently reversed every sheet.
    pages = 0
    stopped = f"reached the {max_sheets}-sheet limit"
    done = False
    # scan_to_dir checked for paper before connecting.
    paper = True
    # True once an e0 has turned out to have no sheet behind it. That e0 is
    # the one that tells the scanner the batch is over, so the finally block
    # must not send a second one.
    ended_by_e0 = False
    try:
        for sheet in range(1, max_sheets + 1):
            # e0 starts THIS sheet, not the batch. The USB capture reissues the
            # equivalent (SET_WINDOW + OBJ_POS + SCAN) for every page. Sending
            # one e0 for the whole batch makes sheet 2 read back 2 bytes with
            # paper still in the hopper.
            st, _ = s.scsi(bytes([0xE0, 0, 0, 0, 0, 0]))
            log(f"  sheet {sheet} e0 START {st}")
            if st != 0:
                stopped = f"e0 refused for sheet {sheet} (status {st})"
                break

            if not paper:
                # The hopper sensor reads empty, but that does NOT end the
                # batch: the scanner pulls sheets into its own memory faster
                # than we read them, so it may still hold several. Stopping on
                # the sensor silently dropped them. Ask the scanner instead,
                # exactly as ScanSnap Home does in
                # captures/enrolment_wifi2/lan.pcapng: with the hopper reading
                # empty it still sends e0, then REQUEST SENSE, and 03/80/03
                # means there was nothing behind that e0. It never READs after
                # such an e0 -- an empty read is what wedges the panel.
                _, sense = s.scsi(bytes([0x03, 0, 0, 0, 0x12, 0]), 0x12)
                d = decode_sense(sense)
                key, asc, ascq = d[:3] if d else (None, None, None)
                if (key, asc, ascq) == (0x03, 0x80, 0x03):
                    stopped, ended_by_e0 = "hopper empty", True
                    break
                # 03/80/13 is "still scanning, not ready yet" on USB.
                if key != 0 and (key, asc, ascq) != (0x03, 0x80, 0x13):
                    stopped = (
                        "no readable sense after e0"
                        if d is None
                        else f"sense key {key:#x} asc {asc:#04x} ascq {ascq:#04x} after e0"
                    )
                    ended_by_e0 = True
                    break
                log(f"  sheet {sheet} was waiting in the scanner's memory")

            got = 0
            for side, tag, last in ((0x00, "front", 0), (0x80, "back", 1)):
                raw, d = read_side(s, side, last, length)
                if len(raw) >= length:
                    log(
                        f"  sheet {sheet} {tag:<6} filled the whole {length:,}-byte "
                        "READ: this side is cut short"
                    )
                if d:
                    key, asc, ascq, eom, ili = d
                    # After a side the key stays 0 through the last sheet; the
                    # batch-ending 03/80/03 only comes after an e0 with nothing
                    # behind it (see above). This stays to catch real faults:
                    # jam, cover open, double feed.
                    log(
                        f"  sheet {sheet} {tag:<6} sense key={key:#x} "
                        f"asc={asc:#04x} ascq={ascq:#04x} "
                        f"eom={int(eom)} ili={int(ili)}"
                    )
                    end = BATCH_END.get((key, asc, ascq))
                    if end:
                        stopped, done = end[0], True
                    elif key != 0:
                        stopped = f"sense key {key:#x} asc {asc:#04x} ascq {ascq:#04x}"
                        done = True
                lines = None if done else read_lines(s, side)

                jpg = as_jpeg(raw)
                if jpg and len(jpg) > 10000:
                    jpg = fit_height(jpg, lines)
                    pages += 1
                    path = f"{out_prefix}-{pages:04d}.jpg"
                    with open(path, "wb") as fh:
                        fh.write(jpg)
                    log(f"  sheet {sheet} {tag:<6} {len(jpg):>9,} bytes -> {path}")
                    got += 1
                else:
                    log(f"  sheet {sheet} {tag:<6} no image ({len(raw)} bytes)")
                if done:
                    log(f"  sheet {sheet} {tag:<6} -> {stopped}")
                    break

            if done:
                break
            if not got:
                stopped = "no image data"
                break
            # Decides only whether the next e0 is followed by a READ (paper
            # showing) or by REQUEST SENSE to ask whether a sheet is still
            # buffered -- never whether to stop. ScanSnap Home reads it here
            # too.
            if keepalive:
                keepalive()
            paper = hopper_has_paper(s.host, s.mac)
        log(f"  batch ended: {stopped}")
    finally:
        # Terminate even if the batch failed. Without these the panel sits on
        # "Scanning..." and eventually reports the connection was lost -- and a
        # crashed handler is exactly when that happens.
        #
        # An e0 with no paper behind it tells the scanner the batch is over;
        # d6 then closes it. If the loop already sent that e0, only d6 is left.
        tail = [("d6 finish", [0xD6, 0, 0, 0, 0, 0])]
        if not ended_by_e0:
            tail.insert(0, ("e0 end", [0xE0, 0, 0, 0, 0, 0]))
        for label, cdb in tail:
            try:
                st, _ = s.scsi(bytes(cdb))
                log(f"  {label:<10} {st}")
            except OSError as exc:
                log(f"  {label:<10} could not send: {exc}")
    return pages


def scan_to_dir(
    host: str,
    host_id: str,
    out_prefix: str,
    prof_id: str = "",
    max_sheets: int = 100,
    skip_register: bool = False,
    log: Callable[[str], None] = print,
    keepalive: Callable[[], None] | None = None,
    resolution: int = 300,
) -> int:
    """Full scan: register, select a profile, check for paper, scan."""
    # Refuse a resolution the scanner does not offer before registering.
    d4_params(resolution)
    s = Session(host, host_id)
    if skip_register:
        log("using the existing registration")
    else:
        ok, why = s.register(on_wait=lambda: log("  scanner held by another host..."))
        if not ok:
            log(f"  registration failed: {why}")
            return 0
        log("registered")

    log(f"  session    {s.open_session()}")

    prof = prof_id
    if not prof:
        ps = s.profiles()
        if not ps:
            log("  could not read the profile list")
            return 0
        prof = ps[0]["prof_id"]
        log(f"  profile    {ps[0].get('prof_name')!r} ({prof})")
    log(f"  select     {s.select_profile(prof)}")

    if not hopper_has_paper(host, s.mac):
        log("no paper in the ADF")
        return 0

    s.connect()
    try:
        return scan_batch(
            s,
            out_prefix,
            max_sheets,
            log=log,
            keepalive=keepalive,
            resolution=resolution,
        )
    finally:
        s.close()
