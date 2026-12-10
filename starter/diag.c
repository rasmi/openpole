/* A diagnostic version of the MIDI starter, for RAM only (starter/README.md).
 *
 * It enumerates exactly as the starter does (same descriptors, same answers to standard
 * requests, same EP2 set-up), but it never starts anything: it records what arrives on
 * EP0 and EP2, and a host reads the record back with vendor request 0xDA. It is loaded
 * with 0xA0 into a stock camera's RAM and is gone at the next unplug. It never touches
 * the EEPROM or the I2C bus.
 *
 * Requests (all vendor, device recipient):
 *   0xDA IN   wValue = address, wLength <= 64: that many bytes of RAM from the address.
 *   0xDB OUT  wValue = mode, wIndex = flags, no data. Mode bit 0: counter mode (below);
 *             bit 7: after each packet, wait as long as the starter would take over it
 *             (about 9.5 us an event), so that the host sees the starter's pace. Flags:
 *             bit 0 clear the counters and the log, bit 1 re-arm EP2 as the starter
 *             does at start (two SKIP writes) and record the EP2 state around it,
 *             bit 2 disconnect and reconnect first, as the starter's go does in RAM.
 *
 * It runs at 48 MHz (the starter runs at 12): with its fast path in assembly it takes an
 * event in about 7 us, the starter in about 9.5, and mode bit 7 slows it to the starter's.
 *
 * Every 4-byte USB-MIDI event in an EP2 packet is either a channel-1 pitch bend with
 * 7-bit data bytes (0E E0 lo hi), which is decoded as the starter decodes it and stored
 * in the ring at RING, or an anomaly, which is logged in full. In counter mode the 14-bit
 * value hi:lo must count up from 0, and every break in the count is logged.
 *
 * Memory (all RAM, read with 0xDA):
 *   0x0000-0x0FFF  this program
 *   0x1000-0x1103  HIST: EP2 packets by size, 130 u16 (index = bytes / 4, 129 = odd size)
 *   0x1200-0x121F  SNAP: register snapshot at start, never cleared (layout below)
 *   0x1220-0x12FF  ST: counters (struct stats)
 *   0x1300-0x137F  the descriptors, copied here word-aligned for SUDPTR; scratch at 0x1380
 *   0x13C0-0x13FF  the compiler's own variables
 *   0x1400-0x1FFF  LOG: 192 events of 16 bytes
 *   0x2000-0x3FFF  RING: the last 8 KB of decoded bytes, at decoded count mod 8192
 */
#include <stdint.h>

#define X(a) (*(volatile __xdata uint8_t *)(a))

__sfr __at(0x92) MPAGE;
__sfr __at(0x9A) AUTOPTRH1;
__sfr __at(0x9B) AUTOPTRL1;
__sfr __at(0x9D) AUTOPTRH2;
__sfr __at(0x9E) AUTOPTRL2;
__sfr __at(0xAA) EP2468STAT;
__sfr __at(0xAF) AUTOPTRSETUP;

#define CPUCS      X(0xE600)
#define REVID      X(0xE60A)
#define REVCTL     X(0xE60B)
#define EP2CFG     X(0xE612)
#define EP2FIFOCFG X(0xE618)
#define USBIRQ     X(0xE65D)
#define XAUTODAT1  X(0xE67B)
#define USBCS      X(0xE680)
#define USBFRAMEH  X(0xE684)
#define USBFRAMEL  X(0xE685)
#define MICROFRAME X(0xE686)
#define EP0BCH     X(0xE68A)
#define EP0BCL     X(0xE68B)
#define EP2BCH     X(0xE690)
#define EP2BCL     X(0xE691)
#define EP0CS      X(0xE6A0)
#define EP2CS      X(0xE6A3)
#define EP4CS      X(0xE6A4)
#define EP6CS      X(0xE6A5)
#define EP8CS      X(0xE6A6)
#define SUDPTRH    X(0xE6B3)
#define SUDPTRL    X(0xE6B4)
#define SUDPTRCTL  X(0xE6B5)
#define SETUPDAT   ((volatile __xdata uint8_t *)0xE6B8)
#define EP0BUF     ((volatile __xdata uint8_t *)0xE740)
#define EP2BUF     ((volatile __xdata uint8_t *)0xF000)

#define HIST   ((__xdata uint16_t *)0x1000)
#define SNAP   ((__xdata uint8_t *)0x1200)
#define DESC   ((__xdata uint8_t *)0x1300)
#define LOG    ((__xdata uint8_t *)0x1400)
#define RING   ((__xdata uint8_t *)0x2000)
#define LOG_MAX 192

/* SNAP layout */
enum {
	SN_MAGIC = 0x00,    /* 'D' 'G' version */
	SN_POWERON = 0x04,  /* 16 bytes, before anything: POWERON_REGS in diagread.py */
	SN_RENUM = 0x14,    /* after the reconnect, before the SKIPs: EP2CS EP2468STAT EP2BCH EP2BCL */
	SN_SKIP1 = 0x18,    /* after the first SKIP: EP2CS EP2468STAT EP2BCH EP2BCL */
	SN_SKIP2 = 0x1C,    /* after the second */
};

struct stats {                 /* at 0x1220, little-endian; offsets from 0x1200 */
	uint32_t loops;            /* 0x20 main-loop passes: it is alive */
	uint16_t setups;           /* 0x24 SETUPs other than 0xDA/0xDB */
	uint16_t bus_resets;       /* 0x26 */
	uint16_t suspends;         /* 0x28 */
	uint16_t hsgrants;         /* 0x2A */
	uint16_t peeks;            /* 0x2C */
	uint16_t marks;            /* 0x2E */
	uint16_t packets;          /* 0x30 EP2 packets taken */
	uint32_t bytes;            /* 0x32 */
	uint16_t zlps;             /* 0x36 */
	uint16_t odd;              /* 0x38 packets whose size is not a multiple of 4 */
	uint16_t max_bc;           /* 0x3A */
	uint16_t min_bc;           /* 0x3C */
	uint16_t aptr_mismatch;    /* 0x3E packets whose first 4 bytes read differently by autopointer */
	uint32_t events;           /* 0x40 4-byte USB-MIDI events */
	uint32_t good;             /* 0x44 channel-1 pitch bends with 7-bit data */
	uint16_t anomalies;        /* 0x48 everything else */
	uint16_t breaks;           /* 0x4A counter mode: breaks in the count */
	uint16_t expect;           /* 0x4C counter mode: next value */
	uint16_t sum1;             /* 0x4E decoded bytes: s1 += d */
	uint16_t sum2;             /* 0x50 s2 += s1 (both mod 65536) */
	uint32_t decoded;          /* 0x52 decoded bytes (the ring holds the last 8192) */
	uint16_t log_n;            /* 0x56 events logged */
	uint16_t log_lost;         /* 0x58 events not logged: the log was full */
	uint16_t frame_reset;      /* 0x5A USBFRAME when the counters were cleared */
	uint16_t frame_first;      /* 0x5C USBFRAME of the first packet */
	uint16_t frame_last;       /* 0x5E USBFRAME of the last packet */
	uint8_t mode;              /* 0x60 */
	uint8_t usbcs;             /* 0x61 USBCS now (HSM is bit 7) */
	uint16_t inconsistent;     /* 0x62 EP2468STAT says a packet, EP2CS says empty */
	uint16_t packets_logged;   /* 0x64 */
	uint16_t frame_now;        /* 0x66 updated every loop */
};
#define ST (*(__xdata struct stats *)0x1220)
/* The counters live in internal RAM, where they are quick to update, and are copied to ST
 * just before every 0xDA read: the busiest in directly addressed variables, the rest in S. */
static __idata struct stats S;
static __data uint32_t loops, events, good, bytes;
static __data uint16_t packets, s1, s2, expect;
static __data uint8_t counting, pacing;
static __xdata uint8_t * __data rp;     /* the ring at good mod 8192 */
static uint16_t frame(void);

static void flush(void)
{
	__idata uint8_t *s = (__idata uint8_t *)&S;
	__xdata uint8_t *d = (__xdata uint8_t *)&ST;
	uint8_t i;
	S.loops = loops;
	S.events = events;
	S.good = good;
	S.decoded = good;
	S.bytes = bytes;
	S.packets = packets;
	S.sum1 = s1;
	S.sum2 = s2;
	S.expect = expect;
	S.usbcs = USBCS;
	S.frame_now = frame();
	for (i = 0; i < sizeof(struct stats); i++)
		d[i] = s[i];
}

/* Log entries: type, MICROFRAME, USBFRAMEH, USBFRAMEL, then 12 bytes. */
enum { EV_START = 1, EV_SETUP, EV_RESET, EV_SUSPEND, EV_PACKET, EV_ANOMALY, EV_BREAK, EV_MARK,
       EV_HSGRANT };

static const __code uint8_t dev_desc[18] = {
	18, 1, 0x00, 0x02, 0, 0, 0, 64, 0x18, 0x16, 0x40, 0x09, 0x00, 0x00, 0, 0, 0, 1};
static const __code uint8_t conf_desc[63] = {
	9, 2, 63, 0, 2, 1, 0, 0x80, 50,
	9, 4, 0, 0, 0, 1, 1, 0, 0,
	9, 0x24, 1, 0x00, 0x01, 9, 0, 1, 1,
	9, 4, 1, 0, 1, 1, 3, 0, 0,
	7, 0x24, 1, 0x00, 0x01, 27, 0,
	6, 0x24, 2, 1, 1, 0,
	9, 5, 0x02, 2, 0x00, 0x02, 0, 0, 0,
	5, 0x25, 1, 1, 1};
#define DEV_AT  0x1300
#define CONF_AT 0x1320

static __data uint8_t ev[12];

static void log_event(uint8_t type)
{
	__xdata uint8_t *p;
	uint8_t i;
	uint16_t n = S.log_n;
	if (n >= LOG_MAX) {
		S.log_lost++;
		return;
	}
	p = LOG + (n << 4);
	p[0] = type;
	p[1] = MICROFRAME;
	p[2] = USBFRAMEH;
	p[3] = USBFRAMEL;
	for (i = 0; i < 12; i++)
		p[4 + i] = ev[i];
	S.log_n = n + 1;
}

static uint16_t frame(void)
{
	return ((uint16_t)USBFRAMEH << 8) | USBFRAMEL;
}

static void ep2_state(__xdata uint8_t *p)
{
	p[0] = EP2CS;
	p[1] = EP2468STAT;
	p[2] = EP2BCH;
	p[3] = EP2BCL;
}

static void ep2_state_ev(uint8_t o)
{
	ev[o] = EP2CS;
	ev[o + 1] = EP2468STAT;
	ev[o + 2] = EP2BCH;
	ev[o + 3] = EP2BCL;
}

static void clear_counters(void)
{
	__idata uint8_t *p = (__idata uint8_t *)&S;
	uint16_t i;
	for (i = 0; i < sizeof(struct stats); i++)
		p[i] = 0;
	loops = events = good = bytes = 0;
	packets = s1 = s2 = expect = 0;
	rp = RING;
	for (i = 0; i < 130; i++)
		HIST[i] = 0;
	for (i = 0; i < LOG_MAX * 16; i++)
		LOG[i] = 0;
	S.min_bc = 0xFFFF;
	S.frame_reset = frame();
	flush();
}

/* About 1 ms at 48 MHz (4 clocks a cycle). */
static void delay_ms(uint16_t ms)
{
	volatile uint16_t i;
	while (ms--)
		for (i = 0; i < 400; i++)
			;
}

static void reconnect(void)
{
	USBCS = 0x0A;              /* DISCON | RENUM, as the starter's shim */
	delay_ms(50);
	USBCS = 0x02;              /* RENUM */
}

/* The starter's start: AUTOPTRSETUP 0x06 -> 0x07, then EP2BCL = 0x80 twice. */
static void arm(__xdata uint8_t *before, __xdata uint8_t *after1, __xdata uint8_t *after2)
{
	AUTOPTRSETUP++;
	ep2_state(before);
	EP2BCL = 0x80;
	ep2_state(after1);
	EP2BCL = 0x80;
	ep2_state(after2);
}

static void peek(void)
{
	uint16_t a = SETUPDAT[2] | ((uint16_t)SETUPDAT[3] << 8);
	uint8_t n = SETUPDAT[6], i;
	__xdata uint8_t *src = (__xdata uint8_t *)a;
	if (SETUPDAT[7] || n > 64)
		n = 64;
	S.peeks++;
	flush();
	for (i = 0; i < n; i++)
		EP0BUF[i] = src[i];
	EP0BCH = 0;
	EP0BCL = n;
	EP0CS = 0x80;
}

static void mark(void)
{
	uint8_t mode = SETUPDAT[2], flags = SETUPDAT[4], i;
	uint16_t t;
	__xdata uint8_t *tmp = (__xdata uint8_t *)0x1380;   /* 12 bytes of scratch */
	USBIRQ = 0x40;
	EP0CS = 0x80;                          /* status stage first: we may disconnect */
	for (t = 0; t < 4000 && !(USBIRQ & 0x40); t++)  /* EP0ACK, or a few ms */
		;
	if (flags & 1)
		clear_counters();
	S.mode = mode;
	counting = mode & 1;
	pacing = mode & 0x80;
	S.marks++;
	for (i = 0; i < 12; i++)
		tmp[i] = 0;
	if (flags & 4)
		reconnect();
	if (flags & 6)
		arm(tmp, tmp + 4, tmp + 8);
	ev[0] = mode;
	ev[1] = flags;
	for (i = 0; i < 4; i++)
		ev[2 + i] = tmp[i];            /* before: EP2CS EP2468STAT EP2BCH EP2BCL */
	ev[6] = tmp[4];                    /* after the first SKIP: EP2CS EP2468STAT */
	ev[7] = tmp[5];
	for (i = 0; i < 4; i++)
		ev[8 + i] = tmp[8 + i];        /* after the second: all four */
	log_event(EV_MARK);
}

static void setup(void)
{
	uint8_t rt = SETUPDAT[0], rq = SETUPDAT[1], i;
	if (rt == 0xC0 && rq == 0xDA) {
		peek();
		return;
	}
	if (rt == 0x40 && rq == 0xDB) {
		mark();
		return;
	}
	S.setups++;
	for (i = 0; i < 8; i++)
		ev[i] = SETUPDAT[i];
	ev[8] = USBCS;
	ev[9] = EP2CS;
	ev[10] = EP2468STAT;
	ev[11] = EP0CS;
	log_event(EV_SETUP);
	/* From here on, exactly the starter's answers. */
	if (!(rt & 0x80)) {
		EP0CS = 0x80;
		return;
	}
	if (rq == 6) {
		uint8_t t = SETUPDAT[3];
		if (t == 1 || t == 2) {
			SUDPTRH = DEV_AT >> 8;
			SUDPTRL = t == 1 ? (DEV_AT & 0xFF) : (CONF_AT & 0xFF);
			EP0CS = 0x80;
		} else {
			EP0CS = 0x81;
		}
		return;
	}
	EP0CS = 0x81;                          /* the starter stalls every other IN request */
}

static void usb_events(void)
{
	uint8_t irq = USBIRQ & 0x39;           /* HSGRANT URES SUSP SUDAV */
	if (!irq)
		return;
	USBIRQ = irq;
	if (irq & 0x10) {
		S.bus_resets++;
		ev[0] = USBCS;
		ep2_state_ev(1);
		ev[5] = ev[6] = ev[7] = ev[8] = ev[9] = ev[10] = ev[11] = 0;
		log_event(EV_RESET);
	}
	if (irq & 0x20) {
		S.hsgrants++;
		ev[0] = USBCS;
		ep2_state_ev(1);
		log_event(EV_HSGRANT);
	}
	if (irq & 0x08) {
		S.suspends++;
		ev[0] = USBCS;
		ep2_state_ev(1);
		log_event(EV_SUSPEND);
	}
	if (irq & 0x01)
		setup();
}

static __data uint8_t nev, k, nbad;

/* The fast path, in assembly so that it is about as quick as the starter's: from event k,
 * while the events are channel-1 pitch bends with 7-bit data (and, counting, the next
 * value), read them through autopointer 1 as the starter does, decode them as the starter
 * does, keep them in the ring and add them to the sums. Stops at nev, or at the first
 * event it does not take, with k pointing at it; AUTOPTR1 must point at event k. */
static void fast_loop(void) __naked
{
	__asm
	push	ar2                     ; the caller may keep values in r2-r7
	push	ar3
	push	ar4
	push	ar5
	push	ar6
	push	ar7
	mov	0x92,#0xE6              ; MPAGE: @r0 reaches 0xE6xx
	mov	r0,#0x7B                ; XAUTODAT1
	mov	r1,_k
	mov	dpl,_rp
	mov	dph,(_rp + 1)
	mov	r4,_s1
	mov	r5,(_s1 + 1)
	mov	r6,_s2
	mov	r7,(_s2 + 1)
00001$:
	mov	a,r1
	cjne	a,_nev,00002$
	sjmp	00090$
00002$:
	movx	a,@r0                   ; CIN
	cjne	a,#0x0E,00090$
	movx	a,@r0                   ; status
	cjne	a,#0xE0,00090$
	movx	a,@r0                   ; lo
	mov	r2,a
	movx	a,@r0                   ; hi
	mov	r3,a
	orl	a,r2
	jb	acc.7,00090$
	mov	a,_counting
	jz	00003$
	mov	a,r3                    ; value bits 0-7: lo | hi << 7
	rr	a
	anl	a,#0x80
	orl	a,r2
	cjne	a,_expect,00090$
	mov	a,r3                    ; bits 8-13: hi >> 1
	clr	c
	rrc	a
	cjne	a,(_expect + 1),00090$
	mov	a,_expect
	add	a,#1
	mov	_expect,a
	mov	a,(_expect + 1)
	addc	a,#0
	anl	a,#0x3F
	mov	(_expect + 1),a
00003$:
	mov	a,r3                    ; the starter byte: lo | rr(hi)
	rr	a
	orl	a,r2
	movx	@dptr,a
	inc	dptr
	mov	b,a
	mov	a,dph
	cjne	a,#0x40,00004$
	mov	dph,#0x20               ; the ring is 0x2000-0x3FFF
00004$:
	mov	a,b
	add	a,r4                    ; s1 += d
	mov	r4,a
	clr	a
	addc	a,r5
	mov	r5,a
	mov	a,r6                    ; s2 += s1
	add	a,r4
	mov	r6,a
	mov	a,r7
	addc	a,r5
	mov	r7,a
	inc	r1
	sjmp	00001$
00090$:
	mov	_k,r1
	mov	_rp,dpl
	mov	(_rp + 1),dph
	mov	_s1,r4
	mov	(_s1 + 1),r5
	mov	_s2,r6
	mov	(_s2 + 1),r7
	pop	ar7
	pop	ar6
	pop	ar5
	pop	ar4
	pop	ar3
	pop	ar2
	ret
	__endasm;
}

static void anomaly_or_break(uint8_t type, uint8_t b0, uint8_t b1, uint8_t b2, uint8_t b3)
{
	uint32_t e = events + k;
	ev[0] = (uint8_t)e;
	ev[1] = (uint8_t)(e >> 8);
	ev[2] = (uint8_t)(e >> 16);
	ev[3] = b0;
	ev[4] = b1;
	ev[5] = b2;
	ev[6] = b3;
	ev[7] = (uint8_t)packets;
	ev[8] = packets >> 8;
	ev[9] = k;
	ev[10] = EP2BCH;
	ev[11] = EP2BCL;
	log_event(type);
}

/* About 2.7 us an event at 48 MHz: with the fast path's 7 us, the starter's 9.5 us. */
static void pace(uint8_t n)
{
	volatile uint8_t i;
	while (n--)
		for (i = 0; i < 1; i++)
			;
}

static void ep2_packet(void)
{
	uint8_t cs, st, bch, bcl, b0, b1, b2, b3, d, a0, a1, a2, a3;
	uint16_t bc, v;
	__xdata uint8_t *q;
	st = EP2468STAT;
	if (st & 0x01)
		return;                         /* EP2 empty */
	cs = EP2CS;
	bch = EP2BCH;
	bcl = EP2BCL;
	bc = ((uint16_t)bch << 8) | bcl;
	if (cs & 0x04)
		S.inconsistent++;
	if (!packets)
		S.frame_first = frame();
	S.frame_last = frame();
	packets++;
	bytes += bc;
	if (!bc)
		S.zlps++;
	if (bc & 3)
		S.odd++;
	if (bc > S.max_bc)
		S.max_bc = bc;
	if (bc < S.min_bc)
		S.min_bc = bc;
	HIST[(bc & 3) || bc > 512 ? 129 : bc >> 2]++;

	/* the starter reads the packet with autopointer 1: check that it reads the same
	 * (for the first packets only: it costs time) */
	a0 = a1 = a2 = 0;
	if (packets <= 64) {
		AUTOPTRH1 = 0xF0;
		AUTOPTRL1 = 0x00;
		a0 = XAUTODAT1;
		a1 = XAUTODAT1;
		a2 = XAUTODAT1;
		a3 = XAUTODAT1;
		if (a0 != EP2BUF[0] || a1 != EP2BUF[1] || a2 != EP2BUF[2] || a3 != EP2BUF[3])
			S.aptr_mismatch++;
	}

	nev = bc > 512 ? 128 : bc >> 2;
	nbad = 0;
	k = 0;
	for (;;) {
		AUTOPTRH1 = 0xF0 + (k >> 6);
		AUTOPTRL1 = k << 2;
		fast_loop();
		if (k == nev)
			break;
		q = EP2BUF + ((uint16_t)k << 2);
		b0 = q[0];
		b1 = q[1];
		b2 = q[2];
		b3 = q[3];
		if (b0 == 0x0E && b1 == 0xE0 && !((b2 | b3) & 0x80)) {
			/* counting, and not the next value */
			d = b2 | (uint8_t)((b3 >> 1) | (b3 << 7));
			*rp++ = d;
			if (rp == RING + 0x2000)
				rp = RING;
			s1 += d;
			s2 += s1;
			v = b2 | ((uint16_t)b3 << 7);
			S.breaks++;
			anomaly_or_break(EV_BREAK, (uint8_t)v, v >> 8,      /* got, expected */
			                 (uint8_t)expect, expect >> 8);
			expect = (v + 1) & 0x3FFF;
		} else {
			nbad++;
			anomaly_or_break(EV_ANOMALY, b0, b1, b2, b3);
		}
		k++;
	}
	if (pacing)
		pace(nev);
	events += nev;
	good += nev - nbad;
	if (nbad)
		S.anomalies += nbad;

	EP2BCL = 0x80;                          /* SKIP: back to the host, as the starter */

	if (packets <= 24 || (bc & 3) || bc > 512) {
		S.packets_logged++;
		ev[0] = cs;
		ev[1] = st;
		ev[2] = bch;
		ev[3] = bcl;
		ev[4] = (uint8_t)packets;
		ev[5] = packets >> 8;
		ev[6] = EP2BUF[0];              /* now the next buffer's: see diagread.py */
		ev[7] = a0;
		ev[8] = a1;
		ev[9] = a2;
		ev[10] = EP2CS;                 /* after the SKIP */
		ev[11] = EP2468STAT;
		log_event(EV_PACKET);
	}
}

void main(void)
{
	uint8_t i;
	/* Before anything: the state the starter would start in. */
	SNAP[SN_POWERON + 0] = EP2CS;
	SNAP[SN_POWERON + 1] = EP2468STAT;
	SNAP[SN_POWERON + 2] = EP2BCH;
	SNAP[SN_POWERON + 3] = EP2BCL;
	SNAP[SN_POWERON + 4] = EP2CFG;
	SNAP[SN_POWERON + 5] = EP2FIFOCFG;
	SNAP[SN_POWERON + 6] = USBCS;
	SNAP[SN_POWERON + 7] = CPUCS;
	SNAP[SN_POWERON + 8] = AUTOPTRSETUP;
	SNAP[SN_POWERON + 9] = AUTOPTRH2;
	SNAP[SN_POWERON + 10] = AUTOPTRL2;
	SNAP[SN_POWERON + 11] = REVCTL;
	SNAP[SN_POWERON + 12] = EP4CS;
	SNAP[SN_POWERON + 13] = EP6CS;
	SNAP[SN_POWERON + 14] = SUDPTRCTL;
	SNAP[SN_POWERON + 15] = REVID;
	SNAP[SN_MAGIC + 0] = 'D';
	SNAP[SN_MAGIC + 1] = 'G';
	SNAP[SN_MAGIC + 2] = 1;
	SNAP[SN_MAGIC + 3] = 0;

	CPUCS = (CPUCS & ~0x18) | 0x10;         /* 48 MHz: keep up with the starter's assembly */
	for (i = 0; i < sizeof(dev_desc); i++)
		DESC[i] = dev_desc[i];
	for (i = 0; i < sizeof(conf_desc); i++)
		DESC[CONF_AT - DEV_AT + i] = conf_desc[i];
	clear_counters();
	for (i = 0; i < 12; i++)
		ev[i] = SNAP[SN_POWERON + i];
	log_event(EV_START);

	reconnect();
	arm(SNAP + SN_RENUM, SNAP + SN_SKIP1, SNAP + SN_SKIP2);

	for (;;) {
		loops++;
		usb_events();
		ep2_packet();
	}
}
