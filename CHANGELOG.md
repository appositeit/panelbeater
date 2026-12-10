# Changelog

## Unreleased

- **Resolution can be set over Wi-Fi**: 150, 200, 300 or 600 dpi, with the
  `resolution` setting that until now applied only over USB. 300 stays the
  default. At 600 dpi a side no longer fits ScanSnap Home's 3 MB read, so the
  read grows with the resolution, and the scanner's JPEG header, which gives
  the maximum page length at 600 dpi, is corrected to the length scanned.
- **USB pages end where the paper does.** The USB path found the end of a
  side by watching for the scanner's 0x55 padding, but in some sessions the
  scanner pads with zeros instead. Every side then ran to the 42 MB safety
  limit and came out 17.8 inches long, with a white tail, blank backs that
  were no longer recognised as blank, and half the speed. A side now ends at
  the READ the scanner answers with CHECK CONDITION, keeping only the bytes
  its sense data says are image, as ScanSnap Home does.
- **USB PDFs have the right page size.** USB pages were saved without their
  resolution, so the PDF builder assumed 96 dpi and a 300 dpi page came out
  about 27 inches wide. Wi-Fi pages were not affected.
- **Blank-page removal sizes its test from each page's resolution**, so it
  judges a 150 or 600 dpi page the same way as a 300 dpi one.
- **Long USB batches are no longer cut in half.** The iX1500 pulls sheets into
  its own memory faster than they can be read out over USB, so its hopper
  sensor reads empty while half the batch is still inside it. The USB path
  stopped on that sensor, filing the first six sheets of an eleven-sheet
  document and silently dropping the rest, although every sheet had physically
  gone through. A batch now ends only when the scanner refuses the next feed
  (sense 03/80/03), which is what ScanSnap Home does.
- **The same over Wi-Fi.** The network path also stopped on the hopper
  sensor. It now ends a batch the way ScanSnap Home does in a capture: with
  the hopper reading empty it starts one more sheet anyway, and stops only
  when the scanner answers that there is nothing behind it. This also
  corrects the protocol notes, which said that answer never arrives over the
  network.
- **Long Wi-Fi batches no longer get cut off.** The scanner drops a host about
  46 seconds after its last registration, even in the middle of a scan, and
  nothing renewed the registration while a batch was running. A long batch
  was cut off at sheet 16, with paper still in the hopper and the panel
  flashing "disconnected". The registration is now renewed between sheets.
- **A scan that fails part-way files what it already has.** Before, any
  failure threw away every side of the batch, so a connection lost on the
  last sheet cost the whole document.
- **The first press after the scanner wakes is no longer lost.** The iX1500
  powers itself off after a spell idle (4 hours by default) and drops off USB
  when it does. The USB daemon took that for a pulled cable and moved to the
  network, then stayed there when the scanner came back on USB, so the first
  press went to a USB host nobody was running. `transport = auto` now follows
  the cable both ways: the USB daemon leaves only if the scanner answers on the
  network, and the network daemon moves to USB when the cable appears.
- **Re-arming after the scanner comes back on USB is retried** at 3, 10, 25 and
  55 seconds. It appears on USB before it has finished booting, so a single
  arm could fail and leave the panel unarmed until the next regular re-arm.
- **Switching on after a quiet spell** counts as activity, so `dim_after` no
  longer darkens the panel seconds after power-on.
- **A dark-state deadlock is fixed**: a scanner that rebooted, or was
  unreachable, while the panel was dark could be left with nobody registered
  until the service was restarted.

## 0.1.0 — first release

Panel-button scanning for the ScanSnap iX1500 on Linux, over Wi-Fi or USB,
without vendor software.

- **The Scan button works.** The panel is a client of whatever host holds a
  registration; panelbeater holds it, watches for presses, and scans.
- **Enrolment.** Your machine joins the scanner's host list and appears on the
  panel by name, alongside any others.
- **Batches.** Multi-sheet duplex from the ADF, blank reverse sides dropped,
  assembled into one PDF with a text layer if `ocrmypdf` is present.
- **Rename hooks.** Any executable that takes a path. Three examples ship, from
  three lines of shell to a local LLM; no LLM is required, and a hook that
  fails cannot lose a scan.
- **Staging.** Documents are named before they are filed, so a folder watcher
  such as paperless-ngx cannot take the file mid-rename.
- **Idle dimming.** Optional `dim_after`, for a scanner that lives somewhere
  you sleep.
- **Two transports.** Network and USB; USB needs no enrolment and no Wi-Fi and
  supports resolution and colour mode, but is exclusive with SANE.
- **`docs/PROTOCOL.md`.** The protocol, written for someone implementing it
  elsewhere — including a section on claims that turned out to be wrong, and
  the measurements that refuted them.

Known limitations are listed in the README; the notable ones are that a USB
cable disables the network path entirely, and that resolution is fixed at 300
dpi colour over the network because the parameter block is only partly decoded.
