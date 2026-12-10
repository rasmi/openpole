; OpenPole MIDI starter: a C2-boot program for the PoleMaster's FX2LP boot EEPROM.
;
; At power-on the FX2 copies this from the EEPROM into RAM and runs it (TRM 3.4.3). It
; enumerates as a class-compliant USB MIDI device (one MIDI destination) that keeps QHY's
; USB ID, 1618:0940. An app sends a firmware image as MIDI pitch-bend messages on
; channel 1, one byte per message (data 1 = bits 0-6, data 2 = bit 7), and the starter
; writes the bytes to RAM from 0x0000 up. The first message that is not a channel-1
; pitch bend starts the firmware at 0x0000. The FX2's own firmware-load request (0xA0)
; still works while this runs, so hosts that load firmware that way are unaffected.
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
; Registers: r0 points into page 0xE6 (MPAGE = 0xE6) for MOVX @R0; r6 is the descriptor's
; low address; r4 counts MIDI events; r2 is scratch. AUTOPTR1 reads the EP2 buffer,
; AUTOPTR2 (0x0000 after reset) writes the firmware. Nothing else is assumed about RAM.
MPAGE      = 0x92
AUTOPTRH1  = 0x9A
AUTOPTRL1  = 0x9B
EP2468STAT = 0xAA
APTRSETUP  = 0xAF
; low address bytes of registers in page 0xE6, used with MPAGE = 0xE6 and MOVX @R0
USBIRQ     = 0x5D
XAUTODAT1  = 0x7B
EP0BCH     = 0x8A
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
        inc     APTRSETUP               ; 0x06 after reset: 0x07 enables the autopointers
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
        jnb     0xE7,ack                ; host-to-device (SET_CONFIGURATION...): ACK
        inc     r0
        movx    a,@r0                   ; bRequest
        cjne    a,#6,status
        inc     r0
        inc     r0
        movx    a,@r0                   ; descriptor type
        mov     r6,#<dev
        dec     a
        jz      send
        mov     r6,#<conf
        dec     a
        jnz     stall                   ; only device and configuration descriptors
send:   mov     r0,#SUDPTRH
        mov     a,#>dev
        movx    @r0,a
        inc     r0
        mov     a,r6
        movx    @r0,a                   ; SUDPTRL: the core sends the descriptor
ack:    mov     a,#0x80                 ; clear HSNAK: ACK the status stage
cs:     mov     r0,#EP0CS
        movx    @r0,a
        sjmp    loop
status: mov     dptr,#0xE740            ; other IN requests (GET_STATUS): two zero bytes
        clr     a
        movx    @dptr,a
        inc     dptr
        movx    @dptr,a
        mov     r0,#EP0BCH
        movx    @r0,a
        inc     r0
        mov     a,#2
        movx    @r0,a
        sjmp    ack
ep:     mov     a,EP2468STAT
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
pkt:    mov     r0,#XAUTODAT1
        movx    a,@r0                   ; cable number / CIN
        movx    a,@r0                   ; status
        cjne    a,#0xE0,go              ; not pitch bend on channel 1: start the firmware
        movx    a,@r0                   ; data 1: bits 0-6
        mov     r2,a
        movx    a,@r0                   ; data 2: bit 7 (0 or 1)
        rr      a
        orl     a,r2
        inc     r0                      ; XAUTODAT2 (AUTOPTR2 is 0x0000 after reset)
        movx    @r0,a
        djnz    r4,pkt
        sjmp    done
dev:    .db 18,1,0x00,0x02,0,0,0,64, 0x18,0x16,0x40,0x09, 0x00,0x00, 0,0,0,1
conf:   .db 9,2,63,0,2,1,0,0x80,50      ; 2 interfaces, bus powered, 100 mA
        .db 9,4,0,0,0,1,1,0,0           ; Audio Control interface (required by USB MIDI 1.0)
        .db 9,0x24,1,0x00,0x01,9,0,1,1  ;   AC header: one streaming interface, number 1
        .db 9,4,1,0,1,1,3,0,0           ; MIDI Streaming interface, 1 endpoint
        .db 7,0x24,1,0x00,0x01,27,0     ;   MS header
        .db 6,0x24,2,1,1,0              ;   embedded MIDI IN jack 1
        .db 9,5,0x02,2,0x00,0x02,0,0,0  ;   EP2 OUT, bulk, 512 bytes
        .db 5,0x25,1,1,1                ;   CS endpoint: feeds jack 1
go:     ljmp    0x0000                  ; after the descriptors, to keep them word-aligned
