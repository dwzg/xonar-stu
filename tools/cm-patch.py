#!/usr/bin/env python3
"""Patch the firmware of the Xonar Essence STU's USB chip (C-Media CM6631A) so that its
clocks run as for 48 kHz from power-on. NOT FLASHED: see docs/cm6631a-firmware.md.

    cm-patch.py DUMP [OUT]   DUMP is a dump made with cm-dump.py; writes OUT
                             (default: re/cm6631a-stu-patched.bin) and checks it in
                             an emulator of the 8051 code it touches

Until its first stream the chip runs its master clock (MCLK) at 128 fs, 6.144 MHz, below
what the clock chip CS2000 accepts behind the divider the controller gives it. The
controller sets the CS2000 up about 1 s after power-on; the first stream switches MCLK to
256 fs, and the CS2000 is badly locked until it locks anew. The controller's firmware V2.00
makes it lock anew; this patch removes the cause instead.

At the end of its setup routine (4552: at power-on, and presumably on resume), the chip calls 5DE6,
which sets GPIO 5 (register B3) and returns. The patch calls new code at 6C80 instead,
in the empty flash after the firmware, and that code jumps on to 5DE6. If the clock
registers are still at their reset values (08 = 12, the low bits of 73 = 0), it writes
what the firmware's playback setup (352C) writes for 48 kHz, 24 bit, in the same order:
60/61 = A2 06 (MCLK 256 fs, BCLK 128 fs, 24 bit), 1A = C0, 73 = 01. Register 08, the
status the controller reads, stays at 12, so the controller sees the same as before. The
first stream then finds these values already set and changes no clock.

It writes nothing to the STU. Flashing the chip is not done here; this tool exists to
document the fix at its root.
"""
import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DUMP_SHA256 = '908d11075b72f8de78ff082d2366e93ca1e1325ccbc263740283ccd6370ef4f7'
OUTPUT = ROOT / 're/cm6631a-stu-patched.bin'

SITE = 0x4623        # LCALL 5DE6 at the end of the setup routine 4552
STUB = 0x6C80        # empty flash: the firmware ends at 6C7E
READ, WRITE, WRITE2, SET_GPIO = 0x5F39, 0x5D63, 0x5EC8, 0x5DE6  # the firmware's own helpers


def stub():
    """The new code at STUB, as 8051 machine code."""
    code = bytearray()

    def emit(*b):
        code.extend(0 if x is None else x for x in b)  # None: a jump offset, filled in below

    def call(a):
        emit(0x12, a >> 8, a & 0xFF)               # LCALL a

    def reg(r):
        emit(0x7F, r, 0x7E, 0x00)                  # MOV R7,#r; MOV R6,#0

    emit(0xC0, 0x04)                               # PUSH 04: keep R4 as the original leaves it
    reg(0x08); call(READ)                          # R7 = register 08
    emit(0xEF, 0xB4, 0x12, None)                   # MOV A,R7; CJNE A,#12,done
    skip1 = len(code) - 1
    reg(0x73); call(READ)
    emit(0xEF, 0x54, 0x07, 0x70, None)             # MOV A,R7; ANL A,#7; JNZ done
    skip2 = len(code) - 1
    emit(0x7D, 0xA2, 0x7C, 0x06); reg(0x60); call(WRITE2)   # 60 = A2, 61 = 06
    emit(0x7D, 0xC0); reg(0x1A); call(WRITE)                # 1A = C0
    reg(0x73); call(READ)
    emit(0xEF, 0x54, 0xF8, 0x44, 0x01, 0xFD)       # MOV A,R7; ANL A,#F8; ORL A,#1; MOV R5,A
    reg(0x73); call(WRITE)                         # 73 = (73 & F8) | 1
    done = len(code)
    emit(0xD0, 0x04)                               # POP 04
    emit(0x02, SET_GPIO >> 8, SET_GPIO & 0xFF)     # LJMP 5DE6, which returns for the caller
    for at in (skip1, skip2):
        code[at] = (done - (at + 1)) & 0xFF
    return bytes(code)


def patch(image):
    out = bytearray(image)
    if out[SITE:SITE + 3] != bytes([0x12, SET_GPIO >> 8, SET_GPIO & 0xFF]):
        raise SystemExit(f'not the expected code at {SITE:04X}')
    code = stub()
    if any(b != 0xFF for b in out[STUB:STUB + len(code)]):
        raise SystemExit(f'the flash at {STUB:04X} is not empty')
    out[SITE:SITE + 3] = bytes([0x12, STUB >> 8, STUB & 0xFF])
    out[STUB:STUB + len(code)] = code
    return bytes(out)


class Chip:
    """Just enough of an 8051 for the code the patch runs, with the CM6631A's register
    window in XDATA as the firmware uses it: register number in 00 (low) and 27 (high),
    data in 02/03, command in 01 (04 write 1 byte, 14 write 2, 0C read into 04).
    Inferred from the firmware's helpers, which all use it this way."""

    def __init__(self, code, regs):
        self.code, self.regs = code, dict(regs)
        self.iram, self.xdata = bytearray(256), bytearray(256)
        self.a = self.sp = 0
        self.dptr = 0
        self.sp = 0x5F
        self.trace = []

    def r(self, n):
        return self.iram[n]

    def run(self, pc, steps=2000):
        self.push16(0xFFFF)  # returning there ends the run
        while pc != 0xFFFF:
            steps -= 1
            if steps < 0:
                raise RuntimeError('does not return')
            pc = self.step(pc)

    def push16(self, v):
        self.sp += 1; self.iram[self.sp] = v & 0xFF
        self.sp += 1; self.iram[self.sp] = v >> 8

    def pop16(self):
        hi = self.iram[self.sp]; self.sp -= 1
        lo = self.iram[self.sp]; self.sp -= 1
        return hi << 8 | lo

    def movx_write(self, addr, v):
        self.xdata[addr] = v
        if addr != 0x01:
            return
        # bit 2 starts it (the helpers clear it first), bit 3 reads, bit 4 writes 2 bytes
        if not v & 0x04:
            return
        reg = self.xdata[0x27] << 8 | self.xdata[0x00]
        if v == 0x04:
            self.regs[reg] = self.xdata[0x02]; self.trace.append(('write', reg, self.xdata[0x02]))
        elif v == 0x14:
            self.regs[reg] = self.xdata[0x02]; self.regs[reg + 1] = self.xdata[0x03]
            self.trace.append(('write2', reg, self.xdata[0x02], self.xdata[0x03]))
        elif v == 0x0C:
            self.xdata[0x04] = self.regs.get(reg, 0); self.trace.append(('read', reg))
        else:
            raise RuntimeError(f'unknown command {v:02X}')

    def step(self, pc):
        c, op = self.code, self.code[pc]
        b1 = c[pc + 1] if pc + 1 < len(c) else 0
        b2 = c[pc + 2] if pc + 2 < len(c) else 0
        rel = lambda b: b - 256 if b > 127 else b
        if 0x78 <= op <= 0x7F: self.iram[op - 0x78] = b1; return pc + 2   # MOV Rn,#imm
        if 0xE8 <= op <= 0xEF: self.a = self.iram[op - 0xE8]; return pc + 1  # MOV A,Rn
        if 0xF8 <= op <= 0xFF: self.iram[op - 0xF8] = self.a; return pc + 1  # MOV Rn,A
        if 0xA8 <= op <= 0xAF: self.iram[op - 0xA8] = self.iram[b1]; return pc + 2  # MOV Rn,dir
        if op == 0x12: self.push16(pc + 3); return b1 << 8 | b2        # LCALL
        if op == 0x02: return b1 << 8 | b2                              # LJMP
        if op == 0x22: return self.pop16()                              # RET
        if op == 0xC0: self.sp += 1; self.iram[self.sp] = self.iram[b1]; return pc + 2  # PUSH
        if op == 0xD0: self.iram[b1] = self.iram[self.sp]; self.sp -= 1; return pc + 2  # POP
        if op == 0x90: self.dptr = b1 << 8 | b2; return pc + 3          # MOV DPTR,#
        if op == 0xA3: self.dptr = (self.dptr + 1) & 0xFFFF; return pc + 1  # INC DPTR
        if op == 0xF0: self.movx_write(self.dptr, self.a); return pc + 1  # MOVX @DPTR,A
        if op == 0xE0: self.a = self.xdata[self.dptr]; return pc + 1    # MOVX A,@DPTR
        if op == 0x74: self.a = b1; return pc + 2                       # MOV A,#
        if op == 0xE4: self.a = 0; return pc + 1                        # CLR A
        if op == 0x54: self.a &= b1; return pc + 2                      # ANL A,#
        if op == 0x44: self.a |= b1; return pc + 2                      # ORL A,#
        if op == 0xF5: self.iram[b1] = self.a; return pc + 2            # MOV dir,A
        if op == 0xB4: return pc + 3 + (rel(b2) if self.a != b1 else 0)  # CJNE A,#,rel
        if op == 0x70: return pc + 2 + (rel(b1) if self.a else 0)       # JNZ
        raise RuntimeError(f'opcode {op:02X} at {pc:04X} not emulated')


RESET = {0x08: 0x12, 0x09: 0x00, 0x1A: 0x00, 0x60: 0x92, 0x61: 0x06, 0x73: 0x00, 0xB3: 0x00,
         0xC1: 0xE4}


def check(original, patched):
    """Runs the end of the setup routine on both images and compares the registers."""
    def run(image, regs, r4=0x02):
        chip = Chip(image, regs)
        chip.iram[4] = r4
        chip.run(SITE)
        return chip

    plain, new = run(original, RESET), run(patched, RESET)
    assert plain.regs == {**RESET, 0xB3: 0x20}, plain.regs
    assert new.regs == {**RESET, 0x60: 0xA2, 0x61: 0x06, 0x1A: 0xC0, 0x73: 0x01, 0xB3: 0x20}, new.regs
    assert [t for t in new.trace if t[0] != 'read'] == [
        ('write2', 0x60, 0xA2, 0x06), ('write', 0x1A, 0xC0), ('write', 0x73, 0x01),
        ('write', 0xB3, 0x20)], new.trace
    assert (new.iram[:8], new.a, new.dptr, new.sp) == (plain.iram[:8], plain.a, plain.dptr, plain.sp)
    # after a resume with the clocks still programmed, or with another rate, nothing changes
    for regs in ({**RESET, 0x73: 0x02, 0x60: 0xA5}, {**RESET, 0x08: 0x2E, 0x73: 0x00},
                 {**RESET, 0x08: 0x16, 0x73: 0x01, 0x60: 0xA2, 0x1A: 0xC0}):
        a, b = run(original, regs), run(patched, regs)
        assert a.regs == b.regs and a.iram[:8] == b.iram[:8] and a.a == b.a, regs
    # the values are the playback setup's (352C) for 48 kHz, 24 bit, read from its code
    assert original[0x3510:0x3517] == bytes.fromhex('751a04751ba222')  # 61 = 04, 60 = A2
    assert original[0x35E2:0x35E5] == bytes.fromhex('431a02')          # 24 bit: 61 | 2
    assert original[0x359E:0x35A1] == bytes.fromhex('431601')          # 73 | 1
    assert original[0x6A91 + 2 + 10] == original[0x6A41 + 2 + 10] == 0xC0  # 1A: rate 2, 24 bit
    return new


def main(argv):
    if len(argv) < 2:
        raise SystemExit(__doc__)
    original = pathlib.Path(argv[1]).read_bytes()
    if hashlib.sha256(original).hexdigest() != DUMP_SHA256:
        raise SystemExit("not the STU's firmware as dumped: other SHA-256")
    patched = patch(original)
    check(original, patched)
    out = pathlib.Path(argv[2]) if len(argv) > 2 else OUTPUT
    out.write_bytes(patched)
    diff = [a for a in range(len(original)) if original[a] != patched[a]]
    print(f'{out}: {len(diff)} bytes changed, {SITE + 1:04X}-{SITE + 2:04X} and '
          f'{STUB:04X}-{diff[-1]:04X}; sha256 {hashlib.sha256(patched).hexdigest()}')
    print('checked in the emulator: power-on programs 60/61 = A2 06, 1A = C0, 73 = 01, '
          'then B3 as before; with the clocks already set, nothing changes')


if __name__ == '__main__':
    main(sys.argv)
