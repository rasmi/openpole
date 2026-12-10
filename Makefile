# OpenPole firmware: `make` builds build/openpole.hex.
#
#   make USB_VID=0x1209 USB_PID=0x0001   # the USB ID the firmware reports

SDCC_VERSION := 4.2.0
USB_VID ?= 0x1209
USB_PID ?= 0x0001

BUILD  := build

# libfx2 is fetched at this commit. LIBFX2=path/to/libfx2/firmware/library
# builds from a local copy instead (for offline builds).
LIBFX2_URL    := https://codeberg.org/GlasgowEmbedded/libfx2.git
LIBFX2_COMMIT := e631761a9a8ff90467f8bc9474040c21260c5330
ifeq ($(LIBFX2),)
LIBFX2       := $(BUILD)/libfx2-src/firmware/library
LIBFX2_FETCH := $(BUILD)/libfx2-src/.fetched
endif
SRC    := firmware/src
SOURCES := openpole descriptors init_seq
LIBS    := fx2usb fx2isrs fx2

CFLAGS := -mmcs51 --model-small --std-sdcc99 --opt-code-size \
	--iram-size 0x100 --code-size 0x3e00 --xram-loc 0x3e00 --xram-size 0x200 \
	-DSYNCDELAYLEN=4 -I$(LIBFX2)/include

FOUND_VERSION := $(shell sdcc --version 2>/dev/null | grep -o '[0-9]*\.[0-9]*\.[0-9]*' | head -1)
ifneq ($(FOUND_VERSION),$(SDCC_VERSION))
ifneq ($(ANY_SDCC),1)
$(error SDCC $(SDCC_VERSION) is required (found '$(FOUND_VERSION)'); set ANY_SDCC=1 to build anyway)
endif
endif

OBJECTS  := $(SOURCES:%=$(BUILD)/%.rel)
LIBFILES := $(LIBS:%=$(BUILD)/libfx2/lib/small/%.lib)

all: $(BUILD)/openpole.hex

$(BUILD)/openpole.hex: $(OBJECTS) $(LIBFILES)
	sdcc $(CFLAGS) -o $(BUILD)/openpole.ihx $(OBJECTS) $(LIBFILES)
	cp $(BUILD)/openpole.ihx $@

$(BUILD)/%.rel: $(SRC)/%.c $(SRC)/openpole.h $(BUILD)/usbid $(LIBFX2_FETCH)
	@mkdir -p $(BUILD)
	sdcc $(CFLAGS) -DUSB_VID=$(USB_VID) -DUSB_PID=$(USB_PID) -c -o $@ $<

# Rebuild when the USB ID changes.
$(BUILD)/usbid: FORCE
	@mkdir -p $(BUILD)
	@echo '$(USB_VID):$(USB_PID)' | cmp -s - $@ || echo '$(USB_VID):$(USB_PID)' > $@

$(BUILD)/libfx2-src/.fetched:
	rm -rf $(BUILD)/libfx2-src
	git clone --quiet $(LIBFX2_URL) $(BUILD)/libfx2-src
	git -C $(BUILD)/libfx2-src -c advice.detachedHead=false checkout --quiet $(LIBFX2_COMMIT)
	touch $@

# libfx2 is built out of tree, from a copy of its sources.
$(LIBFILES) &: $(LIBFX2_FETCH) $(wildcard $(LIBFX2)/*.c $(LIBFX2)/*.asm $(LIBFX2)/include/*.h $(LIBFX2)/include/*/*.h)
	rm -rf $(BUILD)/libfx2
	mkdir -p $(BUILD)/libfx2
	cp -r $(LIBFX2)/. $(BUILD)/libfx2/
	$(MAKE) -C $(BUILD)/libfx2 CFLAGS=-DSYNCDELAYLEN=4 $(LIBS:%=lib/small/%.lib)

# A debug build adds read-only vendor request 0xE0 (frame-path counters and registers).
# Not for release: QHY's firmware stalls 0xE0.
DEBUG_OBJECTS := $(SOURCES:%=$(BUILD)/debug/%.rel)

debug: $(BUILD)/openpole-debug.hex

$(BUILD)/openpole-debug.hex: $(DEBUG_OBJECTS) $(LIBFILES)
	sdcc $(CFLAGS) -o $(BUILD)/debug/openpole.ihx $(DEBUG_OBJECTS) $(LIBFILES)
	cp $(BUILD)/debug/openpole.ihx $@

$(BUILD)/debug/%.rel: $(SRC)/%.c $(SRC)/openpole.h $(BUILD)/usbid $(LIBFX2_FETCH)
	@mkdir -p $(BUILD)/debug
	sdcc $(CFLAGS) -DOPENPOLE_DEBUG -DUSB_VID=$(USB_VID) -DUSB_PID=$(USB_PID) -c -o $@ $<

# The MIDI starter (starter/README.md), a C2-boot program for the camera's boot EEPROM.
# This builds only the program; starter/mkc2.py makes a camera's EEPROM image from it.
starter: $(BUILD)/starter.ihx

$(BUILD)/starter.ihx: starter/starter.asm
	@mkdir -p $(BUILD)
	sdas8051 -plosgff $(BUILD)/starter.rel $<
	sdld -i $@ $(BUILD)/starter.rel

# A RAM-only test firmware that shows up as a PTP still-image camera (ptp/README.md):
# hw/ptp_try.py loads it.
ptptest: $(BUILD)/ptptest.hex

PTP_CFLAGS := $(subst --code-size 0x3e00 --xram-loc 0x3e00 --xram-size 0x200,--code-size 0x3000 --xram-loc 0x3000 --xram-size 0x1000,$(CFLAGS))

$(BUILD)/ptptest.hex: ptp/ptptest.c $(LIBFILES) $(BUILD)/usbid
	@mkdir -p $(BUILD)/ptptest
	sdcc $(PTP_CFLAGS) -DUSB_VID=$(USB_VID) -DUSB_PID=$(USB_PID) -c -o $(BUILD)/ptptest/ptptest.rel $<
	sdcc $(PTP_CFLAGS) -o $(BUILD)/ptptest/ptptest.ihx $(BUILD)/ptptest/ptptest.rel $(LIBFILES)
	cp $(BUILD)/ptptest/ptptest.ihx $@

# The EEPROM helper (starter/helper.c: libfx2's boot-cypress, re-enumerating), for RAM
# only: hw/eeprom_write.py and hw/recover.py load it to read and write the boot EEPROM.
helper: $(BUILD)/eeprom-helper.hex

$(BUILD)/eeprom-helper.hex: starter/helper.c $(LIBFILES)
	@mkdir -p $(BUILD)/helper
	sdcc $(CFLAGS) -I$(LIBFX2)/../boot-cypress -c -o $(BUILD)/helper/helper.rel $<
	sdcc $(CFLAGS) -o $(BUILD)/helper/helper.ihx $(BUILD)/helper/helper.rel $(LIBFILES)
	cp $(BUILD)/helper/helper.ihx $@

# Its diagnostic version, for RAM only (starter/diag.c): hw/starter_try.py diag loads it.
starter-diag: $(BUILD)/starter-diag.ihx

$(BUILD)/starter-diag.ihx: starter/diag.c
	@mkdir -p $(BUILD)/diag
	sdcc -mmcs51 --model-small --std-sdcc99 --opt-code-size --iram-size 0x100 \
		--code-loc 0x0000 --code-size 0x1000 --xram-loc 0x13C0 --xram-size 0x40 \
		-o $(BUILD)/diag/starter-diag.ihx $<
	cp $(BUILD)/diag/starter-diag.ihx $@

test: $(BUILD)/openpole.hex $(BUILD)/starter.ihx $(BUILD)/starter-diag.ihx $(BUILD)/ptptest.hex \
		$(BUILD)/eeprom-helper.hex
	python3 -m pytest tests --firmware $(BUILD)/openpole.hex

clean:
	rm -rf $(BUILD)

.PHONY: all debug starter starter-diag ptptest helper test clean FORCE
