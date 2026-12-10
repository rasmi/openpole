/* The EEPROM helper for hw/eeprom_write.py and hw/recover.py: libfx2's boot-cypress
 * firmware (0BSD, whitequark), unchanged except that it re-enumerates when it starts.
 *
 * It goes into RAM with 0xA0 and answers Cypress's standard requests: 0xA2 reads and
 * writes the boot EEPROM at I2C address 0x50 with 1-byte addresses (0xA9: 0x51, 2-byte
 * addresses), one byte per EEPROM write cycle unless the libfx2 request 0xB0 sets a page
 * size, which these tools never send.
 *
 * Upstream it does not re-enumerate, so the host keeps whatever it was talking to. Loaded
 * into the MIDI starter, that would leave macOS's MIDI driver on a device that no longer
 * is one. Here it disconnects and comes back as the helper: 04B4:8613, bcdDevice 0000,
 * product "FX2 series Cypress-class bootloader", one vendor-class interface. The bare chip
 * (booted with no usable EEPROM header) is also 04B4:8613, with a nonzero bcdDevice and no
 * strings, which is how the tools tell the two apart.
 */
#include <fx2usb.h>

#define usb_init(disconnect) usb_init(true)
#include "main.c"   /* $(LIBFX2)/../boot-cypress/main.c */
