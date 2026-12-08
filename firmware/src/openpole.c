/* OpenPole: firmware for the QHY PoleMaster (FX2LP + AR0130-family sensor).
 *
 * Structure: vendor requests and EP1 commands run in the main loop. Two
 * high-priority interrupts do the time-critical work: INT0 (PA0 falling edge,
 * the frame boundary) sends the frame marker, and timer 2 gives an exact 1 ms
 * tick at every CPU clock that times the clock freezes and single-shot holds.
 */
#include <fx2lib.h>
#include <fx2regs.h>
#include <fx2ints.h>
#include <fx2delay.h>
#include <fx2i2c.h>
#include <fx2usb.h>
#include "openpole.h"

#define SENSOR_I2C 0x20         /* 8-bit address forms */
#define EEPROM_I2C 0xA0

#define SPEED_MASK 0x18         /* CPUCS clock speed bits */

/* ------------------------------------------------------------------------ */
/* State                                                                    */
/* ------------------------------------------------------------------------ */

/* D1 mode set by A0 (1 = single-shot) and the D2/D3 fields. */
static __xdata uint8_t mode;
static __xdata uint8_t clock_mhz;      /* sensor (= CPU) clock */
static __xdata uint16_t line_len;      /* line_length_pck used by the exposure math */
static __xdata uint8_t a5_n;
static __xdata uint32_t exposure_us;   /* stored by A3 */
static __xdata uint16_t cit;           /* last 0x3012 value written by D1 */
static __xdata uint32_t effective_us;
static __xdata uint16_t width, height;
static __xdata uint8_t eeprom[24];     /* EEPROM 0x10-0x27, read at boot */
/* D2 byte 34: 1 once a D1 A0 has set the sensor up, 0 from boot and after any sensor hard
 * reset without a set-up. A host that reconnects can skip A0 when it reads 1 (our
 * addition: QHY's D2 has 0 here). */
static __xdata uint8_t sensor_ready;

/* Long mode (clock freeze at every marked frame): shared with the interrupts. */
static volatile __bit long_mode;
static volatile __bit skip_marker;
static volatile __bit frozen;
static volatile __xdata uint8_t pre_wait;       /* ticks until the freeze starts */
static volatile __xdata uint32_t freeze_n;      /* freeze length, ticks */
static volatile __xdata uint32_t freeze_left;   /* ticks left in the current freeze */

/* D1 single-shot (mode 1). */
enum { SS_IDLE, SS_WAIT1, SS_WAIT2, SS_HOLD, SS_WAIT_CLOSE, SS_WAIT_RISE };
static volatile __data uint8_t ss_state;
static volatile __bit ss_long;
static volatile __xdata uint32_t ss_hold_ticks;  /* length of the next hold */
static volatile __xdata uint32_t ss_hold_us;
static volatile __xdata uint32_t ss_left;        /* ticks left in the hold */
static volatile __xdata uint32_t ss_left_us;
static volatile __xdata uint32_t ss_elapsed;     /* D3 progress counter */

/* EP1 single-shot (2015 behavior). */
enum { E1_IDLE, E1_WAIT_LOW, E1_DELAY, E1_HOLD };
static volatile __data uint8_t e1_state;
static volatile __bit e1_final;
static volatile __xdata uint32_t e1_exposure_ms; /* EP1 10 */
static volatile __xdata uint32_t e1_r;           /* remaining time R, ms */
static volatile __xdata uint8_t e1_step;         /* ticks left in the current step */
static volatile __xdata uint8_t e1_delay;

/* The remaining time EP1 IN reports. */
static volatile __xdata uint32_t ep1_value;

/* EP1 OUT command waiting for the main loop. */
static volatile __bit ep1_pending;
static __xdata uint8_t ep1_cmd[5];

static __xdata uint8_t i2c_buf[80];

#ifdef OPENPOLE_DEBUG
/* Debug builds only (make debug): counters read back with vendor request 0xE0. */
static volatile __xdata uint16_t dbg_int0, dbg_markers;
#define DBG_INC(x) do { (x)++; } while(0)
#else
#define DBG_INC(x) do { } while(0)
#endif

/* ------------------------------------------------------------------------ */
/* Helpers usable from interrupts (macros only)                             */
/* ------------------------------------------------------------------------ */

#define CLKOUT_ON()   do { CPUCS |= _CLKOE; } while(0)
#define CLKOUT_OFF()  do { CPUCS &= ~_CLKOE; } while(0)

/* Restart the 1 ms tick so the next one comes exactly 1 ms from now. */
#define TICK_RESTART() do { TR2 = 0; TL2 = RCAP2L; TH2 = RCAP2H; TF2 = 0; TR2 = 1; } while(0)

/* Turn the FIFO on and commit the 5-byte frame marker on EP2. */
#define SEND_MARKER() do { \
    IFCONFIG = 0x43; SYNCDELAY; \
    EP2FIFOBUF[0] = 0xAA; EP2FIFOBUF[1] = 0x11; EP2FIFOBUF[2] = 0xCC; \
    EP2FIFOBUF[3] = 0xEE; EP2FIFOBUF[4] = 0x00; \
    EP2BCH = 0; SYNCDELAY; EP2BCL = 5; SYNCDELAY; \
    DBG_INC(dbg_markers); \
  } while(0)

#define FIFO_STOP_RESET() do { \
    IFCONFIG = 0x40; SYNCDELAY; \
    FIFORESET = 0x80; SYNCDELAY; FIFORESET = 0x02; SYNCDELAY; FIFORESET = 0x00; SYNCDELAY; \
  } while(0)

/* End the D1 single-shot hold: clock back on, PA3 low, wait for the closing frame. */
#define SS_END_HOLD() do { \
    ss_left = 0; ss_left_us = 0; ep1_value = 0; \
    CLKOUT_ON(); PA3 = 0; ss_state = SS_WAIT_CLOSE; \
  } while(0)

/* Start the next step of the EP1 hold (R > 100: a 100 ms step; else the last R ms). */
#define E1_NEXT_STEP() do { \
    if(e1_r > 100) { e1_step = 100; e1_final = 0; } \
    else { e1_step = (uint8_t)e1_r; e1_final = 1; } \
  } while(0)

#define E1_RESUME() do { \
    IFCONFIG = 0x40; SYNCDELAY; CLKOUT_ON(); EX0 = 1; PA3 = 0; e1_state = E1_IDLE; \
  } while(0)

/* ------------------------------------------------------------------------ */
/* Interrupts                                                               */
/* ------------------------------------------------------------------------ */

/* PA0 falling edge: the end of a frame. */
void isr_IE0(void) __interrupt(_INT_IE0) {
  DBG_INC(dbg_int0);
  switch(ss_state) {
  case SS_IDLE:
    break;
  case SS_WAIT1:
    ss_state = SS_WAIT2;
    return;
  case SS_WAIT2:
    SEND_MARKER();
    if(ss_long) {
      TICK_RESTART();
      CLKOUT_OFF();
      PA3 = 1;
      ss_left = ss_hold_ticks;
      ss_left_us = ss_hold_us;
      ep1_value = ss_hold_us;
      ss_elapsed = 0;
      ss_state = SS_HOLD;
    } else {
      ss_state = SS_WAIT_CLOSE;
    }
    return;
  case SS_WAIT_CLOSE:
    SEND_MARKER();
    ss_state = SS_WAIT_RISE;
    return;
  default:
    return;
  }

  /* video */
  IFCONFIG = 0x43; SYNCDELAY;
  if(skip_marker) {
    skip_marker = 0;
    PA3 = !PA3;
    return;
  }
  SEND_MARKER();
  if(long_mode) {
    TICK_RESTART();
    PA3 = 1;
    pre_wait = 15;
  } else {
    PA3 = !PA3;
  }
}

/* The 1 ms tick. */
void isr_TF2(void) __interrupt(_INT_TF2) {
  TF2 = 0;

  /* long mode: 15 ticks after the marker, freeze the sensor clock for N ticks */
  if(pre_wait) {
    if(--pre_wait == 0) {
      CLKOUT_OFF();
      PA3 = 0;
      freeze_left = freeze_n;
      if(freeze_left)
        frozen = 1;
      else
        CLKOUT_ON();
    }
  } else if(frozen) {
    if(--freeze_left == 0) {
      CLKOUT_ON();
      frozen = 0;
    }
  }

  /* D1 single-shot hold */
  if(ss_state == SS_HOLD) {
    ss_elapsed++;
    if(ss_left) {
      ss_left--;
      ss_left_us -= 1000;
      ep1_value = ss_left_us;
    }
    if(ss_left == 0)
      SS_END_HOLD();
  }

  /* EP1 single-shot: 5 ms after the frame start, freeze and hold */
  if(e1_state == E1_DELAY) {
    if(--e1_delay == 0) {
      CLKOUT_OFF();
      e1_state = E1_HOLD;
      E1_NEXT_STEP();
      if(e1_step == 0)
        E1_RESUME();
    }
  } else if(e1_state == E1_HOLD) {
    if(e1_step)
      e1_step--;
    if(e1_step == 0) {
      if(!e1_final) {
        e1_r -= 100;
        ep1_value = e1_r;
        E1_NEXT_STEP();
      }
      if(e1_step == 0)
        E1_RESUME();
    }
  }
}

void isr_EP1OUT(void) __interrupt {
  uint8_t n = EP1OUTBC, i;
  if(n > sizeof(ep1_cmd))
    n = sizeof(ep1_cmd);
  for(i = 0; i < sizeof(ep1_cmd); i++)
    ep1_cmd[i] = i < n ? EP1OUTBUF[i] : 0;
  if(n)
    ep1_pending = 1;
  else
    EP1OUTBC = 0;        /* empty packet: re-arm */
  CLEAR_USB_IRQ();
  EPIRQ = _EPI_EP1OUT;
}

/* Each read of EP1 IN re-arms it with the current remaining time. */
void isr_EP1IN(void) __interrupt {
  __xdata uint8_t *v = (__xdata uint8_t *)&ep1_value;
  EP1INBUF[0] = 0; EP1INBUF[1] = 0; EP1INBUF[2] = 0; EP1INBUF[3] = 0;
  EA = 0;
  EP1INBUF[4] = v[3]; EP1INBUF[5] = v[2]; EP1INBUF[6] = v[1]; EP1INBUF[7] = v[0];
  EA = 1;
  EP1INBC = 8;
  CLEAR_USB_IRQ();
  EPIRQ = _EPI_EP1IN;
}

/* USB suspend (TRM 6.2): 3 ms without bus activity, which is also what the FX2 sees within
 * milliseconds of the cable being pulled, while its supply is still decaying. QHY's firmware
 * (the Cypress framework's EZUSB_Susp) answers it by stopping the oscillator, which stops
 * the CPU, CLKOUT and so the sensor; the stock loader does the same by itself (TRM 6.2,
 * CPU in reset). Ours did not suspend at all. A bus-powered device must be down to suspend
 * current within 10 ms of the bus going idle (USB 2.0, 7.2.3). Suspending alone did not stop
 * short unplugs failing on the real camera (hw/INCIDENT-2026-12-08.md); see sensor_standby. */
static volatile __bit suspend_pending;

void isr_SUSPEND(void) __interrupt {
  suspend_pending = 1;
  CLEAR_USB_IRQ();
  USBIRQ = _SUSP;
}

/* EICON bits, TRM Table 4-5. (libfx2's fx2regs.h puts _ERESI and _RESI one bit too high.) */
#define EICON_ERESI 0x20
#define EICON_RESI  0x10

/* The wakeup interrupt ends the idle state that PCON.0 started (TRM 6.3.1). */
void isr_RESUME(void) __interrupt(_INT_RESUME) {
  EICON &= ~EICON_RESI;
}

/* Clear the wakeup flags, then stop the oscillator until the bus resumes. As in the Cypress
 * framework, a wakeup from an enabled WAKEUP or WU2 pin goes back to sleep unless the host
 * has enabled remote wakeup (ours does not offer it). */
static void usb_suspend(void) __reentrant {
  do {
    WAKEUPCS |= _WU | _WU2;
    SUSPEND = 0;
    PCON |= _IDLE;
    __asm
      nop
      nop
      nop
      nop
      nop
    __endasm;
  } while(!usb_remote_wakeup &&
          ((WAKEUPCS & (_WU | _WUEN)) == (_WU | _WUEN) ||
           (WAKEUPCS & (_WU2 | _WU2EN)) == (_WU2 | _WU2EN)));
}

/* ------------------------------------------------------------------------ */
/* Clock, I2C and sensor                                                    */
/* ------------------------------------------------------------------------ */

/* Set the CPU and sensor clock and the matching tick reload (CLKOUT/4 counts
 * per ms: 3,000 at 12 MHz, 6,000 at 24, 12,000 at 48). */
static void set_clock(uint8_t mhz, bool keep_clkoe) __reentrant {
  uint8_t spd = mhz == 48 ? 0x10 : mhz == 24 ? 0x08 : 0x00;
  uint16_t reload = (uint16_t)(65536UL - 250UL * mhz);
  __critical {
    if(keep_clkoe)
      CPUCS = (CPUCS & ~SPEED_MASK) | spd;
    else
      CPUCS = spd | _CLKOE;
    RCAP2L = reload & 0xFF;
    RCAP2H = reload >> 8;
  }
  clock_mhz = mhz;
}

static bool i2c_tx(uint8_t addr, uint8_t len) __reentrant {
  bool ok = i2c_start(addr & 0xFE) && i2c_write(i2c_buf, len);
  i2c_stop();
  return ok;
}

static bool i2c_rx(uint8_t addr, __xdata uint8_t *buf, uint8_t len) __reentrant {
  if(!len)
    return true;
  if(!i2c_start(addr | 1)) {
    i2c_stop();
    return false;
  }
  return i2c_read(buf, len);
}

static void sensor_write(uint16_t reg, uint16_t val) __reentrant {
  i2c_buf[0] = reg >> 8; i2c_buf[1] = reg & 0xFF;
  i2c_buf[2] = val >> 8; i2c_buf[3] = val & 0xFF;
  i2c_tx(SENSOR_I2C, 4);
}

static uint16_t sensor_read(uint16_t reg) __reentrant {
  i2c_buf[0] = reg >> 8; i2c_buf[1] = reg & 0xFF;
  i2c_tx(SENSOR_I2C, 2);
  i2c_buf[0] = i2c_buf[1] = 0;
  i2c_rx(SENSOR_I2C, i2c_buf, 2);
  return ((uint16_t)i2c_buf[0] << 8) | i2c_buf[1];
}

static void sensor_modify(uint16_t reg, uint16_t mask, uint16_t bits) __reentrant {
  uint16_t v = sensor_read(reg);
  sensor_write(reg, (v & ~mask) | bits);
}

/* Short PA1 low pulse: sensor hard reset without re-init. */
static void reset_pulse(void) __reentrant {
  sensor_ready = 0;
  PA1 = 0;
  delay_us(5);
  PA1 = 1;
}

/* PD4-PD7 from a mask and a value (D1 AB, C0, BF). */
static void port_d(uint8_t mask, uint8_t value) __reentrant {
  uint8_t m = 0;
  if(mask & 1) m |= 0x90;
  if(mask & 2) m |= 0x60;
  __critical { IOD = (IOD & ~m) | (value & m); }
}

static void fifo_width(uint8_t wide) __reentrant {
  uint8_t v = wide ? 0x09 : 0x08;
  EP2FIFOCFG = v; SYNCDELAY;
  EP4FIFOCFG = v; SYNCDELAY;
  EP6FIFOCFG = v; SYNCDELAY;
  EP8FIFOCFG = v; SYNCDELAY;
}

/* ------------------------------------------------------------------------ */
/* Clock freeze and exposure                                                */
/* ------------------------------------------------------------------------ */

/* End the current freeze (or the wait before it) and turn CLKOUT back on. */
static void end_freeze(void) __reentrant {
  __critical {
    pre_wait = 0;
    freeze_left = 0;
    frozen = 0;
    CLKOUT_ON();
  }
}

/* BD, C1: freeze length N ticks; N = 0 turns long mode off. */
static void set_freeze(uint32_t n) __reentrant {
  end_freeze();
  __critical {
    freeze_n = n;
    long_mode = n != 0;
    skip_marker = 1;
  }
}

static uint16_t line_time_us(void) __reentrant {
  return line_len / clock_mhz;
}

/* D1 A3 in mode 0 (also re-applied by A1 and A5). */
static void apply_exposure(void) __reentrant {
  uint32_t e = exposure_us;
  uint32_t big = 65000UL * line_len;
  uint32_t t_floor = big / clock_mhz;          /* threshold T = 65,000 x L / f */
  uint8_t t_rem = big % clock_mhz;
  uint32_t lines, d, n;

  if(mode == 1)
    return;

  if(e <= t_floor) {
    lines = (e / line_len) * clock_mhz;
    if(lines < 1) lines = 1;
    if(lines > 65000) lines = 65000;
    if(long_mode) {
      end_freeze();
      long_mode = 0;
      sensor_write(0x3012, 0);
      cit = (uint16_t)lines;
      sensor_write(0x3012, cit);
      skip_marker = 1;
    } else {
      cit = (uint16_t)lines;
      sensor_write(0x3012, cit);
    }
    effective_us = lines * line_time_us();
  } else {
    /* N = (E - T) / 1,000 rounded to the nearest tick */
    d = e - t_floor;
    n = d / 1000 + ((d % 1000) * clock_mhz + 500UL * clock_mhz - t_rem) / (1000UL * clock_mhz);
    cit = 65000;
    sensor_write(0x3012, cit);
    effective_us = t_floor + n * 1000;
    set_freeze(n);
  }
}

/* ------------------------------------------------------------------------ */
/* Single shot                                                              */
/* ------------------------------------------------------------------------ */

static bool exposure_in_progress(void) __reentrant {
  return ss_state != SS_IDLE || e1_state != E1_IDLE;
}

/* D1 A6 00 in mode 1. */
static void ss_trigger(void) __reentrant {
  uint32_t e = exposure_us, lines, hold = 0;
  bool lng = false;

  if(exposure_in_progress())
    return;
  /* Count frame edges from now on: one that comes during the sensor write
   * stays latched in IE0 until the frame interrupt is back on. */
  EX0 = 0;
  IE0 = 0;

  lines = (e / line_len) * clock_mhz + ((e % line_len) * clock_mhz) / line_len;
  if(lines < 1) lines = 1;
  if(lines < 2000) {
    cit = (uint16_t)lines;
  } else {
    cit = 2000;
    hold = (e - 2000UL * line_time_us()) / 1000;
    lng = hold != 0;
  }
  sensor_write(0x3012, cit);
  effective_us = (uint32_t)cit * line_time_us() + hold * 1000;

  PA3 = 0;
  FIFO_STOP_RESET();
  __critical {
    ss_hold_ticks = hold;
    ss_hold_us = hold * 1000;
    ss_long = lng;
    ss_state = SS_WAIT1;
  }
  EX0 = 1;
}

/* A6 11, 66, FF and EP1 FF during a D1 hold. */
static void ss_end_early(void) __reentrant {
  __critical {
    if(ss_state == SS_HOLD)
      SS_END_HOLD();
  }
}

static void ep1_command(void) __reentrant {
  uint8_t cmd = ep1_cmd[0];
  switch(cmd) {
  case 0x10:
    __critical {
      e1_exposure_ms = ((uint32_t)ep1_cmd[1] << 24) | ((uint32_t)ep1_cmd[2] << 16) |
                       ((uint16_t)ep1_cmd[3] << 8) | ep1_cmd[4];
    }
    break;
  case 0x11:
    EX0 = 0;
    PA3 = 1;
    __critical { CLKOUT_ON(); }
    FIFO_STOP_RESET();
    break;
  case 0x12:
    if(exposure_in_progress())
      break;
    PA3 = 0;
    __critical {
      e1_r = e1_exposure_ms;
      ep1_value = e1_r;
      e1_state = E1_WAIT_LOW;
    }
    break;
  case 0xFF:
    __critical {
      if(e1_state != E1_IDLE) {
        e1_r = 100;
        ep1_value = 100;
      } else if(ss_state == SS_HOLD) {
        SS_END_HOLD();
      } else {
        ep1_value = 100;
      }
    }
    break;
  }
}

/* ------------------------------------------------------------------------ */
/* D1 commands                                                              */
/* ------------------------------------------------------------------------ */

/* Stop the frame interrupt, every exposure state machine and any clock freeze (CLKOUT on). */
static void stop_all(void) __reentrant {
  EX0 = 0;
  __critical {
    ss_state = SS_IDLE;
    e1_state = E1_IDLE;
    long_mode = 0;
    skip_marker = 0;
  }
  end_freeze();
}

/* Put the sensor in soft standby, its state at power-on, before USB suspend stops the clock.
 *
 * TRM 6.2: firmware answers the suspend interrupt by first shutting off external
 * power-consuming devices, then setting PCON.0. The MT9M034 must leave streaming before its
 * supplies go (datasheet Rev B, p.55, power-down sequence), and its clock may be stopped only
 * in standby (p.27). A pulled cable reaches the FX2 as a suspend, so this is also the last
 * thing that runs before the camera loses power. Neither QHY's firmware nor ours did it: both
 * stopped the clock with the sensor streaming, or with it frozen mid-exposure, and both failed
 * short unplugs on the real camera, which the stock camera, whose sensor is never started,
 * came back from (hw/INCIDENT-2026-12-08.md).
 *
 * A hard reset returns every register to its default, and 150,000 EXTCLKs after RESET_BAR
 * rises the sensor is in soft standby (p.54, steps 5 and 6). At 48 MHz that is 1 ms plus
 * 3.1 ms, inside the 7 ms that USB 2.0 7.2.3 leaves after the suspend interrupt (10 ms from
 * the bus going idle; the interrupt comes after 3). The settings are gone, so after a resume
 * D2 byte 34 reads 0 and the app runs A0 again. */
static void sensor_standby(void) __reentrant {
  stop_all();
  FIFO_STOP_RESET();
  PA3 = 0;                        /* where each of our stop paths leaves it */
  sensor_ready = 0;
  set_clock(48, true);
  PA1 = 0;                        /* RESET_BAR: at least 1 ms (p.54, step 5) */
  delay_ms(1);
  PA1 = 1;
  delay_us(150000U / 48);         /* t5: 150,000 EXTCLKs at 48 MHz */
}

static void cmd_a0(uint8_t new_mode) __reentrant {
  uint16_t i;

  stop_all();
  mode = new_mode;
  sensor_ready = 0;

  IOA = 0x08;                 /* PA1 low: sensor reset */
  delay_ms(5);
  IOA = 0x0A;
  /* After RESET_BAR rises the sensor initialises for 150,000 EXTCLK cycles before it may be
   * configured (MT9M034 datasheet Rev B, p.54, Table 24 t5). EXTCLK is CLKOUT, so that is
   * 3.1 ms at 48 MHz, 6.25 at 24 and 12.5 at 12: wait for the slowest. Without this wait the
   * first sequencer writes landed inside that time. (It is not what breaks a second A0 on
   * the real camera: see hw/INCIDENT-2026-12-08.md.) */
  delay_ms(13);

  /* QHY's firmware waits 10 ms at three points of this table (EZUSB_Delay(10)): after the
   * soft reset, before 0x30BA and before 0x30B0 (data/init_sequence.csv, steps 8, 306, 308).
   * Ours had none of them. On the real camera, a second A0 while streaming then left the
   * sensor without a frame signal, while QHY's firmware streamed on through the same
   * reconnect (hw/INCIDENT-2026-12-08.md). */
  for(i = 0; i < INIT_SETUP_LEN; i++) {
    sensor_write(init_setup[i][0], init_setup[i][1]);
    if(i == INIT_WAIT_SOFT_RESET || i == INIT_WAIT_ANALOG || i == INIT_WAIT_30BA)
      delay_ms(10);
  }
  set_clock(12, false);
  for(i = 0; i < INIT_WINDOW_LEN; i++)
    sensor_write(init_window[i][0], init_window[i][1]);
  sensor_modify(0x30B0, 0x0030, 0x0030);     /* maximum analog gain */
  sensor_modify(0x3EE4, 0x0300, 0x0300);
  sensor_write(0x3056, 0x00FF);
  sensor_write(0x3058, 0x00FF);
  sensor_write(0x305A, 0x00FF);
  sensor_write(0x305C, 0x00FF);

  line_len = 3150;
  a5_n = 30;
  width = 1280;
  height = 960;
  cit = 0x02F4;
  effective_us = (uint32_t)cit * line_time_us();

  if(mode == 0) {
    IE0 = 0;
    IFCONFIG = 0x43; SYNCDELAY;
    FIFORESET = 0x80; SYNCDELAY; FIFORESET = 0x02; SYNCDELAY; FIFORESET = 0x00; SYNCDELAY;
    set_clock(24, false);
    exposure_us = 20000;
    apply_exposure();
    fifo_width(0);
    EX0 = 1;
  } else if(mode == 1) {
    exposure_us = 200000;
    FIFO_STOP_RESET();
    PA3 = 0;
  }
  sensor_ready = 1;
}

static void cmd_a6(uint8_t sub) __reentrant {
  if(mode == 1) {
    switch(sub) {
    case 0x00: ss_trigger(); break;
    case 0x66: reset_pulse(); ss_end_early(); break;
    case 0x11:
    case 0xFF: ss_end_early(); break;
    }
    return;
  }
  switch(sub) {
  case 0x00:
    FIFO_STOP_RESET();
    EX0 = 1;
    break;
  case 0x11:
  case 0xFF:
    end_freeze();
    break;
  case 0x22:
    end_freeze();
    sensor_modify(0x301A, 0x0004, 0);
    break;
  case 0x44:
    sensor_modify(0x301A, 0x0004, 0x0004);
    break;
  case 0x66:
    reset_pulse();
    end_freeze();
    break;
  }
}

#define BE16(p) (((uint16_t)(p)[0] << 8) | (p)[1])

static void cmd_d1(__xdata uint8_t *d) __reentrant {
  uint16_t a;
  switch(d[0]) {
  case 0xA0:
    cmd_a0(d[1]);
    break;
  case 0xA1:
    set_clock(d[1] == 1 ? 24 : d[1] == 2 ? 48 : 12, true);
    apply_exposure();
    break;
  case 0xA2: {
    uint16_t w = BE16(d + 2), x = BE16(d + 4), h = BE16(d + 6), y = BE16(d + 8);
    sensor_write(0x3002, 4 + y);
    sensor_write(0x3004, 4 + x);
    sensor_write(0x3006, 4 + y + h - 1);
    sensor_write(0x3008, 4 + x + w - 1);
    sensor_write(0x300A, h + 26);
    sensor_write(0x300C, 0x0672);
    sensor_write(0x301A, 0x10DC);
    width = w;
    height = h;
    break;
  }
  case 0xA3:
    exposure_us = ((uint32_t)BE16(d + 1) << 16) | BE16(d + 3);
    apply_exposure();
    break;
  case 0xA4:
    sensor_write(0x305A, BE16(d + 3));
    sensor_write(0x3056, BE16(d + 7));
    sensor_write(0x305C, BE16(d + 7));
    sensor_write(0x3058, BE16(d + 11));
    a = BE16(d + 1);
    sensor_modify(0x30B0, 0x0030, ((a >> 2) & 3) << 4);
    sensor_modify(0x3EE4, 0x0300, (a & 3) << 8);
    break;
  case 0xA5:
    a5_n = d[1];
    line_len = 1650 + 50 * (uint16_t)d[1];
    sensor_write(0x300C, line_len);
    apply_exposure();
    break;
  case 0xA6:
    cmd_a6(d[1]);
    break;
  case 0xA7:
    fifo_width(d[1]);
    break;
  case 0xA8:
    sensor_write(0x301E, BE16(d + 1));
    break;
  case 0xAB:
    port_d(d[1], d[2]);
    break;
  }
}

/* ------------------------------------------------------------------------ */
/* Vendor requests                                                          */
/* ------------------------------------------------------------------------ */

static void put32(__xdata uint8_t *p, uint32_t v) __reentrant {
  p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v;
}

static void status_block(void) __reentrant {
  uint32_t remaining;
  uint8_t i;
  for(i = 0; i < 64; i++)
    EP0BUF[i] = 0;
  __critical {
    if(mode == 1)
      remaining = ss_state == SS_HOLD ? ss_left_us : 0;
    else
      remaining = frozen ? freeze_left : 0;
  }
  if(mode != 1)
    remaining *= 1000;
  EP0BUF[0] = clock_mhz;
  put32(EP0BUF + 1, remaining);
  put32(EP0BUF + 5, exposure_us);
  EP0BUF[9] = 17; EP0BUF[10] = 10; EP0BUF[11] = 13;
  EP0BUF[16] = a5_n;
  EP0BUF[28] = width >> 8; EP0BUF[29] = width & 0xFF;
  EP0BUF[30] = height >> 8; EP0BUF[31] = height & 0xFF;
  EP0BUF[32] = 8;
  EP0BUF[33] = usb_speed_latched;
  EP0BUF[34] = sensor_ready;
  EP0BUF[46] = eeprom[0];
  EP0BUF[47] = eeprom[1];
  for(i = 0; i < 16; i++)
    EP0BUF[48 + i] = eeprom[8 + i];
}

static void timing_block(void) __reentrant {
  uint32_t progress;
  uint16_t t = line_time_us();
  uint8_t i;
  for(i = 0; i < 64; i++)
    EP0BUF[i] = 0;
  __critical { progress = ss_elapsed; }
  EP0BUF[2] = cit >> 8; EP0BUF[3] = cit & 0xFF;
  EP0BUF[10] = t >> 8; EP0BUF[11] = t & 0xFF;
  EP0BUF[12] = clock_mhz;
  EP0BUF[13] = long_mode;
  put32(EP0BUF + 14, progress);
  put32(EP0BUF + 18, effective_us);
}

/* Receive the data stage of an OUT request into EP0BUF; returns its length. */
static uint8_t recv(uint16_t wLength) __reentrant {
  if(!wLength)
    return 0;
  SETUP_EP0_OUT_BUF();
  while(EP0CS & _BUSY);
  return EP0BCL;
}

static void send(uint8_t n, uint16_t wLength) __reentrant {
  if(n > wLength)
    n = (uint8_t)wLength;
  SETUP_EP0_IN_BUF(n);
}

static void handle_vendor(void) __reentrant {
  __xdata struct usb_req_setup *req = (__xdata struct usb_req_setup *)SETUPDAT;
  uint8_t rq = req->bRequest;
  bool in = (req->bmRequestType & USB_DIR_IN) != 0;
  uint16_t wValue = req->wValue, wIndex = req->wIndex, wLength = req->wLength;
  uint8_t n, i;
  uint8_t len = wLength > 64 ? 64 : (uint8_t)wLength;

  /* requests that answer with data */
  if(in) {
    switch(rq) {
#ifdef OPENPOLE_DEBUG
    case 0xE0:
      /* Debug builds only: what the chip itself says about the frame path. Read only. */
      EP0BUF[0] = dbg_int0 >> 8;  EP0BUF[1] = dbg_int0;
      EP0BUF[2] = dbg_markers >> 8;  EP0BUF[3] = dbg_markers;
      EP0BUF[4] = EP2CS;  EP0BUF[5] = EP2FIFOFLGS;  EP0BUF[6] = EP24FIFOFLGS;  EP0BUF[7] = EP2468STAT;
      EP0BUF[8] = EP2FIFOBCH;  EP0BUF[9] = EP2FIFOBCL;  EP0BUF[10] = EP2BCH;  EP0BUF[11] = EP2BCL;
      EP0BUF[12] = IFCONFIG;  EP0BUF[13] = EP2CFG;  EP0BUF[14] = EP2FIFOCFG;  EP0BUF[15] = REVCTL;
      EP0BUF[16] = FIFOPINPOLAR;  EP0BUF[17] = PORTACFG;  EP0BUF[18] = TCON;  EP0BUF[19] = IE;
      EP0BUF[20] = IOA;  EP0BUF[21] = CPUCS;  EP0BUF[22] = USBCS;  EP0BUF[23] = INTSETUP;
      EP0BUF[24] = EP4CFG;  EP0BUF[25] = EP6CFG;  EP0BUF[26] = EP8CFG;  EP0BUF[27] = OEA;
      EP0BUF[28] = EP2AUTOINLENH;  EP0BUF[29] = EP2AUTOINLENL;  EP0BUF[30] = PINFLAGSAB;  EP0BUF[31] = PINFLAGSCD;
      send(32, wLength);
      return;
#endif
    case 0xD2:
      status_block();
      send(64, wLength);
      return;
    case 0xD3:
      timing_block();
      send(64, wLength);
      return;
    case 0xC2:
      for(i = 0; i < 10; i++)
        EP0BUF[i] = 0;
      EP0BUF[0] = 0xF9; EP0BUF[1] = 0x0F;
      EP0BUF[5] = 1;
      EP0BUF[6] = eeprom[1];
      EP0BUF[7] = SENSOR_I2C;
      EP0BUF[8] = eeprom[0];
      EP0BUF[9] = (USBCS & _HSM) ? 0x00 : 0xFF;
      send(10, wLength);
      return;
    case 0xCA:
      i2c_buf[0] = wIndex & 0xFF;
      i2c_tx(EEPROM_I2C, 1);
      i2c_rx(EEPROM_I2C, EP0BUF, len);
      send(len, wLength);
      return;
    case 0xB5:
    case 0xB6:
    case 0xB7:
      n = 0;
      if(rq == 0xB6 || rq == 0xB7)
        i2c_buf[n++] = wIndex >> 8;
      i2c_buf[n++] = wIndex & 0xFF;
      i = rq == 0xB7 ? SENSOR_I2C : (wValue & 0xFE);
      i2c_tx(i, n);
      i2c_rx(i, EP0BUF, len);
      send(len, wLength);
      return;
    }
    STALL_EP0();
    return;
  }

  switch(rq) {
  case 0xD1:
    for(i = recv(wLength); i < 16; i++)
      EP0BUF[i] = 0;
    cmd_d1(EP0BUF);
    break;
  case 0xB3:
    recv(wLength);
    FIFO_STOP_RESET();
    EX0 = 1;
    break;
  case 0xB4:
    /* writes wLength zero bytes; the data stage is never armed */
    for(i = 0; i < len; i++)
      i2c_buf[i] = 0;
    if(len)
      i2c_tx(wValue & 0xFE, len);
    break;
  case 0xB8:
    recv(wLength);
    switch(EP0BUF[0]) {
    case 0:
      for(i = 0; i < 3; i++) i2c_buf[i] = EP0BUF[1 + i];
      i2c_tx(SENSOR_I2C, 3);
      break;
    case 1:
      for(i = 0; i < 19; i++) i2c_buf[i] = EP0BUF[i];
      i2c_tx(SENSOR_I2C, 19);
      break;
    case 2:
      i2c_buf[0] = 0x2B;
      for(i = 0; i < 8; i++) i2c_buf[1 + i] = EP0BUF[1 + i];
      i2c_tx(SENSOR_I2C, 9);
      break;
    }
    break;
  case 0xB9:
    recv(wLength);
    for(i = 0; i < 3; i++) i2c_buf[i] = EP0BUF[i];
    i2c_tx(SENSOR_I2C, 3);
    break;
  case 0xBB:
    n = recv(wLength);
    i2c_buf[0] = wIndex >> 8;
    i2c_buf[1] = wIndex & 0xFF;
    for(i = 0; i < n; i++) i2c_buf[2 + i] = EP0BUF[i];
    i2c_tx(SENSOR_I2C, n + 2);
    break;
  case 0xBD:
  case 0xC1:
    recv(wLength);
    set_freeze(((uint32_t)BE16(EP0BUF) << 16) | BE16(EP0BUF + 2));
    break;
  case 0xBF:
    recv(wLength);
    end_freeze();
    port_d(wValue, wIndex);
    break;
  case 0xC0:
    recv(wLength);
    port_d(wValue, wIndex);
    break;
  case 0xC8:
  case 0xC9:
    recv(wLength);
    if(EP0BUF[0] <= 2)
      set_clock(EP0BUF[0] == 0 ? 12 : EP0BUF[0] == 1 ? 24 : 48, true);
    break;
  case 0xCB:
    n = recv(wLength);
    if(wIndex >= 8) {
      i2c_buf[0] = wIndex & 0xFF;
      for(i = 0; i < n; i++) i2c_buf[1 + i] = EP0BUF[i];
      i2c_tx(EEPROM_I2C, n + 1);
    }
    break;
  case 0xCD:
    recv(wLength);
    fifo_width(EP0BUF[0]);
    break;
  case 0xCF:
    recv(wLength);
    reset_pulse();
    break;
  default:
    STALL_EP0();
    return;
  }
  ACK_EP0();
}

/* ------------------------------------------------------------------------ */
/* Boot and main loop                                                       */
/* ------------------------------------------------------------------------ */

static void poll(void) __reentrant {
  /* D1 single shot: after the closing marker, stop the FIFO as the next frame starts */
  if(ss_state == SS_WAIT_RISE && PA0) {
    IFCONFIG = 0x40; SYNCDELAY;
    EX0 = 0;
    ss_state = SS_IDLE;
  }
  /* EP1 single shot: wait for PA0 to be low (a frame start), then 5 ms */
  if(e1_state == E1_WAIT_LOW && !PA0) {
    __critical {
      TICK_RESTART();
      e1_delay = 5;
      e1_state = E1_DELAY;
    }
  }
}

int main(void) {
  /* CPU and sensor clock 48 MHz, with the 1 ms tick on timer 2 */
  CKCON = (CKCON & ~0x20) | 0x20;
  set_clock(48, false);
  TL2 = RCAP2L; TH2 = RCAP2H;
  T2CON = _TR2;
  ET2 = 1;
  PT2 = 1;

  REVCTL = _ENH_PKT | _DYN_OUT; SYNCDELAY;

  /* FIFOs and endpoints, in exactly the order and with the values of QHY's firmware.
   * On the real camera (2026-12-08) QHY's firmware streamed and ours sent nothing, with
   * the same register values after A0 on the bench; the boot order and the unused
   * endpoints' settings were where the two still differed. */
  FIFORESET = 0x80; SYNCDELAY;
  FIFORESET = 0x02; SYNCDELAY;
  FIFORESET = 0x04; SYNCDELAY;
  FIFORESET = 0x06; SYNCDELAY;
  FIFORESET = 0x08; SYNCDELAY;
  FIFORESET = 0x00; SYNCDELAY;
  EP2CFG = 0xE8; SYNCDELAY;       /* bulk IN, 1024 x 4, fed by the slave FIFO */
  EP4CFG = 0x00; SYNCDELAY;
  EP6CFG = 0x00; SYNCDELAY;
  EP8CFG = 0x00; SYNCDELAY;
  EP2FIFOCFG = 0x08; SYNCDELAY;
  EP4FIFOCFG = 0x08; SYNCDELAY;
  EP6FIFOCFG = 0x08; SYNCDELAY;
  EP8FIFOCFG = 0x08; SYNCDELAY;
  FIFOPINPOLAR = 0x04; SYNCDELAY;
  PORTACFG = 0x01;                /* PA0 = INT0, the frame boundary */
  PORTECFG = 0x08;
  EP2AUTOINLENH = 0x02; SYNCDELAY;
  EP2AUTOINLENL = 0x00; SYNCDELAY;
  PINFLAGSAB = 0x00; SYNCDELAY;
  PINFLAGSCD = 0x00; SYNCDELAY;
  IFCONFIG = 0x43; SYNCDELAY;
  EP1OUTCFG = 0xA0; SYNCDELAY;    /* EP1 bulk OUT and IN */
  EP1INCFG = 0xA0; SYNCDELAY;

  /* ports: PA1 = sensor reset, PA3; PD4-PD7. Like QHY's, pulse the sensor reset once. */
  IOA = 0x0A;
  OEA = 0x0A;
  IOD = 0x00;
  OED = 0xF0;
  PA1 = 0;
  delay_us(90);
  PA1 = 1;
  IT0 = 1;
  EX0 = 0;
  PX0 = 1;

  /* status defaults */
  sensor_ready = 0;
  clock_mhz = 48;
  line_len = 3150;
  a5_n = 30;
  width = 1280;
  height = 960;

  /* EEPROM: model and sub-model at 0x10, GUID at 0x18 */
  i2c_buf[0] = 0x10;
  i2c_tx(EEPROM_I2C, 1);
  i2c_rx(EEPROM_I2C, eeprom, sizeof(eeprom));

  /* EP1: OUT armed, IN armed with a zero-length packet */
  EPIE = _EPI_EP1IN | _EPI_EP1OUT;
  EPIRQ = 0xFF;
  EP1OUTBC = 0;
  EP1INBC = 0;

  usb_init(/*disconnect=*/true);
  USBIRQ = _SUSP;
  USBIE |= _SUSP;
  EICON |= EICON_ERESI;

  for(;;) {
    if(suspend_pending) {
      suspend_pending = 0;
      sensor_standby();
      usb_suspend();
    }
    if(setup_pending) {
      setup_pending = false;
      handle_vendor();
    }
    if(ep1_pending) {
      ep1_command();
      ep1_pending = 0;
      EP1OUTBC = 0;
    }
    poll();
  }
}
