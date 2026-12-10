/* ptptest: a RAM-only test firmware that makes the PoleMaster a USB still-image (PTP)
 * camera, the kind iPhones and iPads let apps talk to through ImageCaptureCore. It checks
 * whether Apple's framework accepts the camera and how fast it moves frame-sized data,
 * before OpenPole gets a PTP mode. It does not touch the sensor or the EEPROM.
 * See ptp/README.md.
 *
 * Endpoints (high speed only): EP2 OUT bulk 512 (commands and host data), EP6 IN bulk 512
 * (data and responses), EP1 IN interrupt (events; never sent). Operations:
 *
 *   0x1001 GetDeviceInfo, 0x1002 OpenSession, 0x1003 CloseSession, 0x1004 GetStorageIDs
 *   (none), 0x1005 GetStorageInfo (InvalidStorageID), 0x1007 GetObjectHandles (none),
 *   0x9001 TestFrame(bytes): a data phase of that many bytes (0: 1280 x 960). The first
 *          payload byte of every 512-byte USB packet k starts a 4-byte little-endian k
 *          (packet 0's after the 12-byte container header); the rest is whatever the
 *          buffer held. The response carries the packet count.
 *   0x9002 GetLog: the last 64 requests this firmware saw, 8 bytes each (see log_event).
 *
 * Anything else gets OperationNotSupported. A data container the host sends for an
 * operation it has already been answered for is read and dropped.
 */
#include <fx2lib.h>
#include <fx2delay.h>
#include <fx2usb.h>

#ifndef USB_VID
#define USB_VID 0x1209
#endif
#ifndef USB_PID
#define USB_PID 0x0001
#endif

#define FRAME_BYTES 1228800UL

/* PTP (ISO 15740) codes */
#define PTP_COMMAND 1
#define PTP_DATA 2
#define PTP_RESPONSE 3

#define OP_GET_DEVICE_INFO 0x1001
#define OP_OPEN_SESSION 0x1002
#define OP_CLOSE_SESSION 0x1003
#define OP_GET_STORAGE_IDS 0x1004
#define OP_GET_STORAGE_INFO 0x1005
#define OP_GET_OBJECT_HANDLES 0x1007
#define OP_TEST_FRAME 0x9001
#define OP_GET_LOG 0x9002

#define RC_OK 0x2001
#define RC_OPERATION_NOT_SUPPORTED 0x2005
#define RC_SESSION_NOT_OPEN 0x2003
#define RC_INVALID_STORAGE_ID 0x2008
#define RC_INVALID_PARAMETER 0x201D
#define RC_SESSION_ALREADY_OPEN 0x201E

/* Still-image class requests (USB Still Image Capture Device Definition 5.2) */
#define REQ_CANCEL 0x64
#define REQ_DEVICE_RESET 0x66
#define REQ_GET_DEVICE_STATUS 0x67

usb_desc_device_c usb_device = {
  .bLength              = sizeof(struct usb_desc_device),
  .bDescriptorType      = USB_DESC_DEVICE,
  .bcdUSB               = 0x0200,
  .bDeviceClass         = 0,
  .bDeviceSubClass      = 0,
  .bDeviceProtocol      = 0,
  .bMaxPacketSize0      = 64,
  .idVendor             = USB_VID,
  .idProduct            = USB_PID,
  .bcdDevice            = 0x0E01,
  .iManufacturer        = 1,
  .iProduct             = 2,
  .iSerialNumber        = 3,
  .bNumConfigurations   = 1,
};

usb_desc_device_qualifier_c usb_qualifier = {
  .bLength              = sizeof(struct usb_desc_device_qualifier),
  .bDescriptorType      = USB_DESC_DEVICE_QUALIFIER,
  .bcdUSB               = 0x0200,
  .bDeviceClass         = 0,
  .bDeviceSubClass      = 0,
  .bDeviceProtocol      = 0,
  .bMaxPacketSize0      = 64,
  .bNumConfigurations   = 1,
};

usb_desc_interface_c usb_iface = {
  .bLength              = sizeof(struct usb_desc_interface),
  .bDescriptorType      = USB_DESC_INTERFACE,
  .bInterfaceNumber     = 0,
  .bAlternateSetting    = 0,
  .bNumEndpoints        = 3,
  .bInterfaceClass      = 6,      /* still image */
  .bInterfaceSubClass   = 1,      /* still image capture */
  .bInterfaceProtocol   = 1,      /* PIMA 15740 (PTP) */
  .iInterface           = 0,
};

usb_desc_endpoint_c usb_ep2_out = {
  .bLength              = sizeof(struct usb_desc_endpoint),
  .bDescriptorType      = USB_DESC_ENDPOINT,
  .bEndpointAddress     = 2,
  .bmAttributes         = USB_XFER_BULK,
  .wMaxPacketSize       = 512,
  .bInterval            = 0,
};

usb_desc_endpoint_c usb_ep6_in = {
  .bLength              = sizeof(struct usb_desc_endpoint),
  .bDescriptorType      = USB_DESC_ENDPOINT,
  .bEndpointAddress     = 6|USB_DIR_IN,
  .bmAttributes         = USB_XFER_BULK,
  .wMaxPacketSize       = 512,
  .bInterval            = 0,
};

usb_desc_endpoint_c usb_ep1_in = {
  .bLength              = sizeof(struct usb_desc_endpoint),
  .bDescriptorType      = USB_DESC_ENDPOINT,
  .bEndpointAddress     = 1|USB_DIR_IN,
  .bmAttributes         = USB_XFER_INTERRUPT,
  .wMaxPacketSize       = 64,
  .bInterval            = 4,      /* 2^(4-1) microframes: 1 ms */
};

usb_configuration_c usb_config = {
  {
    .bLength              = sizeof(struct usb_desc_configuration),
    .bDescriptorType      = USB_DESC_CONFIGURATION,
    .bNumInterfaces       = 1,
    .bConfigurationValue  = 1,
    .iConfiguration       = 0,
    .bmAttributes         = USB_ATTR_RESERVED_1,
    .bMaxPower            = 250,  /* 500 mA, as OpenPole */
  },
  {
    { .interface = &usb_iface },
    { .endpoint  = &usb_ep2_out },
    { .endpoint  = &usb_ep6_in },
    { .endpoint  = &usb_ep1_in },
    { 0 }
  }
};

usb_configuration_set_c usb_configs[] = {
  &usb_config,
};

usb_ascii_string_c usb_strings[] = {
  [0] = "OpenPole",
  [1] = "PoleMaster PTP test",
  [2] = "PTPTEST1",
};

usb_descriptor_set_c usb_descriptor_set = {
  .device           = &usb_device,
  .device_qualifier = &usb_qualifier,
  .config_count     = ARRAYSIZE(usb_configs),
  .configs          = usb_configs,
  .string_count     = ARRAYSIZE(usb_strings),
  .strings          = usb_strings,
};

/* --- state ------------------------------------------------------------------------- */

static __xdata uint8_t cmd[32];            /* the command container being answered */
static __xdata uint32_t session;           /* 0: no session open */
static __xdata uint32_t discard;           /* host bytes still to drop */
static volatile bool cancel;               /* Cancel request seen */

/* Log: 64 entries of 8 bytes. kind (1 command, 2 class request, 3 data dropped,
 * 4 SET_CONFIGURATION), code (2, LE), then 4 bytes (LE): the transaction ID, the class
 * request's wValue and wLength, or the byte count dropped; then the USB frame number's low
 * byte. */
#define LOG_ENTRIES 64
static __xdata uint8_t log_buf[LOG_ENTRIES * 8];
static __xdata uint8_t log_next;           /* next entry */
static __xdata uint8_t log_count;          /* entries written, up to 64 */

/* Called from the SETUP interrupt too: reentrant, so its arguments live on the stack. */
static void log_event(uint8_t kind, uint16_t code, uint32_t arg) __reentrant __critical {
  __xdata uint8_t *e = &log_buf[(uint16_t)log_next * 8];
  e[0] = kind;
  e[1] = code & 0xFF;
  e[2] = code >> 8;
  e[3] = arg & 0xFF;
  e[4] = (arg >> 8) & 0xFF;
  e[5] = (arg >> 16) & 0xFF;
  e[6] = arg >> 24;
  e[7] = USBFRAMEL;
  log_next = (log_next + 1) & (LOG_ENTRIES - 1);
  if(log_count < LOG_ENTRIES)
    log_count++;
}

/* --- USB callbacks (SETUP interrupt) ------------------------------------------------ */

static void reset_endpoints(void);

#pragma nooverlay
bool handle_usb_set_configuration(uint8_t config_value) {
  if(config_value > 1)
    return false;
  usb_config_value = config_value;
  usb_reset_data_toggles(&usb_descriptor_set, 0xff, 0xff);
  session = 0;
  discard = 0;
  reset_endpoints();
  log_event(4, config_value, 0);
  return true;
}

#pragma nooverlay
void handle_usb_setup(__xdata struct usb_req_setup *req) {
  uint8_t type = req->bmRequestType;
  log_event(2, req->bRequest, ((uint32_t)req->wLength << 16) | req->wValue);
  if(type == (USB_RECIP_IFACE|USB_TYPE_CLASS|USB_DIR_IN) &&
     req->bRequest == REQ_GET_DEVICE_STATUS && req->wLength >= 4) {
    EP0BUF[0] = 4; EP0BUF[1] = 0;
    EP0BUF[2] = RC_OK & 0xFF; EP0BUF[3] = RC_OK >> 8;
    SETUP_EP0_IN_BUF(4);
    return;
  }
  if(type == (USB_RECIP_IFACE|USB_TYPE_CLASS|USB_DIR_OUT) && req->bRequest == REQ_CANCEL) {
    cancel = true;
    if(req->wLength)
      SETUP_EP0_OUT_BUF();            /* the cancel code and transaction ID: not needed */
    ACK_EP0();
    return;
  }
  if(type == (USB_RECIP_IFACE|USB_TYPE_CLASS|USB_DIR_OUT) && req->bRequest == REQ_DEVICE_RESET) {
    session = 0;
    ACK_EP0();
    return;
  }
  STALL_EP0();
}

/* --- EP6 IN ------------------------------------------------------------------------- */

static __xdata uint8_t *out;               /* write pointer into EP6FIFOBUF */

static void wait_ep6(void) {
  while(EP2468STAT & _EP6F);
  out = EP6FIFOBUF;
}

static void commit_ep6(uint16_t n) {
  EP6BCH = n >> 8;
  SYNCDELAY;
  EP6BCL = n & 0xFF;
  SYNCDELAY;
}

static void put8(uint8_t v) { *out++ = v; }
static void put16(uint16_t v) { *out++ = v & 0xFF; *out++ = v >> 8; }
static void put32(uint32_t v) {
  *out++ = v & 0xFF; *out++ = (v >> 8) & 0xFF; *out++ = (v >> 16) & 0xFF; *out++ = v >> 24;
}

/* A PTP string: character count with the terminating zero, then UCS-2. "" is one 0. */
static void put_str(__code const char *s) {
  uint8_t n = 0;
  while(s[n])
    n++;
  if(!n) {
    put8(0);
    return;
  }
  put8(n + 1);
  while(*s)
    put16((uint8_t)*s++);
  put16(0);
}

static uint16_t op_code(void) { return cmd[6] | ((uint16_t)cmd[7] << 8); }

static uint32_t cmd32(uint8_t at) {
  return cmd[at] | ((uint32_t)cmd[at + 1] << 8) | ((uint32_t)cmd[at + 2] << 16) |
         ((uint32_t)cmd[at + 3] << 24);
}

/* Container header for this transaction. */
static void put_header(uint32_t length, uint16_t type, uint16_t code) {
  put32(length);
  put16(type);
  put16(code);
  put8(cmd[8]); put8(cmd[9]); put8(cmd[10]); put8(cmd[11]);
}

static void respond(uint16_t code, uint8_t nparams, uint32_t p1) {
  wait_ep6();
  put_header(12 + 4 * nparams, PTP_RESPONSE, code);
  if(nparams)
    put32(p1);
  commit_ep6(12 + 4 * nparams);
}

/* Data phases that fit one packet: the dataset is written after the header by `fill`,
 * which leaves `out` at its end. */
static void send_small(void (*fill)(void)) __reentrant {
  uint16_t n;
  wait_ep6();
  out += 12;
  fill();
  n = (uint16_t)(out - EP6FIFOBUF);
  out = EP6FIFOBUF;
  put_header(n, PTP_DATA, op_code());
  commit_ep6(n);
  if(n == 512) {                      /* a full last packet ends with a zero-length one */
    wait_ep6();
    commit_ep6(0);
  }
}

static void fill_device_info(void) {
  put16(100);                         /* StandardVersion 1.00 */
  put32(0);                           /* VendorExtensionID */
  put16(0);                           /* VendorExtensionVersion */
  put_str("");                        /* VendorExtensionDesc */
  put16(0);                           /* FunctionalMode */
  put32(8);                           /* OperationsSupported */
  put16(OP_GET_DEVICE_INFO); put16(OP_OPEN_SESSION); put16(OP_CLOSE_SESSION);
  put16(OP_GET_STORAGE_IDS); put16(OP_GET_STORAGE_INFO); put16(OP_GET_OBJECT_HANDLES);
  put16(OP_TEST_FRAME); put16(OP_GET_LOG);
  put32(0);                           /* EventsSupported */
  put32(0);                           /* DevicePropertiesSupported */
  put32(0);                           /* CaptureFormats */
  put32(0);                           /* ImageFormats */
  put_str("OpenPole");                /* Manufacturer */
  put_str("PoleMaster PTP test");     /* Model */
  put_str("1");                       /* DeviceVersion */
  put_str("PTPTEST1");                /* SerialNumber */
}

static void fill_empty_array(void) {
  put32(0);
}

static void fill_log(void) {
  uint8_t i, k = (log_next - log_count) & (LOG_ENTRIES - 1);
  uint8_t j;
  put32(log_count);
  for(i = 0; i < log_count && i < 60; i++) {   /* 60 entries fit one packet */
    for(j = 0; j < 8; j++)
      put8(log_buf[(uint16_t)k * 8 + j]);
    k = (k + 1) & (LOG_ENTRIES - 1);
  }
}

/* 0x9001: a data phase of `bytes` payload bytes, as fast as EP6 takes them. */
static void send_test_frame(uint32_t bytes) {
  uint32_t total = 12 + bytes, left = total;
  uint32_t k = 0;
  uint16_t n;

  cancel = false;
  while(left) {
    wait_ep6();
    if(k == 0) {
      put_header(total, PTP_DATA, OP_TEST_FRAME);
    }
    put32(k);
    n = left > 512 ? 512 : (uint16_t)left;
    commit_ep6(n);
    left -= n;
    k++;
    if(cancel)
      return;                         /* the host gave up on this transaction */
  }
  if((total & 511) == 0) {
    wait_ep6();
    commit_ep6(0);
  }
  respond(RC_OK, 1, k);
}

static bool need_session(void) {
  if(session)
    return true;
  respond(RC_SESSION_NOT_OPEN, 0, 0);
  return false;
}

static void handle_command(void) {
  uint16_t code = op_code();
  uint32_t p1 = cmd32(12);
  uint32_t length = cmd32(0);
  if(length < 16)
    p1 = 0;                           /* no first parameter */
  log_event(1, code, cmd32(8));

  switch(code) {
  case OP_GET_DEVICE_INFO:
    send_small(fill_device_info);
    respond(RC_OK, 0, 0);
    break;
  case OP_OPEN_SESSION:
    if(p1 == 0)
      respond(RC_INVALID_PARAMETER, 0, 0);
    else if(session)
      respond(RC_SESSION_ALREADY_OPEN, 1, session);
    else {
      session = p1;
      respond(RC_OK, 0, 0);
    }
    break;
  case OP_CLOSE_SESSION:
    if(need_session()) {
      session = 0;
      respond(RC_OK, 0, 0);
    }
    break;
  case OP_GET_STORAGE_IDS:
  case OP_GET_OBJECT_HANDLES:
    if(need_session()) {
      send_small(fill_empty_array);
      respond(RC_OK, 0, 0);
    }
    break;
  case OP_GET_STORAGE_INFO:
    if(need_session())
      respond(RC_INVALID_STORAGE_ID, 0, 0);
    break;
  case OP_TEST_FRAME:
    if(need_session())
      send_test_frame(p1 ? p1 : FRAME_BYTES);
    break;
  case OP_GET_LOG:
    if(need_session()) {
      send_small(fill_log);
      respond(RC_OK, 0, 0);
    }
    break;
  default:
    respond(RC_OPERATION_NOT_SUPPORTED, 0, 0);
  }
}

/* Reset both bulk endpoints and arm EP2 OUT's two buffers for the host. With
 * REVCTL.DYN_OUT=1 nothing arms them on its own: OUTPKTEND with SKIP does.
 * Run at start-up and again at every SET_CONFIGURATION, which follows every bus reset.
 * The first version armed them only before re-enumerating, with EP2BCL writes; on the
 * camera (2026-12-10) EP2 then NAKed every packet from the Mac. */
static void reset_endpoints(void) {
  FIFORESET = _NAKALL;
  SYNCDELAY;
  FIFORESET = _NAKALL|2;
  SYNCDELAY;
  OUTPKTEND = _SKIP|2;
  SYNCDELAY;
  OUTPKTEND = _SKIP|2;
  SYNCDELAY;
  FIFORESET = _NAKALL|6;
  SYNCDELAY;
  FIFORESET = 0;
  SYNCDELAY;
}

/* One packet from EP2 OUT. */
static void take_packet(void) {
  uint16_t n = ((uint16_t)EP2BCH << 8) | EP2BCL;
  uint8_t i, m = n > sizeof(cmd) ? sizeof(cmd) : (uint8_t)n;
  uint32_t length;

  if(discard) {
    discard = discard > n ? discard - n : 0;
    SYNCDELAY;
    OUTPKTEND = _SKIP|2;
    SYNCDELAY;
    return;
  } else {
    for(i = 0; i < m; i++)
      cmd[i] = EP2FIFOBUF[i];
    for(; i < sizeof(cmd); i++)
      cmd[i] = 0;
  }
  SYNCDELAY;
  OUTPKTEND = _SKIP|2;                /* give the buffer back to the host */
  SYNCDELAY;
  if(n < 12)
    return;                           /* a runt */
  length = cmd32(0);
  if(length > n)
    discard = length - n;             /* the rest of this container follows */
  if(cmd[4] != PTP_COMMAND || cmd[5] != 0) {
    log_event(3, cmd[4] | ((uint16_t)cmd[5] << 8), length);
    return;
  }
  handle_command();
}

int main(void) {
  CPUCS = _CLKSPD1;                   /* 48 MHz */
  REVCTL = _ENH_PKT|_DYN_OUT;
  SYNCDELAY;
  FIFORESET = _NAKALL;
  SYNCDELAY;
  EP1INCFG = _VALID|_TYPE1|_TYPE0;    /* interrupt IN, never armed */
  SYNCDELAY;
  EP1OUTCFG &= ~_VALID;
  SYNCDELAY;
  EP2CFG = _VALID|_TYPE1|_BUF1;       /* bulk OUT, 512 x 2 */
  SYNCDELAY;
  EP4CFG &= ~_VALID;
  SYNCDELAY;
  EP6CFG = _VALID|_DIR|_TYPE1|_BUF1;  /* bulk IN, 512 x 2 */
  SYNCDELAY;
  EP8CFG &= ~_VALID;
  SYNCDELAY;
  EP2FIFOCFG = 0;                     /* CPU access, no AUTOOUT */
  SYNCDELAY;
  EP6FIFOCFG = 0;                     /* CPU access, no AUTOIN */
  SYNCDELAY;
  reset_endpoints();

  session = 0;
  discard = 0;
  log_next = 0;
  log_count = 0;

  usb_init(/*disconnect=*/true);

  for(;;) {
    if(!(EP2CS & _EMPTY))
      take_packet();
  }
}
