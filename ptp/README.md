# PTP test firmware (experimental, RAM only)

An iPhone or iPad app can't read frames from OpenPole the way the Android app does: iOS
gives apps no general USB access. It does let apps talk to USB still-image cameras (PTP,
ISO 15740) through Apple's ImageCaptureCore, including sending them raw PTP commands with
data in either direction (`ICCameraDevice.requestSendPTPCommand`). So the plan for iOS is
an OpenPole mode that shows up as a PTP camera, loaded through the MIDI starter
(starter/README.md).

That plan is blocked for now: the one camera tried did not store the starter in its boot
EEPROM (2026-12-10, most likely write-protected on the board), and without the starter an
iPhone or iPad has no way to load OpenPole. An M-series iPad could instead load and read
the camera itself through a DriverKit USB driver, which needs no PTP mode.

`ptptest.c` checks that plan before OpenPole changes: a small firmware that enumerates as
a PTP camera and sends frame-sized data on request, with no sensor involved. macOS uses the
same ImageCaptureCore as iOS, so it can be tried from a Mac first, loaded the usual way
(0xA0 to the bare loader, RAM only, nothing written to the EEPROM).

## What it does

- USB 1209:0001 (pid.codes test ID), high speed only. One interface: class 6 (still
  image), subclass 1, protocol 1. EP2 OUT bulk 512 (commands, host data), EP6 IN bulk 512
  (data, responses), EP1 IN interrupt (events, never sent).
- Operations: GetDeviceInfo, OpenSession, CloseSession, GetStorageIDs and GetObjectHandles
  (both empty), GetStorageInfo (InvalidStorageID), and two vendor operations:
  - `0x9001 TestFrame(bytes)`: a data phase of that many bytes (0 means 1280 x 960) as fast
    as EP6 takes it. Every 512-byte USB packet k carries k as a 4-byte little-endian
    number at its start (packet 0 right after the 12-byte container header), so the host
    can check that nothing was lost. The response's parameter is the packet count.
  - `0x9002 GetLog`: the last 60 requests the firmware saw (commands, class requests,
    dropped data, SET_CONFIGURATION), to show what the host sent on its own.
- Anything else gets OperationNotSupported; a data phase the host sends after such a
  command is read and dropped. Class requests: Get Device Status (OK), Device Reset
  (closes the session), Cancel (stops a TestFrame).

## On the bench

`make ptptest` builds `build/ptptest.hex`; `tests/test_ptptest.py` (part of `make test`)
runs it on the emulator. For that the bench gained an EP6 IN model: each packet the CPU
commits is copied to `Bench.ep6_in`, and the host takes it at once. On the bench a full
frame takes about 52 ms of emulated time (CPU side only; the bench does not model bus time).

## On a Mac

```
make ptptest
python hw/ptp_try.py all -n 10
```

`load` checks for a stock camera, loads the firmware and waits for 1209:0001 with a
still-image interface. `time` builds `hw/ptp_try.swift` with `swiftc` and runs it: it finds
the camera through ImageCaptureCore, opens a session, sends GetDeviceInfo, a 4 KB
TestFrame, then the full frames one by one, timing each and checking length and counters,
and finally GetLog. Unplug the camera for 30 s afterwards to get it back to stock.

What it should answer: whether ImageCaptureCore accepts this camera (session, vendor
operations), whether frames arrive intact, how long one takes, and what macOS sends a
camera with no storage on its own.

## On the camera

- 2026-12-10, first version: macOS took it as a camera at once (ptpcamerad claimed the
  interface; the Claude app had to be allowed to access removable volumes first), but EP2
  OUT NAKed every packet, so the first command (OpenSession) timed out after 60 s and the
  camera never reached ImageCaptureCore's clients. It had armed EP2 only before
  re-enumerating, with EP2BCL SKIP writes, under REVCTL ENH_PKT|DYN_OUT. It now resets the
  bulk FIFOs and arms EP2 with OUTPKTEND SKIP at start-up and at every SET_CONFIGURATION.
- 2026-12-10, fixed version (3d3e6d7): ImageCaptureCore found the camera and opened a
  session in under 0.1 s. 10 full frames (1280 x 960) through `requestSendPTPCommand`,
  all complete with every packet counter right, 54 to 56 ms each (median 54.9 ms, about
  22 MB/s). The sensor makes a frame every 129 ms. Unasked, macOS sent only
  GetDeviceInfo, OpenSession and GetStorageIDs, and nothing after that.
  Notes: hw/INCIDENT-2026-12-10.md.

## Known limits

- High speed only (512-byte bulk endpoints).
- On iOS (not macOS) an app needs the user's control authorization
  (`ICDeviceBrowser.requestControlAuthorization`) before it can send PTP commands. That
  belongs to the iOS test app, later.
