\ ============================================================================
\ The loader (main RAM &0900), run by !BOOT.
\
\ Finds the sideways RAM banks (16K of RAM with no ROM in it, aliases counted
\ once) and needs NBANKS of them.  Loads each image LTBn at &2000, patches it,
\ copies it into its bank and checks the copy by a sum.  Image 0 is the
\ mixer's bank: it is given the number of the bank where the stream starts.
\ The others are stream banks: each is given the mixer's bank number wherever
\ a handler pages back to it (loader_tab.asm), and a bank number as its BANK
\ record's argument.  The last bank also carries main RAM from &0200 (the
\ start code, then samples): the filing system needs low memory until the
\ last file is in.
\
\ BLOCKS = 0 (Lost Patrol): one linear stream.  The stream starts in image 1
\ and each stream bank's BANK record names the next image's bank.  The
\ parked memory has an image to itself, which the last stream bank is given:
\ the song plays once.
\ BLOCKS = 1 (Woodland): the stream is an order in the last image (DIRIMG)
\ and blocks in the images before it.  The stream starts in the order's
\ bank, every BANK record names the order's bank, and each of the order's
\ CALL records is given the bank of its block (loader_tab.asm: bfiximg).
\ The order's own BANK record names its own bank: the song goes round.
\
\ Then LTM (the rest of the samples) is loaded where it lives, the palette is
\ set to black (the samples are in screen memory) and, with interrupts off
\ for good, a routine at &0100 copies the parked pages down.
\
\ SELECT = 1 (the disc): the picker is copied from the page below the parked
\ memory to &0130 and entered.  It plays pips on each of the carrier's two
\ ticks in turn until SPACE says which can be heard, then runs the start code.
\ SELECT = 0: straight to the start code at &0200 (the display sync, then the
\ player at &8000).  The picker's source is in tools/common.py (pickersrc):
\ this file must end below &0D00.
\
\ Assembled by tools/common.py (disc), which writes the two included files.
\ ============================================================================

INCLUDE "build/lpt3/loader_cfg.asm"     \ NBANKS, PARK (in the last bank: main RAM from PARKTO), NPARK (pages), SBANK, BARG, NFIX, SELECT, SELLEN,
                                        \ BLOCKS and, with it, DIRIMG, NBFIX, BF0

OSWRCH = &FFEE
OSCLI  = &FFF7
ULA_PG = &FE05
ROMSEL = &F4
tmp = &70 : tmp2 = &71 : cnt = &72 : idx = &73
ptr = &74                \ (2)
sl = &76 : sh = &77      \ checksum
TRAMP = &0100

ORG &0900
.start
    LDA #22 : JSR OSWRCH : LDA #6 : JSR OSWRCH
    LDX #LO(m_title) : LDY #HI(m_title) : JSR prs
    SEI
    \ candidates: 15..12, 7..0
    LDA #0 : STA cnt
    LDX #15
.cl
    CPX #12 : BCS cok
    CPX #8 : BCS cnext
.cok
    JSR page
    JSR isram
    BCC cnext
    LDY cnt
    TXA
    STA cand, Y
    INC cnt
.cnext
    DEX
    BPL cl
    \ alias test: tag each candidate, then read the tags back
    LDY #0
.at
    CPY cnt : BEQ atr
    LDX cand, Y
    JSR page
    TYA : ORA #&80 : STA &BFF0
    INY
    BNE at
.atr
    LDY #0 : STY idx
.ar
    CPY cnt : BEQ ard
    LDX cand, Y
    JSR page
    TYA : ORA #&80
    CMP &BFF0
    BNE anext            \ overwritten: an alias of a later one
    TXA
    LDX idx
    STA good, X
    INC idx
.anext
    INY
    BNE ar
.ard
    LDA ROMSEL : STA ULA_PG
    CLI
    LDX #LO(m_ram) : LDY #HI(m_ram) : JSR prs
    LDY #0
.pr2
    CPY idx : BEQ pr2d
    LDA good, Y : JSR phex : LDA #' ' : JSR OSWRCH
    INY
    BNE pr2
.pr2d
    LDA idx
    CMP #NBANKS
    BCS enough
    LDX #LO(m_few) : LDY #HI(m_few) : JSR prs
    RTS
.enough
    LDX #LO(m_load) : LDY #HI(m_load) : JSR prs
    LDA #0 : STA idx
.ld
    LDA idx
    CLC : ADC #'0'
    STA cmdb + 8
    JSR OSWRCH
    LDX #LO(cmdb) : LDY #HI(cmdb) : JSR OSCLI
    LDA idx                  \ (not in the mixer's own image: there those addresses hold other code)
    BEQ nofx
    LDY #NFIX - 1            \ the mixer's bank number, into every handler that pages back to it
.fx
    LDA fixlo, Y : STA ptr
    LDA fixhi, Y : STA ptr + 1
    LDA good
    LDX #0
    STA (ptr, X)
    DEY
    BPL fx
IF BLOCKS
    LDA idx                  \ the order's image (the last): each of its CALL records is given its block's bank
    CMP #DIRIMG
    BNE nofx
    LDA #LO(BF0) : STA ptr   \ (they are six bytes apart in one page)
    LDA #HI(BF0) : STA ptr + 1
    LDY #0
.bfx
    LDX bfiximg, Y
    LDA good, X
    LDX #0
    STA (ptr, X)
    CLC : LDA ptr : ADC #6 : STA ptr
    INY
    CPY #NBFIX
    BNE bfx
.nofx
    LDX #DIRIMG              \ every stream bank's BANK record goes to the order's bank, where the stream starts
ELSE
.nofx
    LDX idx                  \ the next image's bank (after the last image, the first stream bank's).  When the
                             \ parked memory has an image to itself the last stream bank is given that one,
                             \ and the song plays once
    INX
    CPX #NBANKS
    BNE nw
    LDX #1
.nw
ENDIF
    LDA good, X
    LDY idx
    BNE ns
    STA &2000 + SBANK - &8000    \ the mixer's image: where the stream starts
    JMP nd
.ns
    STA &2000 + BARG - &8000     \ a stream image: its BANK record's argument
.nd
    JSR csum2
    LDA sl : STA tmp : LDA sh : STA tmp2
    LDX idx
    LDA good, X
    TAX
    SEI
    JSR page
    JSR copy
    JSR csum
    LDA ROMSEL : STA ULA_PG
    CLI
    LDA sl : CMP tmp : BNE vbad
    LDA sh : CMP tmp2 : BNE vbad
    INC idx
    LDA idx
    CMP #NBANKS
IF BLOCKS
    BEQ ldone
    JMP ld
.ldone
ELSE
    BNE ld
ENDIF
    JMP go
.vbad
    LDX #LO(m_bad) : LDY #HI(m_bad) : JSR prs
    RTS
.go
    LDX #LO(m_main) : LDY #HI(m_main) : JSR prs
    LDX #LO(m_curs) : LDY #HI(m_curs) : JSR prn
    LDX #LO(cmdm) : LDY #HI(cmdm) : JSR OSCLI
    SEI
    LDX #7
.pal
    LDA #&FF : STA &FE08, X       \ every colour black: the samples are in screen memory
    DEX
    BPL pal
    LDY #tramp_end - tramp - 1
.tc
    LDA tramp, Y : STA TRAMP, Y
    DEY
    BPL tc
IF SELECT
    LDA #0 : STA &FE06           \ the carrier and sound mode, now: left to the OS's divider, the pips would gate
    LDA #&32 : STA &FE07         \ its tone and both ticks would sound alike
ENDIF
    LDA good + NBANKS - 1 : STA TRAMP + (t_b1 - tramp) + 1
    LDA good : STA &7F
    JMP TRAMP

\ runs at TRAMP: main RAM from &0200 (the start code, then samples) out of the last bank, then the picker or the start code
.tramp
    LDA #12 : STA ULA_PG
.t_b1
    LDA #0 : STA ULA_PG
    LDX #NPARK
    LDY #0
.t_s
    LDA PARK, Y
.t_d
    STA PARKTO, Y
    INY
    BNE t_s
    INC TRAMP + (t_s - tramp) + 2
    INC TRAMP + (t_d - tramp) + 2
    DEX
    BNE t_s
IF SELECT
    LDY #SELLEN - 1      \ the picker, from the page below the parked memory
.t_c
    LDA PARK - 256, Y
    STA &0130, Y
    DEY
    BPL t_c
    JMP &0130            \ ... which ends in the start code
ELSE
    JMP PARKTO
ENDIF
.tramp_end
ASSERT tramp_end - tramp <= &30

\ page bank X (through 12, as the ULA needs from the internal ROMs)
.page
    LDA #12 : STA ULA_PG
    STX ULA_PG
    RTS

\ C set if the paged bank is 16K of RAM and holds no ROM
.isram
    LDY &8007            \ copyright offset: "(C" there means a ROM
    LDA &8000, Y : BNE ir1
    LDA &8001, Y : CMP #'(' : BNE ir1
    LDA &8002, Y : CMP #'C' : BEQ irno
.ir1
    LDA &8000 : STA tmp
    LDA #&55 : STA &8000 : CMP &8000 : BNE irr
    LDA #&AA : STA &8000 : CMP &8000 : BNE irr
    LDA &A000 : PHA
    LDA #&11 : STA &8000
    LDA #&22 : STA &A000
    LDA &8000 : CMP #&11 : BNE irm    \ &A000 shows at &8000: 8K mirrored
    PLA : STA &A000
    LDA tmp : STA &8000
    LDA &BFFF : STA tmp
    LDA #&55 : STA &BFFF : CMP &BFFF : BNE irr2
    LDA #&AA : STA &BFFF : CMP &BFFF : BNE irr2
    LDA tmp : STA &BFFF
    SEC
    RTS
.irm
    PLA : STA &A000
.irr
    LDA tmp : STA &8000
.irno
    CLC
    RTS
.irr2
    LDA tmp : STA &BFFF
    CLC
    RTS

\ copy &2000-&5FFF to &8000-&BFFF
.copy
    LDA #&20 : STA cs + 2
    LDA #&80 : STA cd + 2
    LDX #64
    LDY #0
.cc
.cs LDA &2000, Y
.cd STA &8000, Y
    INY
    BNE cc
    INC cs + 2
    INC cd + 2
    DEX
    BNE cc
    RTS

\ 16-bit sum of &8000-&BFFF (csum) or &2000-&5FFF (csum2) into sl/sh
.csum2
    LDA #&20
    BNE cs0
.csum
    LDA #&80
.cs0
    STA ptr + 1
    CLC : ADC #&40 : STA cnt
    LDA #0 : STA sl : STA sh : STA ptr
    LDY #0
.ck
    LDA (ptr), Y
    CLC : ADC sl : STA sl
    BCC ck1
    INC sh
.ck1
    INY
    BNE ck
    INC ptr + 1
    LDA ptr + 1
    CMP cnt
    BNE ck
    RTS

.prs
    STX ptr : STY ptr + 1
    LDY #0
.ps
    LDA (ptr), Y
    BEQ psd
    JSR OSWRCH
    INY
    BNE ps
.psd
    RTS

\ print X/Y -> a length-prefixed string (may hold zeros)
.prn
    STX ptr : STY ptr + 1
    LDY #0
    LDA (ptr), Y
    STA cnt
.pn1
    INY
    LDA (ptr), Y
    JSR OSWRCH
    DEC cnt
    BNE pn1
    RTS

.phex
    CMP #10
    BCC ph1
    ADC #6
.ph1
    ADC #'0'
    JMP OSWRCH

.cmdb EQUS "LOAD LTB0 2000", 13
.cmdm EQUS "LOAD LTM", 13
.m_curs EQUB 10, 23, 1, 0, 0, 0, 0, 0, 0, 0, 0
IF SELECT
.m_main EQUS 13, 10, "Samples", 13, 10, 0
.m_title EQUB 10
INCLUDE "build/lpt3/loader_title.asm"   \ the tune's name
    EQUS ": mixed as it plays", 13, 10, "After loading: SPACE after loud pips", 13, 10, 10, 0
ELSE
.m_main EQUS 13, 10, "Samples; then the screen goes dark", 13, 10, 0
.m_title EQUB 10
INCLUDE "build/lpt3/loader_title.asm"   \ the tune's name
    EQUS ": mixed as it plays", 13, 10, 10, 0
ENDIF
.m_ram EQUS "RAM banks: ", 0
.m_few EQUS 13, 10, "NOT ENOUGH (need ", '0' + NBANKS, ")", 13, 10, 0
.m_load EQUS 13, 10, "Loading ", 0
.m_bad EQUS " BAD BANK", 13, 10, 0
INCLUDE "build/lpt3/loader_tab.asm"
.cand SKIP 16
.good SKIP 16
.end
PRINT "LTLOAD", ~start, "-", ~end
ASSERT end <= &0D00
SAVE "build/lpt3/loader.bin", start, end
