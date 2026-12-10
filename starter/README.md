# MIDI starter (experimental)

**Status: it does not work on a camera yet. From RAM on a Mac it enumerates as a MIDI
device, but it restarts itself and OpenPole never starts (see "On the camera" below). Do
not write it to a camera's EEPROM.**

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
   below 0x3E00 (OpenPole is linked with `--code-size 0x3e00`).
4. The app then sends any other message, a Note On for instance. The starter jumps to
   0x0000 and OpenPole starts, disconnects and comes back as itself.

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
| 0x08-0x0B | record 1 header: 232 bytes at RAM 0x3E00 |
| 0x0C-0x0F | the starter's STALL path (4 bytes) |
| 0x10-0x27 | the camera's own bytes, unchanged |
| 0x28-0xF3 | the rest of the starter: code, then the USB descriptors |
| 0xF4-0xFA | record 2: `ljmp start` at RAM 0x0000 |
| 0xFB-0xFF | end record `80 01 E6 00 00` |

The image is exactly 256 bytes, so the EEPROM must be a 256-byte part.

## What the emulator checks

`tests/test_starter.py` (part of `make test`) boots the bench from the image mkc2.py
builds for a stock camera and checks that:

- the image fits 256 bytes and leaves EEPROM 0x10-0x27 as they were;
- it enumerates as USB MIDI 1.0 (Audio Control interface plus MIDI Streaming interface,
  one embedded IN jack fed by EP2 OUT, bulk, 512 bytes) with QHY's ID, answers
  GET_STATUS, SET_INTERFACE and CLEAR_FEATURE, and stalls string, qualifier and BOS
  requests;
- what the EP2 buffers hold at power-on (random bytes and byte counts on the bench) is
  discarded, not taken for firmware, and nothing is written below the starter;
- OpenPole sent as MIDI, in full 512-byte packets and in mixed sizes, lands byte for
  byte in RAM, starts on the go message, re-enumerates with its own ID, and reads the
  kept model and GUID from the EEPROM (D2);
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
- GET_CONFIGURATION and GET_INTERFACE get two zero bytes where one was asked for. There
  was no room to do better. Hosts are not known to send them in normal use.
- High speed only: a 512-byte bulk endpoint is not allowed at full speed.
- No string descriptors, so the device has no name of its own.
- Any message other than a channel-1 pitch bend starts whatever is in RAM. An app that
  sends MIDI to every destination (MIDI clock, for instance) could start it early. The
  app should check that the camera came back as OpenPole and otherwise ask for a replug.
- If the go message comes before any firmware, the starter restarts and hands the EP2
  buffers back again, which the TRM does not describe. Replugging recovers.
- Every power-up starts the starter. A host that does nothing leaves the camera as a
  MIDI device.
- Short unplugs. hw/INCIDENT-2026-12-09.md shows a ~3 s unplug can leave the FX2 without a
  clean power-on reset and with its RAM scrambled. With stock, the CPU is held in reset
  and the chip's built-in USB device still answers. With the starter the CPU always runs,
  so after such an unplug the camera might answer nothing, not even 0xA0, until a long
  unplug. That would hit QHY's software too. This has to be tested on the camera.
- The starter does not bound the load address: an image of 0x3E00 bytes or more would
  overwrite it while it runs. The app must check the size.
- After the second SKIP write, USBIRQ is read 2 CPU cycles later where the TRM's sync
  delay asks for 3. USBIRQ does not depend on EP2, so this is harmless; there is no spare
  byte for a `nop`.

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
- Likely causes, none confirmed: something on the Mac sends MIDI to every new destination
  (clock, active sensing), or CoreMIDI repackages messages (it can wrap channel messages
  in SysEx code-index packets), and the starter starts on any event that is not a
  channel-1 pitch bend. Or the EP2 buffers are not in the state the TRM describes when it
  looks at them. The diagnostic below tells these apart.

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
2. Done, failed: the starter from RAM on a Mac (above).
3. Run the diagnostic: `python hw/starter_try.py diag` on a camera unplugged for 30 s or
   more. Then change the starter's protocol to what it shows: take only exact channel-1
   pitch bends, start only on a specific message, check the data before starting, and
   retest from RAM.
4. The same from an iPhone or iPad test app.
5. Test short unplugs (about 3 s) with the starter running from RAM: the camera must still
   come back.
6. Only after those, and with the owner's go-ahead: write the image to the EEPROM. Write
   and read back everything else first, and change byte 0 from C0 to C2 last, so a failed
   write leaves a camera that still boots as stock.
