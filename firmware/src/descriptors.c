/* USB descriptors and the standard requests that depend on them. These
 * functions run in the SETUP interrupt (libfx2's isr_SUDAV). */
#include <fx2lib.h>
#include <fx2usb.h>
#include "openpole.h"

volatile uint8_t usb_speed_latched;
volatile bool setup_pending;

static __code const uint8_t device_desc[18] = {
    18, USB_DESC_DEVICE, 0x00, 0x02,        /* USB 2.0 */
    0x00, 0x00, 0x00, 64,                   /* class 0, EP0 64 bytes */
    USB_VID & 0xFF, USB_VID >> 8, USB_PID & 0xFF, USB_PID >> 8,
    0x00, 0x00,                             /* bcdDevice */
    1, 2, 0,                                /* manufacturer, product, no serial */
    1,                                      /* one configuration */
};

static __code const uint8_t qualifier_desc[10] = {
    10, USB_DESC_DEVICE_QUALIFIER, 0x00, 0x02, 0x00, 0x00, 0x00, 64, 1, 0,
};

/* Bus-powered, 500 mA, one vendor-class interface. */
static __code const uint8_t hs_config_desc[39] = {
    9, USB_DESC_CONFIGURATION, 39, 0, 1, 1, 0, 0x80, 0xFA,
    9, USB_DESC_INTERFACE, 0, 0, 3, 0xFF, 0x00, 0x00, 0,
    7, USB_DESC_ENDPOINT, 0x82, 0x02, 0x00, 0x02, 0,   /* pixel stream */
    7, USB_DESC_ENDPOINT, 0x81, 0x02, 0x40, 0x00, 0,
    7, USB_DESC_ENDPOINT, 0x01, 0x02, 0x40, 0x00, 0,
};

static __code const uint8_t fs_config_desc[25] = {
    9, USB_DESC_CONFIGURATION, 25, 0, 1, 1, 0, 0x80, 0xFA,
    9, USB_DESC_INTERFACE, 0, 0, 1, 0xFF, 0x00, 0x00, 0,
    7, USB_DESC_ENDPOINT, 0x82, 0x02, 0x40, 0x00, 0,
};

static __code const char manufacturer_str[] = "OpenPole";
static __code const char product_str[] = "QHY-PoleMaster";

#pragma nooverlay
void handle_usb_get_descriptor(enum usb_descriptor type, uint8_t index) {
  __code const uint8_t *src;
  __code const char *str;
  __xdata uint8_t *dst = scratch;
  uint8_t len, i;
  bool hs = (USBCS & _HSM) != 0;

  if(type == USB_DESC_STRING) {
    if(index == 0) {
      dst[0] = 4; dst[1] = USB_DESC_STRING; dst[2] = 0x09; dst[3] = 0x04;
    } else {
      if(index == 1)
        str = manufacturer_str;
      else if(index == 2)
        str = product_str;
      else {
        STALL_EP0();
        return;
      }
      len = 2;
      for(i = 0; str[i]; i++) {
        dst[len++] = str[i];
        dst[len++] = 0;
      }
      dst[0] = len;
      dst[1] = USB_DESC_STRING;
    }
    SETUP_EP0_IN_DESC(scratch);
    return;
  }

  if(index != 0) {
    STALL_EP0();
    return;
  }
  switch(type) {
  case USB_DESC_DEVICE:
    src = device_desc; len = sizeof(device_desc); break;
  case USB_DESC_DEVICE_QUALIFIER:
    src = qualifier_desc; len = sizeof(qualifier_desc); break;
  case USB_DESC_CONFIGURATION:
  case USB_DESC_OTHER_SPEED_CONFIGURATION:
    /* The other-speed configuration is the configuration for the speed the
     * device is not running at, relabelled as type 7. */
    if(hs == (type == USB_DESC_CONFIGURATION)) {
      src = hs_config_desc; len = sizeof(hs_config_desc);
    } else {
      src = fs_config_desc; len = sizeof(fs_config_desc);
    }
    break;
  default:
    STALL_EP0();
    return;
  }
  for(i = 0; i < len; i++)
    dst[i] = src[i];
  dst[1] = type;
  SETUP_EP0_IN_DESC(scratch);
}

#pragma nooverlay
bool handle_usb_set_configuration(uint8_t config_value) {
  if(config_value > 1)
    return false;
  usb_config_value = config_value;
  usb_speed_latched = (USBCS & _HSM) ? 2 : 1;
  /* reset the data toggles of 0x82, 0x81 and 0x01 */
  TOGCTL = 0x12; TOGCTL = 0x12 | _R;
  TOGCTL = 0x11; TOGCTL = 0x11 | _R;
  TOGCTL = 0x01; TOGCTL = 0x01 | _R;
  return true;
}

#pragma nooverlay
bool handle_usb_set_interface(uint8_t interface, uint8_t alt_setting) {
  return interface == 0 && alt_setting == 0;
}

/* Vendor requests are answered by the main loop; anything else stalls. */
#pragma nooverlay
void handle_usb_setup(__xdata struct usb_req_setup *req) {
  if((req->bmRequestType & USB_TYPE_MASK) == USB_TYPE_VENDOR)
    setup_pending = true;
  else
    STALL_EP0();
}
