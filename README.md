# OpenPole

Open firmware for the QHY PoleMaster polar-alignment camera (Cypress FX2LP
USB controller, AR0130-family image sensor).

OpenPole was developed by describing the behavior of QHY's original firmware
in a spec, building an emulated test bench and conformance suite from that
spec, and writing new firmware against them.

## Building

You need GNU make, git and [SDCC](https://sdcc.sourceforge.net/) 4.2.0 (Debian 12:
`apt install sdcc`). Other SDCC versions are refused unless you pass
`ANY_SDCC=1`, so that a build is reproducible.

```
make                                   # builds build/openpole.hex
make USB_VID=0x1209 USB_PID=0x0001     # the USB ID to report (this is the default)
make test                              # builds, then runs the conformance suite
```

The build fetches [libfx2](https://codeberg.org/GlasgowEmbedded/libfx2) (0BSD)
at a pinned commit. To build offline, pass `LIBFX2=path/to/libfx2/firmware/library`
pointing at a checkout of that commit.

The host loads the firmware into the FX2's RAM over USB at every power-up;
it is never flashed.

## Layout

| Path | What it is |
|------|------------|
| `firmware/src/` | The firmware (C, SDCC). |
| `bench/` | An emulator of the FX2LP (8051 core, USB, slave FIFO, timers, I2C) with a timing model of the sensor and EEPROM, driven from Python. |
| `tests/` | The conformance suite: pytest tests that talk to a firmware image over the emulated USB bus and check what comes out on USB, I2C and the chip's pins. |
| `data/init_sequence.csv` | The sensor setup sequence (every step of D1 A0). |
| `starter/` | Experimental, blocked: a 256-byte boot-EEPROM program that would let a phone without raw USB access (iPhone, iPad) load the firmware as MIDI. Works from RAM on a Mac, but the one camera tried did not store it in its EEPROM (most likely write-protected on the board), so an unmodified camera cannot get it. `hw/eeprom_write.py` is the writer. See `starter/README.md`. |
| `ptp/` | Experimental, RAM only: a test firmware that shows up as a PTP still-image camera, to check that iPhone and iPad apps could read frames through Apple's ImageCaptureCore. Works on a Mac, but depends on the starter to load it on iOS. See `ptp/README.md`. |

## Running the suite

You need Python 3.10+, pytest and a C compiler (the bench builds
`bench/build/libfx2core.so` on first use; set `CC` to choose the compiler).

```
pip install pytest pytest-xdist
pytest tests -n auto --firmware build/openpole.hex
```

Options:

- `--profile` picks whose behavior is expected. `openpole` (the default) is
  this firmware. `qhy-android` and `qhy-2015` describe QHY's builds and exist
  to check the suite itself: tests marked `deviates` are expected to fail on
  them, and tests for features a build lacks are skipped.
- `--usb-id VID:PID` sets the USB ID the build reports (default `1209:0001`,
  the pid.codes test ID).
- `-m "not slow"` skips the tests that emulate long exposures.
- `-n auto` (from pytest-xdist) runs the tests in parallel, one worker per CPU.
  Leave it out to run them one at a time.

## License

MIT
