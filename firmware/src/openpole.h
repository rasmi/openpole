#ifndef OPENPOLE_H
#define OPENPOLE_H

#include <stdint.h>
#include <stdbool.h>
#include <fx2regs.h>

/* USB ID, set at build time (Makefile: USB_VID, USB_PID). */
#ifndef USB_VID
#define USB_VID 0x1209
#endif
#ifndef USB_PID
#define USB_PID 0x0001
#endif

/* Sensor setup tables (init_seq.c). */
#define INIT_SETUP_LEN 305
#define INIT_WINDOW_LEN 9
extern __code const uint16_t init_setup[INIT_SETUP_LEN][2];
extern __code const uint16_t init_window[INIT_WINDOW_LEN][2];

/* USB speed at the last SET_CONFIGURATION: 1 = full, 2 = high (descriptors.c). */
extern volatile uint8_t usb_speed_latched;

/* Vendor request waiting for the main loop (set from the SETUP interrupt). */
extern volatile bool setup_pending;

#endif
