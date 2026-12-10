# MIDI starter (experimental)

**Status: checked on the emulator only. It has not run on a camera. Do not write it
to a camera's EEPROM.**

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

## Next steps (need the camera)

1. Read the whole EEPROM read-only and keep the copy: it is the way back to stock, and
   it shows the part's size.
2. Run the starter from RAM on a Mac, with no EEPROM write: `python hw/starter_try.py all`.
   It loads the starter with 0xA0 behind a small shim that sets RENUM and reconnects (a
   C2 boot sets RENUM itself; `mkc2.py --ram-hex`, checked on the bench too), checks
   that macOS shows a MIDI destination, sends OpenPole through CoreMIDI, checks RAM, starts
   it, and then backs up the EEPROM.
3. The same from an iPhone or iPad test app.
4. Test short unplugs (about 3 s) with the starter running from RAM: the camera must still
   come back.
5. Only after those, and with the owner's go-ahead: write the image to the EEPROM. Write
   and read back everything else first, and change byte 0 from C0 to C2 last, so a failed
   write leaves a camera that still boots as stock.
