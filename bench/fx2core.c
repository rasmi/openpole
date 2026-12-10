/* fx2core.c: see fx2core.h. Public-documentation-only FX2LP model. */
#include <stdlib.h>
#include <string.h>
#include "fx2core.h"

/* ---- SFR addresses ---- */
#define S_IOA 0x80
#define S_SP 0x81
#define S_DPL 0x82
#define S_DPH 0x83
#define S_DPL1 0x84
#define S_DPH1 0x85
#define S_DPS 0x86
#define S_PCON 0x87
#define S_TCON 0x88
#define S_TMOD 0x89
#define S_TL0 0x8A
#define S_TL1 0x8B
#define S_TH0 0x8C
#define S_TH1 0x8D
#define S_CKCON 0x8E
#define S_IOB 0x90
#define S_EXIF 0x91
#define S_MPAGE 0x92
#define S_SCON0 0x98
#define S_SBUF0 0x99
#define S_APTR1H 0x9A
#define S_APTR1L 0x9B
#define S_XAUTODAT1 0x9C
#define S_APTR2H 0x9D
#define S_APTR2L 0x9E
#define S_XAUTODAT2 0x9F
#define S_IOC 0xA0
#define S_INT2CLR 0xA1
#define S_INT4CLR 0xA2
#define S_IE 0xA8
#define S_EP2468STAT 0xAA
#define S_EP24FIFOFLGS 0xAB
#define S_EP68FIFOFLGS 0xAC
#define S_APTRSETUP 0xAF
#define S_IOD 0xB0
#define S_IOE 0xB1
#define S_OEA 0xB2
#define S_OEB 0xB3
#define S_OEC 0xB4
#define S_OED 0xB5
#define S_OEE 0xB6
#define S_IP 0xB8
#define S_EP01STAT 0xBA
#define S_SCON1 0xC0
#define S_SBUF1 0xC1
#define S_T2CON 0xC8
#define S_RCAP2L 0xCA
#define S_RCAP2H 0xCB
#define S_TL2 0xCC
#define S_TH2 0xCD
#define S_PSW 0xD0
#define S_EICON 0xD8
#define S_ACC 0xE0
#define S_EIE 0xE8
#define S_B 0xF0
#define S_EIP 0xF8

/* ---- XDATA registers ---- */
#define X_CPUCS 0xE600
#define X_IFCONFIG 0xE601
#define X_FIFORESET 0xE604
#define X_FIFOPINPOLAR 0xE609
#define X_REVID 0xE60A
#define X_EP2CFG 0xE612
#define X_EP1OUTCFG 0xE610
#define X_EP1INCFG 0xE611
#define X_EP2FIFOCFG 0xE618
#define X_EP2AUTOINLENH 0xE620
#define X_EP2AUTOINLENL 0xE621
#define X_INPKTEND 0xE648
#define X_USBIE 0xE65C
#define X_USBIRQ 0xE65D
#define X_EPIE 0xE65E
#define X_EPIRQ 0xE65F
#define X_INT2IVEC 0xE666
#define X_INT4IVEC 0xE667
#define X_INTSETUP 0xE668
#define X_PORTACFG 0xE670
#define X_I2CS 0xE678
#define X_I2DAT 0xE679
#define X_I2CTL 0xE67A
#define X_XAUTODAT1 0xE67B
#define X_XAUTODAT2 0xE67C
#define X_USBCS 0xE680
#define X_USBFRAMEH 0xE684
#define X_USBFRAMEL 0xE685
#define X_MICROFRAME 0xE686
#define X_EP0BCH 0xE68A
#define X_EP0BCL 0xE68B
#define X_EP1OUTBC 0xE68D
#define X_EP1INBC 0xE68F
#define X_EP2BCH 0xE690
#define X_EP2BCL 0xE691
#define X_EP0CS 0xE6A0
#define X_EP1OUTCS 0xE6A1
#define X_EP1INCS 0xE6A2
#define X_EP2CS 0xE6A3
#define X_EP2FIFOFLGS 0xE6A7
#define X_SUDPTRH 0xE6B3
#define X_SUDPTRL 0xE6B4
#define X_SUDPTRCTL 0xE6B5

/* attention reasons (bit mask) */
#define A_EP0BCL 0x01
#define A_EP0CS 0x02
#define A_SUDPTR 0x04
#define A_EP1INBC 0x08
#define A_EP1OUTBC 0x10
#define A_USBCS 0x20
#define A_HALT 0x40
#define A_EP2 0x80
#define A_EP2OUT 0x200
#define A_EP6IN 0x400
#define X_EP6CFG 0xE614
#define X_EP6BCL 0xE699
#define X_OUTPKTEND 0xE649

static uint8_t cyc_tab[256];
static uint8_t len_tab[256];
static int tabs_ready;

static void build_tabs(void) {
    static const char *rows[16] = {
        "1231121111111111", "3231121111111111", "3211221111111111", "3211221111111111",
        "2223221111111111", "2223221111111111", "2223221111111111", "2221232222222222",
        "2221132222222222", "3221221111111111", "2221112222222222", "2221333333333333",
        "2221121111111111", "2221131122222222", "1211121111111111", "1211121111111111"};
    for (int op = 0; op < 256; op++) len_tab[op] = rows[op >> 4][op & 15] - '0';
    for (int op = 0; op < 256; op++) {
        int L = len_tab[op], c = L;               /* default: one cycle per byte */
        if ((op & 15) == 1) c = 3;                /* AJMP/ACALL */
        switch (op) {
        case 0x02: case 0x12: c = 4; break;       /* LJMP, LCALL */
        case 0x22: case 0x32: c = 4; break;       /* RET, RETI */
        case 0x10: case 0x20: case 0x30: c = 4; break; /* JBC, JB, JNB */
        case 0x40: case 0x50: case 0x60: case 0x70: case 0x80: c = 3; break;
        case 0x73: c = 3; break;                  /* JMP @A+DPTR */
        case 0x83: case 0x93: c = 2; break;       /* MOVC */
        case 0x84: case 0xA4: c = 5; break;       /* DIV, MUL */
        case 0xA3: c = 3; break;                  /* INC DPTR */
        case 0xD5: c = 4; break;                  /* DJNZ direct */
        default: break;
        }
        if (op >= 0xB4 && op <= 0xBF) c = 4;       /* CJNE */
        if (op >= 0xD8 && op <= 0xDF) c = 3;       /* DJNZ Rn */
        cyc_tab[op] = c;
    }
    tabs_ready = 1;
}

/* ---- events ---- */
static fx2_event *ev_push(fx2_t *m, int type) {
    uint32_t next = (m->ev_head + 1) % EVQ;
    if (next == m->ev_tail) { m->ev_lost++; return NULL; }
    fx2_event *e = &m->ev[m->ev_head];
    memset(e, 0, sizeof *e);
    e->type = type; e->wall = m->wall;
    m->ev_head = next;
    return e;
}

/* ---- helpers ---- */
#define SFR(a) (m->sfr[(a) - 0x80])
static inline int cpu_mhz(fx2_t *m) {
    int s = (m->x[X_CPUCS] >> 3) & 3;
    return s == 0 ? 12 : s == 1 ? 24 : 48;
}
static inline int clkoe(fx2_t *m) { return (m->x[X_CPUCS] >> 1) & 1; }

static int int2_req(fx2_t *m) {
    return ((m->x[X_USBIRQ] & m->x[X_USBIE] & 0x7F) | (m->x[X_EPIRQ] & m->x[X_EPIE])) != 0;
}
static int int2_vec(fx2_t *m) {
    uint8_t u = m->x[X_USBIRQ] & m->x[X_USBIE] & 0x7F;
    for (int i = 0; i < 7; i++) if (u & (1 << i)) return i * 4;
    uint8_t e = m->x[X_EPIRQ] & m->x[X_EPIE];
    for (int i = 0; i < 8; i++) if (e & (1 << i)) return 0x20 + i * 4;
    return 0;
}

static uint8_t port_value(fx2_t *m, int p) {
    static const uint8_t ports[5] = {S_IOA, S_IOB, S_IOC, S_IOD, S_IOE};
    static const uint8_t oes[5] = {S_OEA, S_OEB, S_OEC, S_OED, S_OEE};
    uint8_t oe = SFR(oes[p]);
    return (SFR(ports[p]) & oe) | (m->pins_in[p] & ~oe);
}

static void check_port(fx2_t *m, int p) {
    static const uint8_t ports[5] = {S_IOA, S_IOB, S_IOC, S_IOD, S_IOE};
    static const uint8_t oes[5] = {S_OEA, S_OEB, S_OEC, S_OED, S_OEE};
    uint8_t oe = SFR(oes[p]);
    uint8_t out = SFR(ports[p]) & oe;
    if (out != m->last_port_out[p] || oe != m->last_oe[p]) {
        m->last_port_out[p] = out; m->last_oe[p] = oe;
        fx2_event *e = ev_push(m, EV_PORT);
        if (e) { e->a = p; e->b = out; e->c = oe; }
        if (m->on_pin) m->on_pin(p, out, oe);
    }
}

static void fifo_input(fx2_t *m, uint32_t nbytes);

static void set_fv(fx2_t *m, int fv) {
    int old = m->s_fv;
    m->s_fv = fv;
    if (fv) m->pins_in[0] |= 1; else m->pins_in[0] &= ~1;
    if (old && !fv) {
        /* PA0 falling edge: INT0 if PA0 is configured as INT0 and edge-triggered */
        if ((m->x[X_PORTACFG] & 1) && (SFR(S_TCON) & 1)) SFR(S_TCON) |= 0x02;
    }
}

static void sensor_latch(fx2_t *m) {
    m->f_fll = m->s_fll; m->f_llp = m->s_llp ? m->s_llp : 1; m->f_cit = m->s_cit;
    m->f_rows = m->s_rows; m->f_cols = m->s_cols;
}

static void sensor_start_frame(fx2_t *m) {
    sensor_latch(m);
    m->s_active = 1; m->s_line = 0; m->s_frame++;
    m->s_next_pclk = m->pclk + m->f_llp;
    set_fv(m, m->f_rows > 0);
    fx2_event *e = ev_push(m, EV_FRAME_START);
    if (e) { e->a = m->s_frame; e->b = m->f_cit; e->c = m->f_llp; e->q = m->pclk; }
}

static void sensor_advance(fx2_t *m) {
    for (;;) {
        if (!m->s_active) {
            if (m->s_streaming && !m->s_reset) sensor_start_frame(m);
            else return;
        }
        if (m->pclk < m->s_next_pclk) return;
        /* line s_line has ended */
        uint32_t total = m->f_fll > m->f_cit + 1 ? m->f_fll : m->f_cit + 1;
        if (m->s_line < m->f_rows) {
            int pol_ok = (m->x[X_FIFOPINPOLAR] & 0x04) != 0;   /* SLWR active high = LINE_VALID */
            uint32_t n = pol_ok ? m->f_cols : (m->f_llp > m->f_cols ? m->f_llp - m->f_cols : 0);
            fifo_input(m, n);
        }
        m->s_line++;
        if (m->s_line == m->f_rows) {
            set_fv(m, 0);
            fx2_event *e = ev_push(m, EV_FV_FALL);
            if (e) { e->a = m->s_frame; e->q = m->s_next_pclk; }
        }
        if (m->s_line >= total) {
            m->s_active = 0;
            if (m->s_streaming && !m->s_reset) {
                uint64_t t = m->s_next_pclk;
                sensor_latch(m);
                m->s_active = 1; m->s_line = 0; m->s_frame++;
                m->s_next_pclk = t + m->f_llp;
                set_fv(m, m->f_rows > 0);
                fx2_event *e = ev_push(m, EV_FRAME_START);
                if (e) { e->a = m->s_frame; e->b = m->f_cit; e->c = m->f_llp; e->q = t; }
            } else {
                set_fv(m, 0);
                ev_push(m, EV_SENSOR_IDLE);
                return;
            }
        } else {
            m->s_next_pclk += m->f_llp;
        }
    }
}

static int fifo_path_on(fx2_t *m) {
    uint8_t ifc = m->x[X_IFCONFIG];
    if ((ifc & 3) != 3) return 0;              /* not slave FIFO */
    if (ifc & 0x80) return 0;                  /* internal IFCLK: pixel clock not used */
    uint8_t cfg = m->x[X_EP2CFG];
    if ((cfg & 0xC0) != 0xC0) return 0;        /* EP2 must be valid and IN */
    if (!(m->x[X_EP2FIFOCFG] & 0x08)) return 0; /* AUTOIN */
    if (m->fifo_naked) return 0;
    return 1;
}

static void fifo_input(fx2_t *m, uint32_t n) {
    if (!n) return;
    if (!fifo_path_on(m)) {
        if ((m->x[X_IFCONFIG] & 3) == 3) {
            fx2_event *e = ev_push(m, EV_PIXDROP);
            if (e) e->b = n;
        }
        return;
    }
    if (m->x[X_EP2FIFOCFG] & 1) n *= 2;        /* WORDWIDE: 16 bits per IFCLK edge */
    uint32_t L = ((m->x[X_EP2AUTOINLENH] & 7) << 8) | m->x[X_EP2AUTOINLENL];
    if (!L) L = 512;
    m->fifo_pending += n;
    uint32_t k = m->fifo_pending / L;
    m->fifo_pending %= L;
    if (k) {
        uint32_t prev = (m->ev_head + EVQ - 1) % EVQ;
        if (m->ev_head != m->ev_tail && m->ev[prev].type == EV_PIXPKT && m->ev[prev].b == L) {
            m->ev[prev].a += k;
        } else {
            fx2_event *e = ev_push(m, EV_PIXPKT);
            if (e) { e->a = k; e->b = L; }
        }
    }
}

/* ---- I2C master ---- */
static uint64_t i2c_bit(fx2_t *m) { return (m->x[X_I2CTL] & 1) ? WALL_HZ / 400000 : WALL_HZ / 100000; }
static void i2c_begin(fx2_t *m, int bits) {
    m->i2c_busy_until = m->wall + bits * i2c_bit(m);
    m->i2c_done_pending = 1;
    m->x[X_I2CS] &= ~0x01;                    /* DONE clears */
}
static uint8_t i2cs_read(fx2_t *m) {
    uint8_t v = m->x[X_I2CS] & 0xE1;          /* START, STOP, LASTRD, DONE */
    v &= ~0x02;
    if (m->i2c_ack) v |= 0x02;
    v |= 0x08;                                /* ID: 8-bit address EEPROM present */
    if ((v & 0x40) && m->wall >= m->i2c_busy_until) { v &= ~0x40; m->x[X_I2CS] &= ~0x40; }
    return v;
}
static void i2cs_write(fx2_t *m, uint8_t v) {
    uint8_t cur = m->x[X_I2CS];
    if (v & 0x80) { cur |= 0x80; m->i2c_state = 1; }
    if (v & 0x20) { cur |= 0x20; m->i2c_lastrd = 1; }
    if (v & 0x40) {
        if (m->i2c_state == 3) {
            m->i2c_stop_pending = 1; cur |= 0x40;
        } else {
            if (m->i2c_state != 0 && m->i2c_stop) m->i2c_stop();
            m->i2c_state = 0;
            cur |= 0x40;
            if (m->i2c_busy_until < m->wall) m->i2c_busy_until = m->wall;
            m->i2c_busy_until += i2c_bit(m);
        }
    }
    m->x[X_I2CS] = cur;
}
static void i2dat_write(fx2_t *m, uint8_t v) {
    m->x[X_I2DAT] = v;
    if (m->i2c_state == 1) {
        m->x[X_I2CS] &= ~0x80;
        m->i2c_ack = m->i2c_start ? m->i2c_start(v) : 0;
        m->i2c_state = (v & 1) ? 3 : 2;
        m->i2c_lastrd = 0; m->x[X_I2CS] &= ~0x20;
        i2c_begin(m, 10);
    } else if (m->i2c_state == 2) {
        m->i2c_ack = m->i2c_write ? m->i2c_write(v) : 0;
        i2c_begin(m, 9);
    }
}
static uint8_t i2dat_read(fx2_t *m) {
    uint8_t v = (uint8_t)m->i2c_rdbuf;
    if (m->i2c_state == 3) {
        if (m->i2c_stop_pending) {
            if (m->i2c_stop) m->i2c_stop();
            m->i2c_stop_pending = 0; m->i2c_state = 0;
            m->i2c_busy_until = m->wall + i2c_bit(m);
        } else {
            int last = m->i2c_lastrd;
            m->i2c_rdbuf = m->i2c_read ? m->i2c_read(!last) : 0xFF;
            if (last) { m->i2c_lastrd = 0; m->x[X_I2CS] &= ~0x20; }
            i2c_begin(m, 9);
        }
    }
    return v;
}

/* ---- interrupts ---- */
void fx2_set_irq(fx2_t *m, int reg, int bits) {
    uint8_t before = int2_req(m);
    m->x[reg] |= bits;
    if (int2_req(m) && (!before || 1)) SFR(S_EXIF) |= 0x10;
}

/* ---- memory access ---- */
static uint16_t dptr(fx2_t *m) {
    if (SFR(S_DPS) & 1) return (SFR(S_DPH1) << 8) | SFR(S_DPL1);
    return (SFR(S_DPH) << 8) | SFR(S_DPL);
}
static void set_dptr(fx2_t *m, uint16_t v) {
    if (SFR(S_DPS) & 1) { SFR(S_DPH1) = v >> 8; SFR(S_DPL1) = v & 0xFF; }
    else { SFR(S_DPH) = v >> 8; SFR(S_DPL) = v & 0xFF; }
}

static uint8_t xread(fx2_t *m, uint16_t a);
static void xwrite(fx2_t *m, uint16_t a, uint8_t v);

static uint16_t aptr(fx2_t *m, int n) {
    return n == 1 ? (SFR(S_APTR1H) << 8) | SFR(S_APTR1L) : (SFR(S_APTR2H) << 8) | SFR(S_APTR2L);
}
static void aptr_inc(fx2_t *m, int n) {
    uint8_t setup = SFR(S_APTRSETUP);
    if (n == 1 && (setup & 2)) { uint16_t p = aptr(m, 1) + 1; SFR(S_APTR1H) = p >> 8; SFR(S_APTR1L) = p; }
    if (n == 2 && (setup & 4)) { uint16_t p = aptr(m, 2) + 1; SFR(S_APTR2H) = p >> 8; SFR(S_APTR2L) = p; }
}

/* EP2 configured as a valid OUT endpoint while the OUT model is on */
static int ep2_out(fx2_t *m) { return m->ep2out_model && (m->x[X_EP2CFG] & 0xC0) == 0x80; }
static int ep2_nbuf(fx2_t *m) { int b = m->x[X_EP2CFG] & 3; return b == 0 ? 4 : b == 3 ? 3 : 2; }
/* A SKIP (EP2BCL or OUTPKTEND): the CPU gives a buffer to the host. A buffer holding a
 * packet goes first; otherwise an empty one the CPU holds after FIFORESET is armed. */
static void ep2out_skip(fx2_t *m) {
    if (m->ep2out_cpu > 0) { m->ep2out_cpu--; m->ep2out_armed++; }
    else if (m->ep2out_idle > 0) { m->ep2out_idle--; m->ep2out_armed++; }
    else m->ep2out_bad_skips++;
}

static uint8_t sfr_read(fx2_t *m, uint8_t a) {
    switch (a) {
    case S_IOA: return port_value(m, 0);
    case S_IOB: return port_value(m, 1);
    case S_IOC: return port_value(m, 2);
    case S_IOD: return port_value(m, 3);
    case S_IOE: return port_value(m, 4);
    case S_PSW: {
        uint8_t acc = SFR(S_ACC), p = 0;
        while (acc) { p ^= acc & 1; acc >>= 1; }
        return (SFR(S_PSW) & 0xFE) | p;
    }
    case S_EP01STAT:
        return (m->ep0_busy ? 1 : 0) | (m->ep1out_armed ? 0 : 0) | (m->ep1in_armed ? 4 : 0);
    case S_EP2468STAT: {
        uint8_t v = 0x01 | 0x04 | 0x10 | 0x40;                 /* all FIFOs empty */
        if (ep2_out(m))
            v = (v & ~0x03) | (m->ep2out_cpu == 0 ? 0x01 : 0) | (m->ep2out_cpu >= ep2_nbuf(m) ? 0x02 : 0);
        return v;
    }
    case S_EP24FIFOFLGS: return 0x22;
    case S_EP68FIFOFLGS: return 0x22;
    case S_XAUTODAT1: { uint8_t v = xread(m, aptr(m, 1)); aptr_inc(m, 1); return v; }
    case S_XAUTODAT2: { uint8_t v = xread(m, aptr(m, 2)); aptr_inc(m, 2); return v; }
    default: return SFR(a);
    }
}

static void sfr_write(fx2_t *m, uint8_t a, uint8_t v) {
    switch (a) {
    case S_IOA: case S_OEA: SFR(a) = v; check_port(m, 0); return;
    case S_IOB: case S_OEB: SFR(a) = v; check_port(m, 1); return;
    case S_IOC: case S_OEC: SFR(a) = v; check_port(m, 2); return;
    case S_IOD: case S_OED: SFR(a) = v; check_port(m, 3); return;
    case S_IOE: case S_OEE: SFR(a) = v; check_port(m, 4); return;
    case S_SBUF0: { SFR(a) = v; SFR(S_SCON0) |= 0x02; fx2_event *e = ev_push(m, EV_UART); if (e) { e->a = 0; e->b = v; } return; }
    case S_SBUF1: { SFR(a) = v; SFR(S_SCON1) |= 0x02; fx2_event *e = ev_push(m, EV_UART); if (e) { e->a = 1; e->b = v; } return; }
    case S_INT2CLR: SFR(S_EXIF) &= ~0x10; return;
    case S_INT4CLR: SFR(S_EXIF) &= ~0x40; return;
    case S_PCON:
        SFR(a) = v & ~1;
        if (v & 1) {
            m->idle = 1;
            /* TRM 6.1: the oscillator stops if the bus is suspended or SUSPEND was written,
             * and no enabled WAKEUP pin is active. The WAKEUP pin is not modelled (inactive);
             * WU2 is PA3, active high when WU2POL is set. */
            uint8_t wk = m->x[0xE682];
            int pa3 = (SFR(S_OEA) & 8) ? (SFR(S_IOA) >> 3) & 1 : 1;
            int wu2 = (wk & 0x02) && pa3 == ((wk >> 5) & 1);
            if ((m->suspended || m->susp_reg) && !wu2) { m->osc_off = 1; m->osc_off_wall = m->wall; }
        }
        return;
    case S_IE: case S_IP: case S_EIE: case S_EIP: SFR(a) = v; m->block_irq = 1; return;
    case S_XAUTODAT1: xwrite(m, aptr(m, 1), v); aptr_inc(m, 1); return;
    case S_XAUTODAT2: xwrite(m, aptr(m, 2), v); aptr_inc(m, 2); return;
    case S_EP01STAT: case S_EP2468STAT: case S_EP24FIFOFLGS: case S_EP68FIFOFLGS: return;
    default: SFR(a) = v; return;
    }
}

static uint8_t xread(fx2_t *m, uint16_t a) {
    if (a < 0xE600) return m->x[a];
    switch (a) {
    case X_REVID: return 0x04;
    case X_I2CS: return i2cs_read(m);
    case X_I2DAT: return i2dat_read(m);
    case X_INT2IVEC: return int2_vec(m);
    case X_INT4IVEC: return 0x80;
    case X_EP0CS: return (m->x[a] & 0x81) | (m->ep0_busy ? 2 : 0);
    case X_EP1OUTCS: return (m->x[a] & 1) | (m->ep1out_armed ? 2 : 0);
    case X_EP1INCS: return (m->x[a] & 1) | (m->ep1in_armed ? 2 : 0);
    case X_EP2CS:
        if (ep2_out(m))
            return (m->x[a] & 1) | (m->ep2out_cpu == 0 ? 0x04 : 0) |
                   (m->ep2out_cpu >= ep2_nbuf(m) ? 0x08 : 0) | ((m->ep2out_cpu & 7) << 4);
        return (m->x[a] & 1) | 0x04;
    case X_EP2FIFOFLGS: return 0x02;
    case X_USBCS: return (m->x[a] & 0x0F) | (m->high_speed ? 0x80 : 0);
    case X_XAUTODAT1: { uint8_t v = xread(m, aptr(m, 1)); aptr_inc(m, 1); return v; }
    case X_XAUTODAT2: { uint8_t v = xread(m, aptr(m, 2)); aptr_inc(m, 2); return v; }
    case X_USBFRAMEL: { uint64_t fr = m->wall / (WALL_HZ / 1000); return fr & 0xFF; }
    case X_USBFRAMEH: { uint64_t fr = m->wall / (WALL_HZ / 1000); return (fr >> 8) & 7; }
    case X_MICROFRAME: { uint64_t uf = m->wall / (WALL_HZ / 8000); return uf & 7; }
    default: return m->x[a];
    }
}

static void attn(fx2_t *m, uint32_t why, uint16_t a) { m->attn = 1; m->attn_reason |= why; m->attn_addr = a; }

static void xwrite(fx2_t *m, uint16_t a, uint8_t v) {
    if (a < 0xE600) { m->x[a] = v; return; }
    if (a >= 0xE740) { m->x[a] = v; return; }  /* endpoint buffers */
    switch (a) {
    case X_CPUCS: {
        uint8_t nv = (v & 0x1E) | (m->x[a] & 0x01);
        if (nv != m->x[a]) {
            m->x[a] = nv;
            fx2_event *e = ev_push(m, EV_CPUCS);
            if (e) { e->a = nv; e->q = m->pclk; }
        }
        return;
    }
    case X_IFCONFIG: { m->x[a] = v; fx2_event *e = ev_push(m, EV_IFCONFIG); if (e) e->a = v; return; }
    case X_FIFORESET: {
        m->x[a] = v;
        if (v & 0x80) m->fifo_naked = 1; else m->fifo_naked = 0;
        if ((v & 0x0F) == 2) m->fifo_pending = 0;
        if ((v & 0x0F) == 2 && ep2_out(m)) {
            /* EP2 OUT reset: every buffer empty and the CPU's, none armed (with
             * REVCTL.DYN_OUT=1 the firmware arms them with OUTPKTEND SKIP) */
            m->ep2out_cpu = 0; m->ep2out_armed = 0; m->ep2out_idle = ep2_nbuf(m);
        }
        fx2_event *e = ev_push(m, EV_FIFORESET); if (e) e->a = v;
        return;
    }
    case X_OUTPKTEND: {
        m->x[a] = v;
        if ((v & 0x0F) == 2 && (v & 0x80) && ep2_out(m)) { ep2out_skip(m); attn(m, A_EP2OUT, a); }
        return;
    }
    case X_INPKTEND: {
        fx2_event *e = ev_push(m, EV_INPKTEND); if (e) e->a = v;
        if ((v & 0x0F) == 2) {
            if (!(v & 0x80) && m->fifo_pending) {
                fx2_event *p = ev_push(m, EV_PIXPKT); if (p) { p->a = 1; p->b = m->fifo_pending; }
            }
            m->fifo_pending = 0;
        }
        return;
    }
    case X_USBIRQ: case X_EPIRQ: case 0xE659: case 0xE65B: case 0xE651: case 0xE653: case 0xE655:
    case 0xE657: case 0xE661: case 0xE663: {
        int before = int2_req(m);
        m->x[a] &= ~v;
        (void)before;
        if ((a == X_USBIRQ || a == X_EPIRQ) && int2_req(m)) SFR(S_EXIF) |= 0x10;
        return;
    }
    case X_USBIE: case X_EPIE: {
        int before = int2_req(m);
        m->x[a] = v;
        if (!before && int2_req(m)) SFR(S_EXIF) |= 0x10;
        return;
    }
    case X_I2CS: i2cs_write(m, v); return;
    case X_I2DAT: i2dat_write(m, v); return;
    case X_XAUTODAT1: xwrite(m, aptr(m, 1), v); aptr_inc(m, 1); return;
    case X_XAUTODAT2: xwrite(m, aptr(m, 2), v); aptr_inc(m, 2); return;
    case X_EP0BCL: m->x[a] = v; attn(m, A_EP0BCL, a); return;
    case X_EP0CS:
        if (v & 0x01) m->x[a] |= 0x01; else m->x[a] &= ~0x01;
        if (v & 0x80) { m->x[a] &= ~0x80; attn(m, A_EP0CS, a); m->attn_reason |= 0x100; }
        if (v & 0x01) attn(m, A_EP0CS, a);
        return;
    case X_EP1OUTBC: m->x[a] = v; m->ep1out_armed = 1; attn(m, A_EP1OUTBC, a); return;
    case X_EP1INBC: m->x[a] = v; m->ep1in_armed = 1; attn(m, A_EP1INBC, a); return;
    case X_EP1OUTCS: case X_EP1INCS: case X_EP2CS: m->x[a] = (m->x[a] & ~1) | (v & 1); return;
    case X_EP2BCL: {
        m->x[a] = v;
        if (ep2_out(m)) {
            /* OUT: SKIP (bit 7) gives the CPU's current buffer back to the host. With AUTOOUT=0
             * a write with SKIP=0 would commit it to the slave FIFO instead (TRM 8.6.2.3); the
             * model does not tell the two apart, so firmware under test should write SKIP. */
            ep2out_skip(m);
            attn(m, A_EP2OUT, a);
            return;
        }
        uint32_t n = ((m->x[X_EP2BCH] & 7) << 8) | v;
        fx2_event *e = ev_push(m, EV_EP2PKT);
        if (e) { e->a = n; for (int i = 0; i < 16; i++) e->data[i] = m->x[0xF000 + i]; }
        return;
    }
    case X_EP6BCL:
        /* EP6 as a CPU-committed IN endpoint (AUTOIN=0): the host takes each packet at once,
         * so EP6 never reads full. Python copies the packet from EP6FIFOBUF (0xF800). */
        m->x[a] = v;
        if ((m->x[X_EP6CFG] & 0xC0) == 0xC0) attn(m, A_EP6IN, a);
        return;
    case X_SUDPTRL: m->x[a] = v & 0xFE; attn(m, A_SUDPTR, a); return;   /* bit 0 reads 0: word-aligned only (TRM 15) */
    case X_USBCS: m->x[a] = (m->x[a] & 0x80) | (v & 0x0F); attn(m, A_USBCS, a); return;
    case X_USBFRAMEH: case X_USBFRAMEL: case X_MICROFRAME: case X_INT2IVEC: case X_INT4IVEC: case X_REVID: return;
    case 0xE682: {
        /* WAKEUPCS: WU2 and WU (bits 7-6) are cleared by writing 1; bit 3 reads 0 */
        m->x[a] = (m->x[a] & 0xC0 & ~v) | (v & 0x37);
        fx2_event *e = ev_push(m, EV_XREG);
        if (e) { e->a = a; e->b = v; }
        return;
    }
    case 0xE681: {
        /* SUSPEND: any write lets PCON.0 stop the oscillator (TRM 6.2.1) */
        m->susp_reg = 1;
        fx2_event *e = ev_push(m, EV_XREG);
        if (e) { e->a = a; e->b = v; }
        return;
    }
    default: {
        m->x[a] = v;
        fx2_event *e = ev_push(m, EV_XREG);
        if (e) { e->a = a; e->b = v; }
        return;
    }
    }
}

/* direct addressing */
static inline uint8_t rd(fx2_t *m, uint8_t a) { return a < 0x80 ? m->iram[a] : sfr_read(m, a); }
static inline void wr(fx2_t *m, uint8_t a, uint8_t v) { if (a < 0x80) m->iram[a] = v; else sfr_write(m, a, v); }
/* read for read-modify-write: ports read the latch */
static inline uint8_t rd_rmw(fx2_t *m, uint8_t a) {
    if (a == S_IOA || a == S_IOB || a == S_IOC || a == S_IOD || a == S_IOE) return SFR(a);
    return rd(m, a);
}

static inline int getbit(fx2_t *m, uint8_t b) {
    uint8_t a = b < 0x80 ? 0x20 + (b >> 3) : (b & 0xF8);
    return (rd(m, a) >> (b & 7)) & 1;
}
static inline void setbit(fx2_t *m, uint8_t b, int val) {
    uint8_t a = b < 0x80 ? 0x20 + (b >> 3) : (b & 0xF8);
    uint8_t v = rd_rmw(m, a);
    if (val) v |= 1 << (b & 7); else v &= ~(1 << (b & 7));
    wr(m, a, v);
}

#define ACC SFR(S_ACC)
#define PSWR SFR(S_PSW)
static inline int CY(fx2_t *m) { return PSWR >> 7; }
static inline void SETCY(fx2_t *m, int c) { PSWR = (PSWR & 0x7F) | (c ? 0x80 : 0); }
static inline uint8_t *Rp(fx2_t *m, int n) { return &m->iram[(PSWR & 0x18) + n]; }

static inline void push(fx2_t *m, uint8_t v) { SFR(S_SP)++; m->iram[SFR(S_SP)] = v; }
static inline uint8_t pop(fx2_t *m) { uint8_t v = m->iram[SFR(S_SP)]; SFR(S_SP)--; return v; }

static void do_add(fx2_t *m, uint8_t b, int c) {
    uint8_t a = ACC; unsigned r = a + b + c;
    int ac = ((a & 15) + (b & 15) + c) > 15;
    int ov = ((a ^ r) & (b ^ r) & 0x80) != 0;
    PSWR = (PSWR & 0x3B) | (r > 255 ? 0x80 : 0) | (ac ? 0x40 : 0) | (ov ? 0x04 : 0);
    ACC = r;
}
static void do_subb(fx2_t *m, uint8_t b) {
    uint8_t a = ACC; int c = CY(m); int r = a - b - c;
    int ac = ((a & 15) - (b & 15) - c) < 0;
    int ov = ((a ^ b) & (a ^ (uint8_t)r) & 0x80) != 0;
    PSWR = (PSWR & 0x3B) | (r < 0 ? 0x80 : 0) | (ac ? 0x40 : 0) | (ov ? 0x04 : 0);
    ACC = (uint8_t)r;
}

/* ---- interrupt dispatch ---- */
static void vector(fx2_t *m, uint16_t addr, int prio) {
    push(m, m->pc & 0xFF); push(m, m->pc >> 8);
    m->pc = addr;
    if (m->isr_level < 4) m->isr_prio[m->isr_level] = prio;
    m->isr_level++;
    m->idle = 0;
}

static int check_irq(fx2_t *m) {
    if (!(SFR(S_IE) & 0x80)) return 0;
    int cur = m->isr_level ? m->isr_prio[m->isr_level > 4 ? 3 : m->isr_level - 1] : -1;
    uint8_t tcon = SFR(S_TCON), ie = SFR(S_IE), ip = SFR(S_IP), eie = SFR(S_EIE), eip = SFR(S_EIP);
    uint8_t exif = SFR(S_EXIF), eicon = SFR(S_EICON);
    struct { int req; uint16_t vec; int prio; int clr; } src[13] = {
        { (eicon & 0x10) && (eicon & 0x20), 0x33, 1, 0 },
        { (tcon & 0x02) && (ie & 0x01), 0x03, ip & 1, 1 },
        { (tcon & 0x20) && (ie & 0x02), 0x0B, (ip >> 1) & 1, 2 },
        { (tcon & 0x08) && (ie & 0x04), 0x13, (ip >> 2) & 1, 3 },
        { (tcon & 0x80) && (ie & 0x08), 0x1B, (ip >> 3) & 1, 4 },
        { (SFR(S_SCON0) & 3) && (ie & 0x10), 0x23, (ip >> 4) & 1, 0 },
        { (SFR(S_T2CON) & 0xC0) && (ie & 0x20), 0x2B, (ip >> 5) & 1, 0 },
        { (SFR(S_SCON1) & 3) && (ie & 0x40), 0x3B, (ip >> 6) & 1, 0 },
        { (exif & 0x10) && (eie & 0x01), 0x43, eip & 1, 0 },
        { (exif & 0x20) && (eie & 0x02), 0x4B, (eip >> 1) & 1, 0 },
        { (exif & 0x40) && (eie & 0x04), 0x53, (eip >> 2) & 1, 0 },
        { (exif & 0x80) && (eie & 0x08), 0x5B, (eip >> 3) & 1, 0 },
        { (eicon & 0x08) && (eie & 0x10), 0x63, (eip >> 4) & 1, 0 },
    };
    for (int pass = 1; pass >= 0; pass--) {
        if (pass <= cur) break;
        for (int i = 0; i < 13; i++) {
            if (src[i].req && src[i].prio == pass) {
                switch (src[i].clr) {
                case 1: if (tcon & 0x01) SFR(S_TCON) &= ~0x02; break;
                case 2: SFR(S_TCON) &= ~0x20; break;
                case 3: if (tcon & 0x04) SFR(S_TCON) &= ~0x08; break;
                case 4: SFR(S_TCON) &= ~0x80; break;
                }
                vector(m, src[i].vec, pass);
                return 1;
            }
        }
    }
    return 0;
}

/* ---- timers ---- */
static void timer_tick(fx2_t *m, int n) {
    uint8_t tmod = SFR(S_TMOD), tcon = SFR(S_TCON), ck = SFR(S_CKCON);
    /* timer 0 */
    if (tcon & 0x10) {
        int gate = tmod & 0x08;
        int pin = (m->x[X_PORTACFG] & 1) ? (port_value(m, 0) & 1) : 1;
        if (!gate || pin) {
            m->t0acc += n * ((ck & 0x08) ? 3 : 1);
            uint32_t cnt = m->t0acc / 3; m->t0acc %= 3;
            int mode = tmod & 3;
            while (cnt) {
                if (mode == 1) {
                    uint32_t v = (SFR(S_TH0) << 8) | SFR(S_TL0);
                    uint32_t room = 0x10000 - v;
                    if (cnt < room) { v += cnt; cnt = 0; SFR(S_TH0) = v >> 8; SFR(S_TL0) = v; }
                    else { cnt -= room; SFR(S_TH0) = 0; SFR(S_TL0) = 0; SFR(S_TCON) |= 0x20; }
                } else if (mode == 2) {
                    uint32_t v = SFR(S_TL0); uint32_t room = 0x100 - v;
                    if (cnt < room) { SFR(S_TL0) = v + cnt; cnt = 0; }
                    else { cnt -= room; SFR(S_TL0) = SFR(S_TH0); SFR(S_TCON) |= 0x20; }
                } else if (mode == 0) {
                    uint32_t v = (SFR(S_TH0) << 5) | (SFR(S_TL0) & 31); uint32_t room = 0x2000 - v;
                    if (cnt < room) { v += cnt; cnt = 0; SFR(S_TH0) = v >> 5; SFR(S_TL0) = (SFR(S_TL0) & 0xE0) | (v & 31); }
                    else { cnt -= room; SFR(S_TH0) = 0; SFR(S_TL0) &= 0xE0; SFR(S_TCON) |= 0x20; }
                } else {
                    uint32_t v = SFR(S_TL0); uint32_t room = 0x100 - v;
                    if (cnt < room) { SFR(S_TL0) = v + cnt; cnt = 0; }
                    else { cnt -= room; SFR(S_TL0) = 0; SFR(S_TCON) |= 0x20; }
                }
            }
        }
    }
    /* timer 1 (modes 0-2) */
    if ((tcon & 0x40) && (tmod & 0x30) != 0x30) {
        m->t1acc += n * ((ck & 0x10) ? 3 : 1);
        uint32_t cnt = m->t1acc / 3; m->t1acc %= 3;
        int mode = (tmod >> 4) & 3;
        while (cnt) {
            if (mode == 2) {
                uint32_t v = SFR(S_TL1); uint32_t room = 0x100 - v;
                if (cnt < room) { SFR(S_TL1) = v + cnt; cnt = 0; }
                else { cnt -= room; SFR(S_TL1) = SFR(S_TH1); SFR(S_TCON) |= 0x80; }
            } else {
                uint32_t v = (SFR(S_TH1) << 8) | SFR(S_TL1); uint32_t room = 0x10000 - v;
                if (cnt < room) { v += cnt; cnt = 0; SFR(S_TH1) = v >> 8; SFR(S_TL1) = v; }
                else { cnt -= room; SFR(S_TH1) = 0; SFR(S_TL1) = 0; SFR(S_TCON) |= 0x80; }
            }
        }
    }
    /* timer 2: 16-bit auto-reload */
    if (SFR(S_T2CON) & 0x04) {
        m->t2acc += n * ((ck & 0x20) ? 3 : 1);
        uint32_t cnt = m->t2acc / 3; m->t2acc %= 3;
        while (cnt) {
            uint32_t v = (SFR(S_TH2) << 8) | SFR(S_TL2); uint32_t room = 0x10000 - v;
            if (cnt < room) { v += cnt; cnt = 0; SFR(S_TH2) = v >> 8; SFR(S_TL2) = v; }
            else { cnt -= room; SFR(S_TH2) = SFR(S_RCAP2H); SFR(S_TL2) = SFR(S_RCAP2L); SFR(S_T2CON) |= 0x80; }
        }
    }
}

static void periph(fx2_t *m, int n) {
    int mhz = cpu_mhz(m);
    m->cycles += n;
    m->wall += (uint64_t)n * 4 * (48 / mhz);
    if (clkoe(m)) {
        m->pclk += 4 * n;
    }
    if (m->s_active || (m->s_streaming && !m->s_reset)) sensor_advance(m);
    timer_tick(m, n);
    if (m->i2c_done_pending && m->wall >= m->i2c_busy_until) {
        m->i2c_done_pending = 0;
        m->x[X_I2CS] |= 0x01;
        SFR(S_EXIF) |= 0x20;
    }
    if (m->connected && !m->suspended && m->wall >= m->next_sof) {
        m->next_sof += m->high_speed ? WALL_HZ / 8000 : WALL_HZ / 1000;
        if (m->next_sof <= m->wall) m->next_sof = m->wall + 1;
        if (m->x[X_USBIE] & 0x02) fx2_set_irq(m, X_USBIRQ, 0x02);
        else m->x[X_USBIRQ] |= 0x02;
    }
}

/* ---- one instruction ---- */
static void step(fx2_t *m) {
    if (m->osc_off) { m->wall += 4 * (48 / cpu_mhz(m)); return; }   /* only time passes */
    if (m->cpu_reset) { periph(m, 1); return; }
    if (m->idle) { periph(m, 1); if (!m->block_irq) check_irq(m); m->block_irq = 0; return; }
    uint16_t pc = m->pc;
    m->cov[pc >> 3] |= 1 << (pc & 7);
    uint8_t *x = m->x;
    uint8_t op = x[pc], g1 = x[(uint16_t)(pc + 1)], g2 = x[(uint16_t)(pc + 2)];
    int ncyc = cyc_tab[op];
    int L = len_tab[op];
    uint16_t npc = pc + L;
#define REL(b) ((uint16_t)(npc + (int8_t)(b)))
    int lo = op & 15, hi = op >> 4;
    uint8_t v;
    if (lo == 1) {
        uint16_t t = (npc & 0xF800) | ((op >> 5) << 8) | g1;
        if (hi & 1) { push(m, npc & 0xFF); push(m, npc >> 8); }
        npc = t;
        goto done;
    }
    switch (op) {
    case 0x00: break;
    case 0x02:
        if (pc == 0x0043 && (m->x[X_INTSETUP] & 0x08)) npc = (g1 << 8) | int2_vec(m);
        else if (pc == 0x0053 && (m->x[X_INTSETUP] & 0x01)) npc = (g1 << 8) | 0x80;
        else npc = (g1 << 8) | g2;
        break;
    case 0x12: push(m, npc & 0xFF); push(m, npc >> 8); npc = (g1 << 8) | g2; break;
    case 0x22: { uint8_t h = pop(m), l = pop(m); npc = (h << 8) | l; break; }
    case 0x32: { uint8_t h = pop(m), l = pop(m); npc = (h << 8) | l; if (m->isr_level) m->isr_level--; m->block_irq = 1; break; }
    case 0x03: ACC = (ACC >> 1) | (ACC << 7); break;
    case 0x13: { int c = CY(m); SETCY(m, ACC & 1); ACC = (ACC >> 1) | (c << 7); break; }
    case 0x23: ACC = (ACC << 1) | (ACC >> 7); break;
    case 0x33: { int c = CY(m); SETCY(m, ACC >> 7); ACC = (ACC << 1) | c; break; }
    case 0x04: ACC++; break;
    case 0x14: ACC--; break;
    case 0x05: wr(m, g1, rd_rmw(m, g1) + 1); break;
    case 0x15: wr(m, g1, rd_rmw(m, g1) - 1); break;
    case 0x06: case 0x07: m->iram[*Rp(m, op & 1)]++; break;
    case 0x16: case 0x17: m->iram[*Rp(m, op & 1)]--; break;
    case 0x10: if (getbit(m, g1)) { setbit(m, g1, 0); npc = REL(g2); } break;
    case 0x20: if (getbit(m, g1)) npc = REL(g2); break;
    case 0x30: if (!getbit(m, g1)) npc = REL(g2); break;
    case 0x40: if (CY(m)) npc = REL(g1); break;
    case 0x50: if (!CY(m)) npc = REL(g1); break;
    case 0x60: if (ACC == 0) npc = REL(g1); break;
    case 0x70: if (ACC != 0) npc = REL(g1); break;
    case 0x80: npc = REL(g1); break;
    case 0x72: SETCY(m, CY(m) | getbit(m, g1)); break;
    case 0x82: SETCY(m, CY(m) & getbit(m, g1)); break;
    case 0xA0: SETCY(m, CY(m) | !getbit(m, g1)); break;
    case 0xB0: SETCY(m, CY(m) & !getbit(m, g1)); break;
    case 0x73: npc = ACC + dptr(m); break;
    case 0x83: ACC = x[(uint16_t)(npc + ACC)]; break;
    case 0x93: ACC = x[(uint16_t)(dptr(m) + ACC)]; break;
    case 0x84: {
        uint8_t a = ACC, b = SFR(S_B);
        PSWR &= 0x7B;
        if (b == 0) PSWR |= 0x04; else { ACC = a / b; SFR(S_B) = a % b; }
        break;
    }
    case 0xA4: { unsigned r = ACC * SFR(S_B); ACC = r; SFR(S_B) = r >> 8; PSWR = (PSWR & 0x7B) | (r > 255 ? 0x04 : 0); break; }
    case 0x74: ACC = g1; break;
    case 0x75: wr(m, g1, g2); break;
    case 0x76: case 0x77: m->iram[*Rp(m, op & 1)] = g1; break;
    case 0x85: wr(m, g2, rd(m, g1)); break;
    case 0x86: case 0x87: wr(m, g1, m->iram[*Rp(m, op & 1)]); break;
    case 0x90: set_dptr(m, (g1 << 8) | g2); break;
    case 0x92: setbit(m, g1, CY(m)); break;
    case 0xA2: SETCY(m, getbit(m, g1)); break;
    case 0xA3: set_dptr(m, dptr(m) + 1); break;
    case 0xA5: m->bad_opcode = 1; m->halted = 1; attn(m, A_HALT, pc); break;
    case 0xA6: case 0xA7: m->iram[*Rp(m, op & 1)] = rd(m, g1); break;
    case 0xB2: setbit(m, g1, !getbit(m, g1)); break;
    case 0xB3: SETCY(m, !CY(m)); break;
    case 0xC3: SETCY(m, 0); break;
    case 0xD3: SETCY(m, 1); break;
    case 0xC2: setbit(m, g1, 0); break;
    case 0xD2: setbit(m, g1, 1); break;
    case 0xC0: push(m, rd(m, g1)); break;
    case 0xD0: wr(m, g1, pop(m)); break;
    case 0xC4: ACC = (ACC << 4) | (ACC >> 4); break;
    case 0xC5: { uint8_t a = ACC; ACC = rd(m, g1); wr(m, g1, a); break; }
    case 0xC6: case 0xC7: { uint8_t r = *Rp(m, op & 1), a = ACC; ACC = m->iram[r]; m->iram[r] = a; break; }
    case 0xD4: {
        unsigned a = ACC; int c = CY(m);
        if ((a & 15) > 9 || (PSWR & 0x40)) a += 6;
        if (a > 255) c = 1;
        if (((a >> 4) & 0x1F) > 9 || c) a += 0x60;
        if (a > 255) c = 1;
        ACC = a; SETCY(m, c); break;
    }
    case 0xD5: v = rd_rmw(m, g1) - 1; wr(m, g1, v); if (v) npc = REL(g2); break;
    case 0xD6: case 0xD7: { uint8_t r = *Rp(m, op & 1), mm = m->iram[r], a = ACC;
        ACC = (a & 0xF0) | (mm & 15); m->iram[r] = (mm & 0xF0) | (a & 15); break; }
    case 0xE0: ACC = xread(m, dptr(m)); break;
    case 0xE2: case 0xE3: ACC = xread(m, (SFR(S_MPAGE) << 8) | *Rp(m, op & 1)); break;
    case 0xE4: ACC = 0; break;
    case 0xE5: ACC = rd(m, g1); break;
    case 0xE6: case 0xE7: ACC = m->iram[*Rp(m, op & 1)]; break;
    case 0xF0: xwrite(m, dptr(m), ACC); break;
    case 0xF2: case 0xF3: xwrite(m, (SFR(S_MPAGE) << 8) | *Rp(m, op & 1), ACC); break;
    case 0xF4: ACC = ~ACC; break;
    case 0xF5: wr(m, g1, ACC); break;
    case 0xF6: case 0xF7: m->iram[*Rp(m, op & 1)] = ACC; break;
    default:
        if (op >= 0x08 && op <= 0x0F) { (*Rp(m, op - 8))++; break; }
        if (op >= 0x18 && op <= 0x1F) { (*Rp(m, op - 0x18))--; break; }
        if ((hi == 2 || hi == 3 || hi == 9) && lo >= 4) {
            uint8_t b;
            if (lo == 4) b = g1; else if (lo == 5) b = rd(m, g1);
            else if (lo < 8) b = m->iram[*Rp(m, lo & 1)]; else b = *Rp(m, lo - 8);
            if (hi == 9) do_subb(m, b); else do_add(m, b, hi == 3 ? CY(m) : 0);
            break;
        }
        if ((hi == 4 || hi == 5 || hi == 6) && lo >= 2) {
            uint8_t a, b;
            if (lo == 2) { a = rd_rmw(m, g1); b = ACC; }
            else if (lo == 3) { a = rd_rmw(m, g1); b = g2; }
            else {
                a = ACC;
                if (lo == 4) b = g1; else if (lo == 5) b = rd(m, g1);
                else if (lo < 8) b = m->iram[*Rp(m, lo & 1)]; else b = *Rp(m, lo - 8);
            }
            uint8_t r = hi == 4 ? (a | b) : hi == 5 ? (a & b) : (a ^ b);
            if (lo == 2 || lo == 3) wr(m, g1, r); else ACC = r;
            break;
        }
        if (op >= 0x78 && op <= 0x7F) { *Rp(m, op - 0x78) = g1; break; }
        if (op >= 0x88 && op <= 0x8F) { wr(m, g1, *Rp(m, op - 0x88)); break; }
        if (op >= 0xA8 && op <= 0xAF) { *Rp(m, op - 0xA8) = rd(m, g1); break; }
        if (op >= 0xB4 && op <= 0xBF) {
            uint8_t a, b;
            if (op == 0xB4) { a = ACC; b = g1; }
            else if (op == 0xB5) { a = ACC; b = rd(m, g1); }
            else if (op < 0xB8) { a = m->iram[*Rp(m, op & 1)]; b = g1; }
            else { a = *Rp(m, op - 0xB8); b = g1; }
            SETCY(m, a < b); if (a != b) npc = REL(g2);
            break;
        }
        if (op >= 0xC8 && op <= 0xCF) { uint8_t a = ACC; ACC = *Rp(m, op - 0xC8); *Rp(m, op - 0xC8) = a; break; }
        if (op >= 0xD8 && op <= 0xDF) { uint8_t *r = Rp(m, op - 0xD8); (*r)--; if (*r) npc = REL(g1); break; }
        if (op >= 0xE8 && op <= 0xEF) { ACC = *Rp(m, op - 0xE8); break; }
        if (op >= 0xF8) { *Rp(m, op - 0xF8) = ACC; break; }
        m->bad_opcode = 1; m->halted = 1; attn(m, A_HALT, pc);
        break;
    }
done:
    if (op == 0xE0 || op == 0xE2 || op == 0xE3 || op == 0xF0 || op == 0xF2 || op == 0xF3)
        ncyc = 1 + (SFR(S_CKCON) & 7) + 1;   /* MOVX: 2 cycles plus stretch (MD2:0) - 1 */
    m->pc = npc;
    periph(m, ncyc);
    if (m->block_irq) m->block_irq = 0;
    else check_irq(m);
}

/* ---- API ---- */
fx2_t *fx2_new(void) {
    if (!tabs_ready) build_tabs();
    fx2_t *m = calloc(1, sizeof *m);
    return m;
}
void fx2_free(fx2_t *m) { free(m); }

void fx2_reset(fx2_t *m) {
    memset(m->iram, 0, sizeof m->iram);
    memset(m->sfr, 0, sizeof m->sfr);
    SFR(S_SP) = 0x07;
    SFR(S_IOA) = SFR(S_IOB) = SFR(S_IOC) = SFR(S_IOD) = SFR(S_IOE) = 0xFF;
    SFR(S_CKCON) = 0x01;
    SFR(S_MPAGE) = 0x00;
    SFR(S_APTRSETUP) = 0x06;       /* both autopointers increment, APTREN=0 (TRM register summary) */
    memset(&m->x[0xE600], 0, 0x200);
    m->x[X_CPUCS] = 0x02;          /* 12 MHz, CLKOUT enabled */
    m->x[X_IFCONFIG] = 0x80;
    m->x[X_EP2CFG] = 0xA2; m->x[0xE613] = 0xA0; m->x[0xE614] = 0xE2; m->x[0xE615] = 0xE0;
    m->x[X_EP1OUTCFG] = 0xA0; m->x[X_EP1INCFG] = 0xA0;
    m->x[X_EP2FIFOCFG] = 0x05; m->x[0xE619] = 0x05; m->x[0xE61A] = 0x05; m->x[0xE61B] = 0x05;
    m->x[X_EP2AUTOINLENH] = 0x02; m->x[X_EP2AUTOINLENL] = 0x00;
    m->x[0xE622] = 0x02; m->x[0xE624] = 0x02; m->x[0xE626] = 0x02;
    m->x[X_SUDPTRCTL] = 0x01;
    m->x[X_USBCS] = 0x00;
    m->x[X_EP0CS] = 0x80;
    m->pc = 0; m->isr_level = 0; m->block_irq = 0; m->idle = 0;
    m->susp_reg = 0; m->osc_off = 0;
    m->x[0xE682] = 0x05;           /* WAKEUPCS: DPEN, WUEN (TRM 6.3.1) */
    m->attn = 0; m->attn_reason = 0; m->halted = 0; m->bad_opcode = 0; m->cpu_reset = 0;
    for (int i = 0; i < 5; i++) { m->pins_in[i] = 0xFF; m->last_port_out[i] = 0; m->last_oe[i] = 0; }
    m->pins_in[0] &= ~1;           /* PA0 = FRAME_VALID, low while idle */
    m->i2c_state = 0; m->i2c_done_pending = 0; m->i2c_busy_until = 0;
    m->ep0_busy = 0; m->ep1in_armed = 0; m->ep1out_armed = 0;
    m->fifo_pending = 0; m->fifo_naked = 0;
    m->s_active = 0; m->s_fv = 0;
}

/* Run until max_cycles have elapsed, wall time reaches until_wall, or something
 * needs Python's attention. Returns the attention mask (0 if none). */
uint32_t fx2_run(fx2_t *m, uint64_t max_cycles, uint64_t until_wall) {
    uint64_t stop = m->cycles + max_cycles;
    m->attn = 0; m->attn_reason = 0;
    while (m->cycles < stop && m->wall < until_wall && !m->halted) {
        step(m);
        if (m->attn) break;
    }
    return m->attn_reason;
}

/* accessors for ctypes */
uint8_t *fx2_xmem(fx2_t *m) { return m->x; }
uint8_t *fx2_iram(fx2_t *m) { return m->iram; }
uint8_t *fx2_sfrmem(fx2_t *m) { return m->sfr; }
uint8_t *fx2_cov(fx2_t *m) { return m->cov; }
uint64_t fx2_wall(fx2_t *m) { return m->wall; }
uint64_t fx2_cycles(fx2_t *m) { return m->cycles; }
uint64_t fx2_pclk(fx2_t *m) { return m->pclk; }
uint64_t fx2_osc_off_wall(fx2_t *m) { return m->osc_off_wall; }
int fx2_pc(fx2_t *m) { return m->pc; }
void fx2_set_pc(fx2_t *m, int pc) { m->pc = pc; }
int fx2_halted(fx2_t *m) { return m->halted; }
int fx2_get(fx2_t *m, int what) {
    switch (what) {
    case 0: return m->ep0_busy;
    case 1: return m->ep1in_armed;
    case 2: return m->ep1out_armed;
    case 3: return m->connected;
    case 4: return m->high_speed;
    case 5: return m->s_fv;
    case 6: return m->isr_level;
    case 7: return m->fifo_pending;
    case 8: return m->s_frame;
    case 9: return m->idle;
    case 10: return m->suspended;
    case 11: return cpu_mhz(m);
    case 12: return m->attn_addr;
    case 13: return m->cpu_reset;
    case 14: return m->osc_off;
    case 20: return m->ep2out_model;
    case 21: return m->ep2out_cpu;
    case 22: return m->ep2out_armed;
    case 23: return m->ep2out_bad_skips;
    case 24: return m->ep2out_idle;
    }
    return -1;
}
void fx2_setv(fx2_t *m, int what, int v) {
    switch (what) {
    case 0: m->ep0_busy = v; break;
    case 1: m->ep1in_armed = v; break;
    case 2: m->ep1out_armed = v; break;
    case 3: m->connected = v; if (v) m->next_sof = m->wall; break;
    case 4: m->high_speed = v; break;
    case 10:
        m->suspended = v;
        /* with the CPU in reset the FX2 stops its oscillator by itself (TRM 6.2) */
        if (v && m->cpu_reset) { m->osc_off = 1; m->osc_off_wall = m->wall; }
        if (!v && m->cpu_reset) m->osc_off = 0;
        break;
    case 13: m->halted = v; break;
    case 14:
        /* Host write of CPUCS.0 (TRM 7.4): entering reset freezes the CPU; I/O ports,
         * endpoints, RENUM and the address are kept. Leaving reset starts at 0. */
        if (m->cpu_reset && !v) { m->pc = 0; SFR(S_SP) = 0x07; SFR(S_IE) = 0; m->isr_level = 0; m->idle = 0; }
        m->cpu_reset = v; break;
    case 20:
        /* turn the EP2 OUT model on in its power-on state: every buffer is the CPU's */
        m->ep2out_model = v; m->ep2out_cpu = v ? ep2_nbuf(m) : 0; m->ep2out_armed = 0;
        m->ep2out_idle = 0; break;
    case 21: m->ep2out_cpu = v; break;
    case 22: m->ep2out_armed = v; break;
    }
}
void fx2_irq(fx2_t *m, int reg, int bits) { fx2_set_irq(m, reg, bits); }
/* Bus activity resumes: the oscillator restarts and the wakeup interrupt is requested (TRM 6.3.1). */
void fx2_resume_irq(fx2_t *m) { m->osc_off = 0; m->susp_reg = 0; SFR(S_EICON) |= 0x10; m->idle = 0; }

void fx2_sensor(fx2_t *m, uint32_t fll, uint32_t llp, uint32_t cit, uint32_t rows, uint32_t cols, int streaming, int reset) {
    m->s_fll = fll; m->s_llp = llp; m->s_cit = cit; m->s_rows = rows; m->s_cols = cols;
    int was_reset = m->s_reset;
    m->s_streaming = streaming; m->s_reset = reset;
    if (reset && !was_reset && m->s_active) {
        m->s_active = 0; m->s_fv = 0; m->pins_in[0] &= ~1;
    }
}

void fx2_callbacks(fx2_t *m, i2c_start_cb s, i2c_write_cb w, i2c_read_cb r, i2c_stop_cb p, pin_cb pin) {
    m->i2c_start = s; m->i2c_write = w; m->i2c_read = r; m->i2c_stop = p; m->on_pin = pin;
}

int fx2_events(fx2_t *m, fx2_event *out, int max) {
    int n = 0;
    while (n < max && m->ev_tail != m->ev_head) {
        out[n++] = m->ev[m->ev_tail];
        m->ev_tail = (m->ev_tail + 1) % EVQ;
    }
    return n;
}
uint32_t fx2_events_lost(fx2_t *m) { return m->ev_lost; }
int fx2_event_size(void) { return sizeof(fx2_event); }
