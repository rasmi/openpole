; OpenPole MIDI starter: a C2-boot program for the PoleMaster's FX2LP boot EEPROM.
;
; At power-on the FX2 copies this from the EEPROM into RAM and runs it (TRM 3.4.3). It
; enumerates as a class-compliant USB MIDI device (one MIDI destination) that keeps QHY's
; USB ID, 1618:0940. An app sends a firmware image as MIDI pitch-bend messages on
; channel 1, one byte per message (data 1 = bits 0-6, data 2 = bit 7), and the starter
; writes the bytes to RAM from 0x0000 up, keeping two running sums of them (s1 += byte,
; s2 += s1, both mod 256). Then the app sends one pitch bend on channel 16 that carries
; s2 the same way: if it matches, the starter starts the firmware at 0x0000; if not, it
; ignores it, and the camera has to be unplugged before another try. Every other MIDI
; event is ignored: macOS sends an empty SysEx (F0 F7) to every new MIDI device, and
; other apps may send clock or other messages. The FX2's own firmware-load request
; (0xA0) still works while this runs, so hosts that load firmware that way are
; unaffected.
;
; mkc2.py turns the assembled file into the EEPROM image:
;   header   C2, the camera's VID/PID/DID, configuration byte          EEPROM 0x00-0x07
;   record 1 RAM 0x3E00-: 'stall' (4 bytes), 'kept' (24 bytes), the rest  EEPROM 0x08-
;            'kept' lands on EEPROM 0x10-0x27, where mkc2.py puts back the camera's own
;            model, sub-model and GUID, so they stay where QHY's firmware and OpenPole
;            read them.
;   record 2 RAM 0x0000: ljmp start
;   end      80 01 E6 00 00 (CPUCS = 0: run)
; The whole image must fit the 256-byte EEPROM: change a byte here and check mkc2.py's
; size report. Descriptors must stay word-aligned for the Setup Data Pointer.
;
; Registers: r0 points into page 0xE6 (MPAGE = 0xE6) for MOVX @R0; r7 is the descriptor's
; low address; r4 counts MIDI events; r5 and r6 are s1 and s2; r2 and r3 are scratch.
; AUTOPTR1 reads the EP2 buffer, AUTOPTR2 (0x0000 after reset) writes the firmware.
; Nothing else is assumed about RAM.
;
; Standard requests: GET_DESCRIPTOR for the device and configuration descriptors is
; answered, every other device-to-host request is stalled (there is no room for
; GET_STATUS; macOS sends none), and every host-to-device request is acknowledged.
;
; PARK = 1 (make starter-park, for trying from RAM only for now) adds: when the bus goes
; quiet (USB suspend, which is also what a pulled cable looks like) after high-speed
; enumeration, hand USB back to the chip's own device (RENUM = 0) and stop. A short unplug
; does not reset the FX2 and scrambles its RAM (hw/INCIDENT-2026-12-09.md); with RENUM = 0
; the chip's hardware answers the next enumeration, as on a stock camera. A suspend seen
; before high-speed enumeration (the bus is idle at power-on until the host resets it) is
; cleared and otherwise ignored, so a stale one cannot park the starter later.
PARK = 0                                ; the Makefile's starter-park rule makes this 1
;
; PARKSOF = 1 (make starter-parksof, RAM only) parks sooner: the host sends a SOF every
; 125 us at high speed, so when about 400 us pass without one after the host has
; configured the device (its first host-to-device request), the cable has gone, the host
; has suspended the bus, or it is resetting it. A short unplug with PARK = 1 still came
; back stuck (2026-12-10): the camera's power may not last the 3 ms that SUSP takes.
; Timer 0 (mode 0 after reset: TH0 counts every 32 us at 12 MHz) is started by the first
; host-to-device request and TH0 is cleared at every SOF. A host that resets a configured
; device, or a full-speed host (a SOF every 1 ms), also parks it.
PARKSOF = 0                             ; the Makefile's starter-parksof rule makes this 1
;
; PARKVEC = 1 (make starter-parkvec, RAM only): once running, point the reset vector at
; 0x0000 at a routine that clears RENUM and loops. If the CPU restarts at 0x0000 after a
; short unplug, it parks instead of running whatever 0x0000 held (in the RAM test that is
; the shim, which turns RENUM back on and reconnects). Loading the firmware overwrites
; 0x0000 with the firmware's own vector, as it should.
; It also points the RAM test's shim (mkc2.SHIM_BASE) at that routine, so that nothing left in
; RAM can turn RENUM back on.
PARKVEC = 0                             ; the Makefile's starter-parkvec rule makes this 1
SHIM       = 0x3FC0                     ; mkc2.SHIM_BASE

MPAGE      = 0x92
AUTOPTRH1  = 0x9A
AUTOPTRL1  = 0x9B
EP2468STAT = 0xAA
TH0        = 0x8C
TR0        = 0x8C                       ; TCON.4
APTRSETUP  = 0xAF
; low address bytes of registers in page 0xE6, used with MPAGE = 0xE6 and MOVX @R0
USBIRQ     = 0x5D
USBCS      = 0x80
XAUTODAT1  = 0x7B
EP2BCH     = 0x90
EP2BCL     = 0x91
EP0CS      = 0xA0
SUDPTRH    = 0xB3
SUDPTRL    = 0xB4
SETUPDAT   = 0xB8

        .area   ABS (ABS,CODE)
        .org    0x0000
        ljmp    start                   ; EEPROM record 2

        .org    0x3E00                  ; EEPROM record 1 (OpenPole's XRAM: free until it runs)
stall:  mov     a,#0x81                 ; STALL (4 bytes ahead of the kept EEPROM bytes)
        sjmp    cs
kept:   .db 0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF
        .db 0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF
start:  mov     MPAGE,#0xE6
        .if PARKVEC
        mov     dptr,#0x0000
        mov     a,#0x02                 ; ljmp parkv
        movx    @dptr,a
        inc     dptr
        mov     a,#>parkv
        movx    @dptr,a
        inc     dptr
        mov     a,#<parkv
        movx    @dptr,a
        mov     dptr,#SHIM                ; and the RAM test's shim, if it is there
        mov     a,#0x02                 ; ljmp parkv
        movx    @dptr,a
        inc     dptr
        mov     a,#>parkv
        movx    @dptr,a
        inc     dptr
        mov     a,#<parkv
        movx    @dptr,a
        .endif
        mov     APTRSETUP,#0x07         ; enable both autopointers, incrementing
        clr     a
        mov     r5,a                    ; s1
        mov     r6,a                    ; s2
        mov     r0,#EP2BCL              ; at power-on both EP2 buffers belong to the CPU;
        mov     a,#0x80                 ; hand both to the host with two SKIP writes
        movx    @r0,a
done:   mov     r0,#EP2BCL
        mov     a,#0x80                 ; SKIP: give the buffer back to the host
        movx    @r0,a
loop:   mov     r0,#USBIRQ
        movx    a,@r0
        jnb     0xE0,ep                 ; no SETUP packet
        movx    @r0,a                   ; clear the USB interrupt flags seen
        mov     r0,#SETUPDAT
        movx    a,@r0                   ; bmRequestType
        .if PARKSOF
        jnb     0xE7,out                ; host-to-device (SET_CONFIGURATION...): arm, ACK
        .else
        jnb     0xE7,ack                ; host-to-device (SET_CONFIGURATION...): ACK
        .endif
        inc     r0
        movx    a,@r0                   ; bRequest
        cjne    a,#6,stall              ; only GET_DESCRIPTOR
        inc     r0
        inc     r0
        movx    a,@r0                   ; descriptor type
        mov     r7,#<dev
        dec     a
        jz      send
        mov     r7,#<conf
        dec     a
        jnz     stall                   ; only device and configuration descriptors
send:   mov     r0,#SUDPTRH
        mov     a,#>dev
        movx    @r0,a
        inc     r0
        mov     a,r7
        movx    @r0,a                   ; SUDPTRL: the core sends the descriptor
ack:    mov     a,#0x80                 ; clear HSNAK: ACK the status stage
cs:     mov     r0,#EP0CS
        movx    @r0,a
        sjmp    loop
        .if PARKSOF
out:    setb    TR0                     ; start the no-SOF timer
        sjmp    ack
        .endif
ep:
        .if PARKSOF
        jnb     0xE1,nosof              ; A is USBIRQ: no SOF since the last look
        mov     a,#0x02
        movx    @r0,a                   ; clear SOF (r0 is still USBIRQ)
        mov     TH0,#0                  ; the host is there
        sjmp    loop
nosof:  mov     a,TH0
        add     a,#0xF4                 ; carry: TH0 >= 12, 384 us or more without a SOF
        jnc     ep2
        mov     r0,#USBCS
        clr     a
        movx    @r0,a                   ; RENUM = 0: the chip's own USB device answers now
        mov     MPAGE,#0x00
parks:  sjmp    parks
        .endif
        .if PARK
        jnb     0xE3,ep2                ; A is USBIRQ: no SUSP, the bus is busy
        mov     a,#0x08
        movx    @r0,a                   ; clear SUSP (r0 is still USBIRQ)
        mov     r0,#USBCS
        movx    a,@r0
        jnb     0xE7,ep2                ; not enumerated at high speed yet (HSM): carry on
        clr     a
        movx    @r0,a                   ; RENUM = 0: the chip's own USB device answers now
        mov     MPAGE,#0x00             ; if a short unplug scrambles RAM and the CPU runs
park:   sjmp    park                    ; garbage, MOVX @Ri no longer reaches page 0xE6
        .endif
ep2:    mov     a,EP2468STAT
        jb      0xE0,loop               ; EP2 empty
        mov     r0,#EP2BCH
        movx    a,@r0                   ; byte count H (0-2)
        rr      a
        rr      a
        mov     r4,a
        inc     r0
        movx    a,@r0                   ; byte count L (a multiple of 4)
        rr      a
        rr      a
        orl     a,r4                    ; events = count / 4
        jz      done
        mov     r4,a
        mov     AUTOPTRH1,#0xF0
        mov     AUTOPTRL1,#0x00
pkt:    mov     r0,#XAUTODAT1           ; every USB-MIDI event is 4 bytes: read them all
        movx    a,@r0                   ; cable number / CIN
        movx    a,@r0                   ; status
        mov     r3,a
        movx    a,@r0                   ; data 1: bits 0-6
        mov     r2,a
        movx    a,@r0                   ; data 2: bit 7 (0 or 1)
        rr      a
        orl     a,r2                    ; the byte
        cjne    r3,#0xE0,other
        inc     r0                      ; XAUTODAT2 (AUTOPTR2 is 0x0000 after reset)
        movx    @r0,a
        add     a,r5
        mov     r5,a                    ; s1 += byte
        add     a,r6
        mov     r6,a                    ; s2 += s1
next:   djnz    r4,pkt
        .if PARKSOF
        ajmp    done                    ; out of sjmp's reach with PARKSOF's code
        .else
        sjmp    done
        .endif
other:  cjne    r3,#0xEF,next           ; not pitch bend on channel 16: ignore it
        xrl     a,r6
        jnz     next                    ; its byte is not s2: ignore it
        ljmp    0x0000                  ; start the firmware
        .if PARKVEC
parkv:  mov     dptr,#0xE680            ; USBCS (a CPU reset has reset MPAGE)
        clr     a
        movx    @dptr,a                 ; RENUM = 0: the chip's own USB device answers now
pv:     sjmp    pv
        .endif
        .even                           ; the Setup Data Pointer needs word-aligned descriptors
dev:    .db 18,1,0x00,0x02,0,0,0,64, 0x18,0x16,0x40,0x09, 0x00,0x00, 0,0,0,1
conf:   .db 9,2,63,0,2,1,0,0x80,50      ; 2 interfaces, bus powered, 100 mA
        .db 9,4,0,0,0,1,1,0,0           ; Audio Control interface (required by USB MIDI 1.0)
        .db 9,0x24,1,0x00,0x01,9,0,1,1  ;   AC header: one streaming interface, number 1
        .db 9,4,1,0,1,1,3,0,0           ; MIDI Streaming interface, 1 endpoint
        .db 7,0x24,1,0x00,0x01,27,0     ;   MS header
        .db 6,0x24,2,1,1,0              ;   embedded MIDI IN jack 1
        .db 9,5,0x02,2,0x00,0x02,0,0,0  ;   EP2 OUT, bulk, 512 bytes
        .db 5,0x25,1,1,1                ;   CS endpoint: feeds jack 1
