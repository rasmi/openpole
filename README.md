# OpenPole

Open firmware for the QHY PoleMaster polar-alignment camera (Cypress FX2LP
USB controller, AR0130-family image sensor).

OpenPole was developed by describing the behavior of QHY's original firmware
in a spec, building an emulated test bench and conformance suite from that
spec, and writing new firmware against them.

## Layout

| Path | What it is |
|------|------------|
| `bench/` | An emulator of the FX2LP (8051 core, USB, slave FIFO, timers, I2C) with a timing model of the sensor and EEPROM, driven from Python. |
| `tests/` | The conformance suite: pytest tests that talk to a firmware image over the emulated USB bus and check what comes out on USB, I2C and the chip's pins. |
| `data/init_sequence.csv` | The sensor setup sequence (every step of D1 A0). |

## Running the suite

You need Python 3.10+, pytest and a C compiler (the bench builds
`bench/build/libfx2core.so` on first use; set `CC` to choose the compiler).

```
pip install pytest
pytest tests --firmware path/to/openpole.hex
```

Options:

- `--profile` picks whose behavior is expected. `openpole` (the default) is
  this firmware. `qhy-android` and `qhy-2015` describe QHY's builds and exist
  to check the suite itself: tests marked `deviates` are expected to fail on
  them, and tests for features a build lacks are skipped.
- `--usb-id VID:PID` sets the USB ID the build reports (default `1209:0001`,
  the pid.codes test ID).
- `-m "not slow"` skips the tests that emulate long exposures.

## License

MIT
