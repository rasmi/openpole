# MIDI starter (experimental)

**Status: works from RAM on a camera with a Mac (2026-12-10): it enumerated as a MIDI
device, stayed put, took OpenPole over CoreMIDI and started it. Not yet tried: an iPhone
or iPad, short unplugs, and the EEPROM itself. Do not write it to a camera's EEPROM
yet.** (The first version failed: macOS sends every new MIDI device an empty SysEx,
which it took for its go message. See "On the camera".)

Apps on iPhone and iPad cannot send USB control requests to an arbitrary device, so
they cannot load firmware into the PoleMaster the way the Android app and QHY's
software do (the FX2's 0xA0 request). They can send MIDI to any class-compliant USB
MIDI device through CoreMIDI. The starter is a small program for the camera's boot
EEPROM that makes the camera such a device at power-on, just long enough to receive
OpenPole.

## How it works

1. At power-on the FX2 finds `C2` in its boot EEPROM, copies the starter into RAM and
   runs it (FX2LP TRM 3.4.3).
2. The starter enumerates as a USB MIDI device with one MIDI destination. It keeps
   QHY's USB ID, 1618:0940.
3. The app sends the firmware image as MIDI pitch-bend messages on channel 1, one byte
   per message, from address 0x0000 up: data 1 is bits 0-6 of the byte, data 2 is bit
   7 (0 or 1). On the wire each is the USB-MIDI event `0E E0 lo hi`. The image must end
   below 0x3E00 (OpenPole is linked with `--code-size 0x3e00`). The starter keeps two
   running sums of the bytes, s1 += byte and s2 += s1, both mod 256.
4. The app then sends the go message: a pitch bend on channel 16 (`0E EF lo hi`) that
   carries the s2 of what it sent, the same way. If it matches the starter's s2, the
   starter jumps to 0x0000 and OpenPole starts, disconnects and comes back as itself.
   If not, the go message is ignored and the camera has to be unplugged (30 s or more)
   before another try: the starter does not go back to 0x0000 for a second load.
5. Every other MIDI event is ignored, whatever it is. macOS sends an empty SysEx
   (`06 F0 F7 00`) to every new MIDI device as soon as it is configured, and other apps
   may send clock or anything else to every destination.

`mkc2.midi_messages(firmware)` gives the whole sequence. s2 catches a lost, repeated or
reordered byte (a lost zero byte too, which a plain sum would miss) except about 1 time
in 256.

The FX2's own firmware-load request (0xA0) is handled by the chip's USB core whatever
the firmware is doing, so the Android app and QHY's software, which look for
1618:0940 and load their firmware with 0xA0, work as before.

## Building an image

```
make starter                                    # build/starter.ihx
python3 starter/mkc2.py build/starter.ihx --eeprom camera-eeprom.bin -o starter-eeprom.bin
```

`camera-eeprom.bin` is a read of that camera's EEPROM. The image takes the camera's
USB ID from it and keeps its bytes 0x10-0x27 (model, sub-model, GUID) at the same
offsets, where QHY's firmware and OpenPole read them. Nothing here writes to a camera.

| EEPROM | Contents |
|--------|----------|
| 0x00-0x07 | `C2`, the camera's VID, PID and DID, configuration byte (I2C speed kept, never DISCON) |
| 0x08-0x0B | record 1 header: 231 bytes at RAM 0x3E00 |
| 0x0C-0x0F | the starter's STALL path (4 bytes) |
| 0x10-0x27 | the camera's own bytes, unchanged |
| 0x28-0xF2 | the rest of the starter: code, then the USB descriptors |
| 0xF3-0xF9 | record 2: `ljmp start` at RAM 0x0000 |
| 0xFA-0xFE | end record `80 01 E6 00 00` |
| 0xFF | not part of the image |

The image is 255 bytes, so the EEPROM must be a 256-byte part (the camera's is).

## What the emulator checks

`tests/test_starter.py` (part of `make test`) boots the bench from the image mkc2.py
builds for a stock camera and checks that:

- the image fits 256 bytes and leaves EEPROM 0x10-0x27 as they were;
- it enumerates as USB MIDI 1.0 (Audio Control interface plus MIDI Streaming interface,
  one embedded IN jack fed by EP2 OUT, bulk, 512 bytes) with QHY's ID, acknowledges
  SET_INTERFACE and CLEAR_FEATURE, and stalls GET_STATUS, GET_CONFIGURATION, string,
  qualifier and BOS requests;
- what the EP2 buffers hold at power-on (random bytes and byte counts on the bench) is
  discarded, not taken for firmware, and nothing is written below the starter;
- OpenPole sent as MIDI, in full 512-byte packets and in mixed sizes, lands byte for
  byte in RAM, starts on the go message, re-enumerates with its own ID, and reads the
  kept model and GUID from the EEPROM (D2);
- macOS's empty SysEx, clock, active sensing, notes, controllers, pitch bends on other
  channels and SysEx, before and in the middle of the load, change nothing and start
  nothing;
- a go message with the wrong check is ignored (and the right one still works after
  it), and a lost zero byte, a repeated byte or two swapped bytes keep the firmware from
  starting;
- the Android app's sequence (0xA0 CPUCS=1, the firmware in 1 KB blocks, CPUCS=0) sent
  to the running starter brings OpenPole up the same way.

On the bench, OpenPole (about 15 KB, 60 KB of MIDI) loads in about 140 ms of emulated
time. On a phone the time depends on how fast CoreMIDI's USB driver sends.

For this the bench gained: `Bench.c2_boot()` (power-on from a C2 EEPROM, with RAM, the
EP2 buffers and internal RAM left random), a model of EP2 as an OUT endpoint with its
power-on buffer state (TRM: both buffers belong to the CPU, EP2CS 0x28), and
`Bench.ep2_out()` for host packets. It also had AUTOPTRSETUP resetting to 0x00; the TRM
gives 0x06, and the starter relies on that.

## Known limits

- The emulator is written from the TRM. On the chip these are still unchecked: the
  EEPROM's size (a 128-byte part cannot hold the image), the EEPROM contents above
  0x3F (never read; the image overwrites everything from 0x28), whether macOS and iOS
  accept this MIDI device, and the power-on values the starter relies on
  (AUTOPTRSETUP 0x06, EP2 buffers owned by the CPU).
- GET_STATUS, GET_CONFIGURATION and GET_INTERFACE are stalled: there is no room to answer
  them. macOS sent none of them in the diagnostic's record. Other hosts may log an error.
- High speed only: a 512-byte bulk endpoint is not allowed at full speed.
- No string descriptors, so the device has no name of its own.
- Another app that sends channel-1 pitch bends to every destination during a load would
  add bytes to it. The check then fails and the app has to ask for a replug.
- After a failed check the camera needs a replug: the next load would continue where
  the last one stopped. An app must not send a second load without one.
- Every power-up starts the starter. A host that does nothing leaves the camera as a
  MIDI device.
- Short unplugs. hw/INCIDENT-2026-12-09.md shows a ~3 s unplug can leave the FX2 without a
  clean power-on reset and with its RAM scrambled. With stock, the CPU is held in reset
  and the chip's built-in USB device still answers. With the starter the CPU always runs,
  so after such an unplug the camera might answer nothing, not even 0xA0, until a long
  unplug. That would hit QHY's software too. On the camera it does (below). PARK = 1
  (`make starter-park`, RAM only for now) is the fix being tried: on a USB suspend after
  high-speed enumeration, which is what a pulled cable looks like 3 ms later, the starter
  clears RENUM so that the chip's own USB device answers the next enumeration, as on a
  stock camera. It does not fit the 256-byte image yet (it adds 19 bytes), and a
  genuine host suspend would also end the MIDI device.
- The starter does not bound the load address: an image of 0x3E00 bytes or more would
  overwrite it while it runs. The app must check the size.
- After the second SKIP write, USBIRQ is read 2 CPU cycles later where the TRM's sync
  delay asks for 3. USBIRQ does not depend on EP2, so this is harmless.

## On the camera (2026-12-10, from RAM, nothing written)

- The EEPROM is a 256-byte part (a read from 0xF0 wraps to 0x00 after 0xFF; the upper
  half does not repeat the lower). It holds QHY's C0 header, the model bytes and GUID at
  0x10-0x27, zeros to 0x3F and 0xFF after. Two full read-only reads agreed; the copy is
  `hw/recordings/eeprom_full_20261210-115820.bin` on the Mac that read it.
- `starter_try.py load` (the starter behind the shim): macOS took it as a class-compliant
  USB MIDI device at high speed (AC and MS interfaces bound, a CoreMIDI destination
  appeared). But it disconnected and reconnected about every 316 ms from the start, with
  no MIDI sent, 28 times, then stayed. In RAM that means the starter took something on
  EP2 for its go message and jumped to 0x0000 (the shim). Sending OpenPole over CoreMIDI
  then failed the same way: it dropped off near the end of the data and kept restarting,
  and OpenPole never came up.
- The diagnostic (below) found the cause the same day. Right after SET_CONFIGURATION
  macOS sends the device one USB-MIDI event, `06 F0 F7 00` (an empty SysEx), and again
  after every reconnect. The starter took it for its go message and jumped to 0x0000,
  which in RAM is the shim: it reconnected, macOS sent the SysEx again, and so on.
- Everything else checked out. 20 s idle: nothing arrived. 16,384 counting pitch bends:
  all arrived, in order, none lost or repeated, in packets of 8 to 512 bytes. OpenPole as
  MIDI (14,903 bytes), at the diagnostic's speed and at the starter's: every byte
  arrived, sums and the last 8 KB matched. EP2 at start was as the TRM says (EP2CS 0x28,
  EP2468STAT 0x5A, AUTOPTRSETUP 0x06), and the two SKIP writes left it empty (0x04,
  0x59); repeating them with both buffers already armed changed nothing.
- So this version ignores every event but its own and checks the data before it starts.
  It also sets AUTOPTRSETUP to 0x07 instead of incrementing it, so that running `start`
  a second time (which the old RAM loop did) cannot turn the autopointers off.
- This version (fc09b72), from RAM after a 41 s unplug: `load` put it in RAM with 0xA0
  to the bare loader; it reconnected once (the shim) and macOS showed one new MIDI
  port. No reconnect in the 50 s before the send. `send`: 14,903 bytes as 14,904 MIDI
  messages in 0.37 s from the Mac, go `EF 0E 01`; OpenPole came up as 1209:0001 0.34 s
  later at high speed, and its D2 read the EEPROM's model bytes and GUID as in the
  backup.
- The same version from RAM, then a short unplug (about 3 s): the camera did not come
  back until a long unplug, the same as OpenPole and QHY's firmware after short unplugs
  (hw/INCIDENT-2026-12-09.md). A stock camera, with nothing loaded, survives them.

## The diagnostic (diag.c, RAM only)

`make starter-diag` builds `build/starter-diag.ihx`, and `python hw/starter_try.py diag`
loads it into a stock camera with 0xA0 and runs it. It enumerates exactly as the starter
does (same descriptors and answers; a bench test checks they match) but never starts
anything. It records the EP2 state at power-on and around the two SKIP writes, every
SETUP, bus reset and suspend, and every USB-MIDI event, keeps the decoded bytes, and
answers vendor request 0xDA (read RAM, 64 bytes at a time) and 0xDB (mark a phase: clear
the record, choose byte or counter mode, re-arm EP2 or reconnect as the starter does).
The script never sends 0xA0 to it. Its phases are listed in `hw/starter_try.py`; the
full record goes to `hw/recordings/diag_<time>.json`. Its fast path is assembly: at 48
MHz it takes a 512-byte packet in about 7 us an event (the starter about 9.5 at 12 MHz),
and paced mode matches the starter. Small packets cost it about twice the starter's time.
`tests/test_starter_diag.py` runs all of it, including the host's phases, on the bench.

## Next steps (need the camera)

1. Done: the full EEPROM backup (above).
2. Done, failed: the first version from RAM on a Mac (above).
3. Done: the diagnostic, and this version's protocol to match.
4. Done: this version from RAM on a Mac (above).
5. The same from an iPhone or iPad test app.
6. Done, failed: a short unplug (about 3 s) with the starter running from RAM (above).
   PARK = 1 (park on SUSP) failed the same way after 5.3 s out. Controls with USB left
   to the chip (RENUM = 0) and the CPU running came back as stock 3 times out of 3
   (3.7, 4.4 and 1.8 s out), though RAM was scrambled and the CPU ran garbage (`spin`,
   `probe`). So RENUM must be 0 when the power comes back. PARKSOF = 1, which parks
   about 0.4 ms after the SOFs stop, failed 2 of 2 (2.57 s: no attach at all; 3.01 s:
   the usual descriptor timeouts). But in these RAM tests 0x0000 jumps to the shim, which
   sets RENUM and reconnects: if the CPU restarts at 0x0000 after a short unplug, it undoes
   any park. Next: PARKVEC = 1, which points 0x0000 at a park once the starter runs
   (`starter_try.py load --parkvec`). Notes: hw/INCIDENT-2026-12-10.md on main.
7. Only after those, and with the owner's go-ahead: write the image to the EEPROM. Write
   and read back everything else first, and change byte 0 from C0 to C2 last, so a failed
   write leaves a camera that still boots as stock.
