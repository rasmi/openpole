/* Unplug-timing probe, for RAM only (starter/README.md, `hw/starter_try.py probe`).
 *
 * How long does the CPU keep running after the cable is pulled, and does the chip raise
 * USB suspend (SUSP, 3 ms after the bus goes quiet) before it stops? The PARK starter
 * clears RENUM on SUSP and still came back stuck after a short unplug, while a CPU that
 * only loops, with RENUM left at 0, came back as stock (2026-12-10).
 *
 * It is loaded with 0xA0 into a stock camera and never touches USB: RENUM stays 0, so the
 * chip's own device keeps answering, and a short unplug leaves the camera stock, as with
 * the loop. It runs at 12 MHz, as the starter does. Timer 0 counts microseconds since the
 * last SOF (the host sends one every 125 us at high speed): every SOF restarts it. Once
 * 256 us pass with no SOF it starts a tape: 2048 entries as fast as it can (each with the
 * microseconds since the last SOF), then 1024 more, one every 4096 us (about 4.2 s in all).
 * The first SUSP of a tape is written 32 times. When the power goes the tape stops; a
 * short unplug flips about 2% of RAM's bits but leaves the rest, so the host reads the
 * tape back afterwards with 0xA0 (CPU held in reset) and starter/probe.py decodes it,
 * with majority votes where there are copies. If the SOFs come back (a real suspend and
 * resume) the tape stops, is cleared, and the next one gets the next run number.
 *
 * Memory:
 *   0x0000-0x0DFF  this program
 *   0x0E00-0x0E0F  ST: "PRB1", SOF count (u32, little-endian), run, active, SUSP count
 *   0x0E40-0x0EBF  SUSP: 32 copies of [run, overflows, us high, us low] (first SUSP of a run)
 *   0x0EC0-0x0EFF  HDR: 16 copies of [0x3C, run, ~run, 0xC3]
 *   0x0F00-0x0FFF  the compiler's own variables
 *   0x1000-0x3FFF  TAPE: 3072 entries of [run, k ^ 0xA5, a, b]: k < 2048: a:b = us since
 *                  the last SOF (0xFFFF if more); after: a = overflows of 65536 us, b = the
 *                  timer's high byte (256 us units)
 * Everything from 0x0E00 up is cleared at start. Runs start at 0x5A so that a cleared
 * entry never decodes as a written one.
 */
#include <stdint.h>

#define X(a) (*(volatile __xdata uint8_t *)(a))

__sfr __at(0x89) TMOD;
__sfr __at(0x8A) TL0;
__sfr __at(0x8C) TH0;
__sbit __at(0x8C) TR0;
__sbit __at(0x8D) TF0;

#define USBIRQ X(0xE65D)

#define ST      0x0E00
#define SUSPC   0x0E40
#define HDRC    0x0EC0
#define TAPE    0x1000
#define FINE    2048
#define ENTRIES 3072
#define RUN0    0x5A

#define ST_SOFS   (*(volatile __xdata uint32_t *)(ST + 4))
#define ST_RUN    X(ST + 8)
#define ST_ACTIVE X(ST + 9)
#define ST_SUSPS  X(ST + 10)

static __data uint8_t run, active, ovf, lastth, susp_run, th, tl;
static __data uint16_t k;
static __xdata uint8_t * __data p;

/* ovf:th:tl = microseconds since the last SOF, read so that the three agree: a timer
 * overflow that has happened but is not counted yet is counted first. */
static void now(void)
{
    th = TH0;
    tl = TL0;
    if (TH0 != th) {
        th = TH0;
        tl = TL0;
    }
    if (TF0) {
        TF0 = 0;
        if (ovf != 0xFF)
            ovf++;
        th = TH0;
        tl = TL0;
    }
}

static void header(void)
{
    __xdata uint8_t *q = (__xdata uint8_t *)HDRC;
    uint8_t i;
    for (i = 0; i < 16; i++) {
        *q++ = 0x3C;
        *q++ = run;
        *q++ = ~run;
        *q++ = 0xC3;
    }
    ST_RUN = run;
}

static void clear_tape(void)
{
    __xdata uint8_t *q;
    for (q = (__xdata uint8_t *)TAPE; q != (__xdata uint8_t *)0x4000; q++)
        *q = 0;
}

static void start_tape(void)
{
    active = 1;
    k = 0;
    p = (__xdata uint8_t *)TAPE;
    lastth = 0xFF;
    ST_ACTIVE = 1;
}

static void susp_record(void)
{
    __xdata uint8_t *q = (__xdata uint8_t *)SUSPC;
    uint8_t i;
    if (susp_run == run)
        return;
    susp_run = run;
    now();
    for (i = 0; i < 32; i++) {
        *q++ = run;
        *q++ = ovf;
        *q++ = th;
        *q++ = tl;
    }
}

void main(void)
{
    __xdata uint8_t *q;
    uint8_t irq;

    TR0 = 0;
    TMOD = 0x01;                    /* timer 0: 16 bits, CLKOUT/12 = 1 us at 12 MHz */
    TH0 = 0;
    TL0 = 0;
    TF0 = 0;
    for (q = (__xdata uint8_t *)ST; q != (__xdata uint8_t *)0x4000; q++)
        *q = 0;
    X(ST) = 'P';
    X(ST + 1) = 'R';
    X(ST + 2) = 'B';
    X(ST + 3) = '1';
    run = RUN0;
    active = 0;
    ovf = 0;
    susp_run = 0;
    header();
    USBIRQ = 0x0A;                  /* clear stale SOF and SUSP; nothing else */
    TR0 = 1;

    for (;;) {
        irq = USBIRQ;
        if (irq & 0x02) {           /* SOF: the host is there */
            USBIRQ = 0x02;
            TR0 = 0;
            TL0 = 0;
            TH0 = 0;
            TF0 = 0;
            TR0 = 1;
            ovf = 0;
            ST_SOFS++;
            if (active) {           /* the SOFs came back: close this tape */
                active = 0;
                ST_ACTIVE = 0;
                run++;
                header();
                clear_tape();       /* about 100 ms, with the host there */
            }
            continue;
        }
        if (TF0) {
            TF0 = 0;
            if (ovf != 0xFF)
                ovf++;
        }
        if (irq & 0x08) {           /* SUSP */
            USBIRQ = 0x08;
            ST_SUSPS++;
            if (!active)
                start_tape();
            susp_record();
        }
        if (!active) {
            if (TH0 == 0 && ovf == 0)
                continue;           /* less than 256 us since the last SOF */
            start_tape();
        }
        if (k < FINE) {
            now();
            if (ovf)
                th = tl = 0xFF;
            p[0] = run;
            p[1] = (uint8_t)k ^ 0xA5;
            p[2] = th;
            p[3] = tl;
            p += 4;
            k++;
        } else if (k < ENTRIES) {
            now();
            if ((th & 0xF0) != lastth) {    /* every 4096 us */
                lastth = th & 0xF0;
                p[0] = run;
                p[1] = (uint8_t)k ^ 0xA5;
                p[2] = ovf;
                p[3] = th;
                p += 4;
                k++;
            }
        }
    }
}
