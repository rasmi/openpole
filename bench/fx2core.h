/* fx2core: a small cycle-counting emulator of the Cypress FX2LP (CY7C68013A)
 * CPU and the on-chip peripherals the PoleMaster firmware touches, plus a
 * timing model of an AR0130-style rolling-shutter sensor wired to the FX2's
 * slave FIFO.
 *
 * Written from the EZ-USB FX2LP Technical Reference Manual, the 8051
 * instruction set and the onsemi AR0130 data sheet.
 *
 * Python drives it through ctypes (see fx2bench.py). Time is counted in
 * "wall ticks" of 1/48 MHz (about 20.8 ns).
 */
#ifndef FX2CORE_H
#define FX2CORE_H
#include <stdint.h>

#define WALL_HZ 48000000ULL

/* Event types written to the event ring. */
enum {
    EV_PORT = 1,      /* a = port index (0=A,1=B,2=C,3=D,4=E), b = pin levels, c = OE */
    EV_CPUCS,         /* a = new CPUCS, b = pclk count (low 32 bits), q = full pclk */
    EV_XREG,          /* a = xdata address, b = value written */
    EV_EP2PKT,        /* CPU-committed EP2 IN packet: a = length, data = first 16 bytes */
    EV_PIXPKT,        /* pixel packets committed by the FIFO: a = packet count, b = packet length */
    EV_PIXDROP,       /* pixel bytes the FIFO did not accept: b = byte count */
    EV_FRAME_START,   /* FRAME_VALID rose: a = frame number, b = coarse integration lines, c = line length, q = pclk */
    EV_FV_FALL,       /* FRAME_VALID fell (PA0 falling edge): a = frame number, q = pclk */
    EV_UART,          /* a = port, b = byte */
    EV_INPKTEND,      /* a = value written */
    EV_FIFORESET,     /* a = value written */
    EV_IFCONFIG,      /* a = value written */
    EV_SENSOR_IDLE,   /* sensor stopped streaming at a frame boundary */
    EV_IRQ,           /* a = vector address */
    EV_HALT,          /* a = reason */
};

typedef struct {
    uint64_t wall;
    uint64_t q;
    uint32_t type, a, b, c;
    uint8_t data[16];
} fx2_event;

#define EVQ 65536

/* Callbacks into Python. */
typedef int  (*i2c_start_cb)(int addr8);        /* returns 1 on ACK */
typedef int  (*i2c_write_cb)(int byte);         /* returns 1 on ACK */
typedef int  (*i2c_read_cb)(int ack);           /* returns the byte; ack=0 for the last byte */
typedef void (*i2c_stop_cb)(void);
typedef void (*pin_cb)(int port, int value, int oe);

typedef struct {
    /* memory */
    uint8_t x[65536];
    uint8_t iram[256];
    uint8_t sfr[128];
    uint8_t dpl1, dph1;
    uint16_t pc;

    /* time */
    uint64_t cycles;          /* 8051 machine cycles executed (4 CPU clocks each) */
    uint64_t wall;            /* wall time, 1/48 MHz units */
    uint64_t pclk;            /* sensor clock edges seen (CLKOUT while CLKOE=1) */
    uint32_t t0acc, t1acc, t2acc;

    /* interrupt state */
    int isr_level;            /* number of nested interrupts in service */
    int isr_prio[4];          /* priority of each nested level */
    int block_irq;            /* skip interrupt check after RETI / IE writes */
    int idle;
    int int2_pending_offset;  /* computed autovector */

    /* run control */
    int attn;                 /* set by side effects that need Python */
    uint32_t attn_reason;
    uint32_t attn_addr;
    int halted;
    int cpu_reset;            /* CPUCS.0 set by the host: CPU held in reset, peripherals run */
    int bad_opcode;

    /* USB device-side state that the CPU sees */
    int connected;            /* D+ pull-up on (DISCON=0) */
    int high_speed;
    int ep0_busy;
    int ep1in_armed;
    int ep1out_armed;
    uint64_t next_sof;
    int sof_enabled_gen;      /* generate SOF interrupts */
    int suspended;
    int susp_reg;             /* SUSPEND (0xE681) written since the last wakeup */
    int osc_off;              /* oscillator stopped: CPU, timers, CLKOUT and I2C halt (TRM 6.2) */
    uint64_t osc_off_wall;    /* wall time the oscillator last stopped */

    /* I2C master */
    int i2c_state;            /* 0 idle, 1 start pending, 2 write mode, 3 read mode */
    uint64_t i2c_busy_until;
    int i2c_ack;
    int i2c_rdbuf;
    int i2c_lastrd;
    int i2c_stop_pending;
    int i2c_done_pending;     /* DONE will be set at busy_until */

    /* GPIO */
    uint8_t pins_in[5];       /* external levels driven onto input pins */
    uint8_t last_port_out[5];
    uint8_t last_oe[5];
    int pa0_prev;

    /* sensor timing model */
    int s_streaming;          /* register 0x301A bit 2 */
    int s_reset;              /* sensor held in reset (PA1 low) */
    uint32_t s_fll, s_llp, s_cit, s_rows, s_cols;      /* pending values */
    uint32_t f_fll, f_llp, f_cit, f_rows, f_cols;      /* latched for the current frame */
    int s_active;             /* a frame is in progress */
    uint32_t s_frame;         /* frame counter */
    uint32_t s_line;          /* current line within the frame */
    uint64_t s_next_pclk;     /* pclk at which the current line ends */
    int s_fv;                 /* FRAME_VALID level */

    /* FIFO / EP2 */
    uint32_t fifo_pending;    /* pixel bytes in the partially filled packet */
    int fifo_naked;           /* FIFORESET NAKALL */

    /* EP2 as a host-to-device (OUT) endpoint, modelled only when the bench asks for it
     * (fx2_setv 20). Buffer ownership follows TRM 8.6.2: after power-on every buffer is
     * the CPU's (EP2CS 0x28, EP2468STAT 0x5A) and each EP2BCL write hands one back. */
    int ep2out_model;
    int ep2out_cpu;           /* buffers holding a packet for the CPU */
    int ep2out_armed;         /* buffers armed for the host */
    int ep2out_bad_skips;     /* EP2BCL writes with no buffer to hand back */
    int ep2out_idle;          /* empty buffers the CPU holds, not armed (after FIFORESET) */

    /* event ring */
    fx2_event ev[EVQ];
    uint32_t ev_head, ev_tail;
    uint32_t ev_lost;

    /* callbacks */
    i2c_start_cb i2c_start;
    i2c_write_cb i2c_write;
    i2c_read_cb i2c_read;
    i2c_stop_cb i2c_stop;
    pin_cb on_pin;

    /* coverage bitmap of executed instruction addresses */
    uint8_t cov[8192];
} fx2_t;

#endif
