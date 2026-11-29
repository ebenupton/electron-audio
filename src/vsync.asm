\ ============================================================================
\ Display sync: returns at a fixed time after the ULA's display-end interrupt,
\ to the cycle, so that a player started straight after it meets the sound
\ counter's 16 us ticks at the same phase on every boot (the ticks are locked
\ to the video).
\
\ Call with interrupts off.  The routine waits for the display-end flag
\ (&FE00 bit 2), then reads it again exactly one frame later four times over,
\ each read placed so that whether the flag is already set tells it one more
\ bit of how late it is (8, 4, 2, 1 cycles), and takes that out.
\
\ Not assembled by itself: tools/lpt.py (startblock) and tools/carload.py put
\ their own entry code in front and define
\
\   ULA_ST = &FE00 : ULA_PG = &FE05 : ROMSEL = &F4 : vclr = &7D : VLONG = 39944
\
\ (vclr: a zero-page byte for the value that clears the flag; VLONG makes the
\ time from one read to the next a frame, 40000 cycles, less k: see VSTEP).
\ They also change the SKIP before .vsync until no delay loop crosses a page.
\ Uses A, X and Y.
\ ============================================================================

MACRO VLONGDLY n
    \ n - 9 cycles (n >= 20)
    VA = (n - 10) DIV 1281
    VR = n - 10 - VA * 1281
    LDY #VA              \ 2
.vo
    LDX #255             \ 2
.vi
    DEX                  \ 2
    BNE vi               \ 3 (2)
    DEY                  \ 2
    BNE vo               \ 3 (2)  -> 2 + VA * 1281 - 1
    ASSERT HI(vi) = HI(P%) AND HI(vo) = HI(P%)
    IF VR >= 12
        VM = (VR - 3) DIV 5
        VQ = VR - 1 - 5 * VM     \ 2..6
        LDX #VM
.vr
        DEX
        BNE vr
        ASSERT HI(vr) = HI(P%)
    ELSE
        VQ = VR
    ENDIF
    IF (VQ AND 1) = 1
        BIT &70
        IF VQ > 4
            FOR i, 1, (VQ - 3) DIV 2 : NOP : NEXT
        ENDIF
    ELSE
        IF VQ > 1
            FOR i, 1, VQ DIV 2 : NOP : NEXT
        ENDIF
    ENDIF
ENDMACRO

MACRO VSTEP k
    VLONGDLY 30000       \ past the other field's event (which sets the
    LDA vclr             \ flag too): clear it again
    STA ULA_PG
    VLONGDLY VLONG - 30000 - 7 + 9 + 16 - k
    LDA ULA_ST           \ the read
    AND #4
    BNE vset             \ not taken 2 / taken 3
    IF k = 1                \ not yet set: k cycles later than if set
        NOP
    ELSE
        FOR i, 1, k DIV 2 : NOP : NEXT
    ENDIF
    JMP vjn
.vset
    IF k = 1
        BIT &70
    ELSE
        NOP
    ENDIF
.vjn
    LDY #6               \ past the event, then clear the flag
.vw
    DEY
    BNE vw
    LDA vclr
    STA ULA_PG
ENDMACRO

SKIP 0
.vsync
    LDA ROMSEL
    ORA #&10
    STA vclr
    STA ULA_PG
.vc1
    LDA ULA_ST
    AND #4
    BEQ vc1
    BIT &70              \ (so the first step reads 40000 - 8 after this one)
    LDY #6
.vc2
    DEY
    BNE vc2
    LDA vclr
    STA ULA_PG
    VSTEP 8
    VSTEP 4
    VSTEP 2
    VSTEP 1
    RTS
