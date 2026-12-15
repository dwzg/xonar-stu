"""Runs a Xonar Essence STU firmware image against simulated chips.

Simulated: ports with edge interrupts, hardware I2C with register files for the
PCM9211, PCM1792A and CS2000, the UART, the data flash, and the USB chip's rate
signal. Time passes only in the firmware's delay loop; interrupts arrive there
and, with fuzz set, between any two blocks of code.

Not simulated: audio, S/PDIF lock, and the bit-banged I2C read of the USB chip,
whose result is returned directly.

A bad lock of the clock chip, as measured: bit 7 of the DAC's register 0x16 is
set until the clock chip's divider changes. With stuck_clock even that does not
help. The USB chip's status has bit 1 set, and bit 2 from its first stream on;
status_bits = 0x02 is a USB chip that has not streamed yet.

Assumption from tests on the real device: the USB chip raises its "rate changed"
line and keeps it up until its status is read. With line='pulse' it only pulses.
With latch=True a pin event is kept while its interrupt is switched off; the
original firmware loses rate changes either way.
"""
import random
import struct

from unicorn import UC_ARCH_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_MEM_INVALID, \
    UC_MODE_MCLASS, UC_MODE_THUMB, Uc
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_PRIMASK, UC_ARM_REG_R0,
                               UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12,
                               UC_ARM_REG_SP, UC_ARM_REG_XPSR)

DELAY, READ_USB_STATUS = 0x1430, 0xC9C
DELAY_UNIT = 0.0063  # seconds per step of the firmware's delay loop
RETURN = 0x30000000  # interrupts return here
FRAME = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12,
         UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_XPSR)
PORTS_IRQ, UART_IRQ = 4, 12
PCM9211, PCM1792, CS2000 = 0x80, 0x98, 0x9C
CODES = {44100: 1, 48000: 2, 88200: 4, 96000: 5, 176400: 6, 192000: 7, None: 0x8}
MODES = {(0x10, 2): 48000, (0x08, 0): 96000, (0x08, 1): 192000}
USB_STATUS, SPDIF_ERROR, SPDIF_CHANGE, SOURCE_BUTTON, P06, RATE_CHANGED = 0, 1, 4, 5, 6, 7


class FirmwareError(Exception):
    pass


class WatchdogReset(FirmwareError):
    """By hardware."""


class Restart(FirmwareError):
    """By the firmware itself."""


class UsbChipBus:
    """The USB chip as an I2C slave on P3.4 (data) and P3.5 (clock).

    Register 0 holds the rate. After its address for reading it holds the clock
    low for some polls of the line.
    """
    STRETCH = 20

    def __init__(self, stu):
        self.stu, self.sda, self.scl = stu, 1, 1
        self.hold, self.drive = 0, 1
        self.state, self.bits, self.count = 'idle', 0, 0
        self.errors, self.transfers = [], 0

    def master(self, bit):
        regs = self.stu.regs
        if regs.get(0x5000003C, 0) >> (8 + bit) & 1:
            return 1  # the I2C unit has the pin
        driven = regs.get(0x500040C0, 0xFFFF) >> (2 * bit) & 3
        return self.stu.out[3] >> bit & 1 if driven else 1

    def line(self, bit):
        if bit == 5 and self.hold:
            self.hold -= 1
            value = 0
            self.update()
            return value
        return self.master(4) & self.drive if bit == 4 else self.master(5)

    def update(self):
        sda, scl = self.master(4) & self.drive, self.master(5) if not self.hold else 0
        if scl and self.scl and sda != self.sda:
            self.state, self.bits, self.count = ('address' if not sda else 'idle'), 0, 0
            self.drive = 1
        elif scl > self.scl:
            self.rising(sda)
        elif scl < self.scl:
            self.falling()
        self.sda, self.scl = self.master(4) & self.drive, scl

    def rising(self, sda):
        if self.state in ('idle', 'ignore'):
            return
        self.count += 1
        if self.state == 'read':
            if self.count == 9 and sda:
                self.state = 'ignore'  # not acknowledged: the last byte
        elif self.count <= 8:
            self.bits = (self.bits << 1 | sda) & 0xFF

    def falling(self):
        if self.state in ('idle', 'ignore'):
            self.drive = 1
            return
        if self.state == 'read':
            if self.count == 9:
                self.count, self.data = 0, 0xFF
            self.drive = 1 if self.count == 8 else self.data >> (7 - self.count) & 1
            return
        if self.count == 8:
            known = self.state != 'address' or self.bits & 0xFE == 0x10
            if self.stu.usb_silent or not known:
                self.state = 'ignore'
            else:
                self.drive = 0
        elif self.count == 9:
            self.drive, self.count = 1, 0
            if self.state == 'address' and self.bits & 1:
                self.state, self.hold = 'read', self.STRETCH
                self.stu.reads += 1
                self.transfers += 1
                self.stu.pin(0, RATE_CHANGED, 0)
                self.data = CODES[self.stu.rate] << 3 | self.stu.status_bits
                self.drive = self.data >> 7
            elif self.state == 'address':
                self.state = 'register'
            elif self.bits != 0:
                self.errors.append(f'register {self.bits}')


class Stu:
    strict = False  # whether writes that the chip ignores are errors

    def __init__(self, image, rate=48000, fuzz=None, line='held', latch=False):
        self.line, self.latch, self.usb_silent = line, latch, False
        self.stuck_clock = False
        self.clock_locked, self.unclocked_writes = True, []
        self.status_bits = 0x06  # streamed, as when Linux opens the STU at once
        self.now, self.events, self.log = 0.0, [], []
        self.chips = {PCM9211: {}, PCM1792: {}, CS2000: {}}
        self.level = [[1] * 8 for _ in range(4)]
        self.level[0] = [0, 0, 1, 1, 1, 1, 0, 0]
        # values after reset that matter
        self.regs = {0x50000210: 0x3F, 0x50000214: 0xFFFFFFFF, 0x50004180: 0x20,
                     0x50000208: 1, **{0x50004000 + i * 0x40: 0xFFFF for i in range(4)}}
        self.isrc, self.keys = [0, 0, 0, 0], ()
        self.edges = True  # whether the chip notices edges at all
        self.bus_errors = None  # or a function that tells whether an I2C step fails
        self.out, self.outputs = [0xFF] * 4, []
        self.shift, self.leds, self.led_log = 0, None, []
        self.bus = UsbChipBus(self)
        self.enabled, self.in_irq, self.reads = 0, False, 0
        self.i2c = {'con': 0, 'dat': 0, 'status': 0xF8, 'state': 'idle'}
        self.rx, self.tx, self.flash = b'', b'', bytearray(b'\xff' * 0x1000)
        self.rate, self.fuzz = rate, random.Random(fuzz) if fuzz is not None else None
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(0, 0x8000)
        uc.mem_write(0, image)
        uc.mem_map(0x20000000, 0x1000)
        uc.mem_write(0x20000000, bytes(random.Random(1).randbytes(0x1000)))
        uc.mem_map(RETURN, 0x1000)
        for base in (0x40000000, 0x50000000, 0xE000E000):
            uc.mmio_map(base, 0x100000 if base != 0xE000E000 else 0x1000,
                        self.read, base, self.write, base)
        self.add_hooks()
        uc.hook_add(UC_HOOK_CODE, lambda uc, *_: uc.emu_stop(), begin=RETURN, end=RETURN)
        uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)
        if fuzz is not None:
            uc.hook_add(UC_HOOK_BLOCK, self.block)
        sp, self.pc = struct.unpack('<II', image[:8])
        uc.reg_write(UC_ARM_REG_SP, sp)
        self.vectors = struct.unpack('<32I', image[64:192])

    def add_hooks(self):
        self.uc.hook_add(UC_HOOK_CODE, self.delay, begin=DELAY, end=DELAY)
        self.uc.hook_add(UC_HOOK_CODE, self.usb_status, begin=READ_USB_STATUS,
                         end=READ_USB_STATUS)

    # --- simulated world ---

    def at(self, time, action, *args):
        self.events.append((time, len(self.log) + len(self.events), action, args))
        self.events.sort(key=lambda e: e[:2])

    def set_rate(self, rate):
        if rate != self.rate:
            self.rate = rate
            self.pin(0, RATE_CHANGED, 1)
            if self.line == 'pulse':
                self.pin(0, RATE_CHANGED, 0)

    def pulse(self, port, bit, active=1):
        self.pin(port, bit, active)
        self.pin(port, bit, 1 - active)

    def pin(self, port, bit, level):
        old, self.level[port][bit] = self.level[port][bit], level
        enable = self.regs.get(0x5000401C + port * 0x40, 0) if self.edges else 0
        if self.latch and port == 0:
            enable |= 0x00C30030 if self.now > 0.5 else 0
        if level > old and enable >> 16 >> bit & 1 or level < old and enable >> bit & 1:
            self.isrc[port] |= 1 << bit

    def command(self, code, data=b''):
        frame = bytearray(15)
        frame[0], frame[3], frame[4] = 0xC5, code, len(data)
        frame[5:5 + len(data)] = data
        frame[1] = sum(frame[2:5 + len(data)]) & 0xFF
        self.rx += bytes(frame)

    def first_stream(self, bad_lock_after=0.0, signal=False):
        """As measured on Windows: the status gets bit 2, and the clock chip's lock goes bad."""
        self.status_bits |= 0x04
        if signal:
            self.pin(0, RATE_CHANGED, 1)
        self.at(self.now + bad_lock_after, self.bad_lock)

    def bad_lock(self):
        self.chips[PCM1792][0x16] = self.chips[PCM1792].get(0x16, 0) | 0x80

    @property
    def clock_faulty(self):
        return bool(self.chips[PCM1792].get(0x16, 0) & 0x80)

    @property
    def mode(self):
        return MODES.get((self.chips[CS2000].get(0x16), self.chips[PCM1792].get(0x14)))

    @property
    def muted(self):
        return (self.chips[PCM9211].get(0x6A), self.chips[PCM1792].get(0x12)) != (0, 0x50)

    def word(self, address):
        return struct.unpack('<I', self.uc.mem_read(address, 4))[0]

    # --- processor ---

    def run(self, until):
        self.until = until
        while self.now < self.until:
            self.uc.emu_start(self.pc | 1, 0xFFFFFFFF)
            self.pc = self.uc.reg_read(UC_ARM_REG_PC)
            if self.pc & ~1 == RETURN:
                sp = self.uc.reg_read(UC_ARM_REG_SP)
                frame = struct.unpack('<8I', self.uc.mem_read(sp, 32))
                self.uc.reg_write(UC_ARM_REG_SP, sp + 32)
                for reg, value in zip(FRAME, frame):
                    if reg != UC_ARM_REG_PC:
                        self.uc.reg_write(reg, value)
                self.pc, self.in_irq = frame[6], False
        return self

    def invalid(self, uc, access, address, size, value, data):
        raise FirmwareError(f'bad access {address:#x} at {uc.reg_read(UC_ARM_REG_PC):#x}')

    def pending(self):
        if self.in_irq or self.uc.reg_read(UC_ARM_REG_PRIMASK) & 1:
            return None
        if self.enabled >> PORTS_IRQ & 1 and (self.isrc[0] or self.isrc[1]):
            return PORTS_IRQ
        if self.enabled >> UART_IRQ & 1 and self.uart_status() & 0x300:
            return UART_IRQ
        return None

    def interrupt(self, number, return_to):
        sp = self.uc.reg_read(UC_ARM_REG_SP) - 32
        values = [self.uc.reg_read(r) for r in FRAME]
        values[6] = return_to
        self.uc.mem_write(sp, struct.pack('<8I', *values))
        self.uc.reg_write(UC_ARM_REG_SP, sp)
        self.uc.reg_write(UC_ARM_REG_LR, RETURN | 1)
        self.in_irq = True
        self.uc.reg_write(UC_ARM_REG_PC, self.vectors[number] | 1)

    def due(self, time):
        while self.events and self.events[0][0] <= time:
            when, _, action, args = self.events.pop(0)
            self.now = max(self.now, when)
            action(*args)
            return True
        return False

    def delay(self, uc, address, size, data):
        left = (uc.reg_read(UC_ARM_REG_R0) + 1) * DELAY_UNIT
        # an interrupted delay carries on with the time it had left
        if getattr(self, 'rest', None) and not self.in_irq:
            left, self.rest = self.rest, None
        end = self.now + left
        while True:
            number = self.pending()
            if number is not None:
                self.rest = max(end - self.now, 1e-9)
                return self.interrupt(number, address)
            if not self.due(end):
                break
        self.now = end
        if self.now >= self.until:
            uc.emu_stop()
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def block(self, uc, address, size, data):
        if address in (DELAY, READ_USB_STATUS) or address >= RETURN or self.in_irq:
            return
        if self.fuzz.random() < 0.02:
            self.due(self.now + 0.1)
        number = self.pending()
        if number is not None and not uc.reg_read(UC_ARM_REG_XPSR) & 0x0600FC00:
            self.interrupt(number, address)

    def usb_status(self, uc, address, size, data):
        self.reads += 1
        if self.usb_silent:
            uc.reg_write(UC_ARM_REG_R0, 0)
        else:
            self.pin(0, RATE_CHANGED, 0)
            uc.reg_write(UC_ARM_REG_R0, CODES[self.rate] << 3)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    # --- peripherals ---

    def uart_status(self):
        ier = self.regs.get(0x40050004, 0)
        flags = (1 if self.rx else 0) | 2
        return flags | (flags & ier & 3) << 8

    def read(self, uc, offset, size, base):
        address = base + offset
        if 0x50004000 <= address < 0x50004100 and address & 0x3F in (0x10, 0x20):
            port, reg = divmod(address - 0x50004000, 0x40)
            if reg == 0x10:
                return sum(v << i for i, v in enumerate(self.level[port]))
            if reg == 0x20:
                return self.isrc[port]
        elif 0x50004200 <= address < 0x50004280:
            port, bit = divmod((address - 0x50004200) // 4, 8)
            return self.bus.line(bit) if port == 3 and bit in (4, 5) else self.level[port][bit]
        elif address == 0x5000020C:
            return 0xFF
        elif address == 0x5000C010:
            return 0
        elif address in (0xE000E100, 0xE000E180):
            return self.enabled
        elif address == 0x40020000:
            return self.i2c['con']
        elif address == 0x40020008:
            return self.i2c['dat']
        elif address == 0x4002000C:
            return self.i2c['status']
        elif 0x50004000 <= address < 0x50004100 and address & 0x3F == 8:
            return self.out[(address - 0x50004000) // 0x40]
        elif address == 0x40050000:
            value, self.rx = self.rx[0], self.rx[1:]
            return value
        elif address == 0x40050018:
            return (0 if self.rx else 1 << 14) | 1 << 22
        elif address == 0x4005001C:
            return self.uart_status()
        return self.regs.get(address, 0)

    def write(self, uc, offset, size, value, base):
        address = base + offset
        reason = self.ignored(address)
        if reason and self.strict:
            raise FirmwareError(f'write to {address:#x} at {uc.reg_read(UC_ARM_REG_PC):#x}: {reason}')
        if reason:
            return
        if address == 0x50000100:
            self.keys = self.keys[-2:] + (value,)
        self.regs[address] = value
        if 0x50004200 <= address < 0x50004280:
            port, bit = divmod((address - 0x50004200) // 4, 8)
            self.output(port, self.out[port] & ~(1 << bit) | (value & 1) << bit)
        elif 0x50004000 <= address < 0x50004100 and address & 0x3F == 8:
            self.output((address - 0x50004000) // 0x40, value & 0xFF)
        elif address == 0x500040C0:
            self.bus.update()
        elif address == 0x5000003C:
            self.bus.update()
        if address in (0x50004020, 0x50004060):
            self.isrc[(address - 0x50004000) // 0x40] &= ~value
        elif address == 0xE000E100:
            self.enabled |= value
        elif address == 0xE000E180:
            self.enabled &= ~value
        elif address == 0x40020000:
            self.i2c_control(value)
        elif address == 0x40020008:
            self.i2c['dat'] = value & 0xFF
        elif address == 0x40050000:
            self.tx += bytes([value & 0xFF])
        elif address == 0x5000C010 and value & 1:
            self.flash_command()

    def ignored(self, address):
        """Why the real chip would ignore a write to this register."""
        clocks = self.regs.get(0x50000208, 0)
        if address >> 12 == 0x40020 and not clocks & 1 << 8:
            return 'the I2C unit has no clock'
        if address >> 12 == 0x40050 and not clocks & 1 << 16:
            return 'the UART has no clock'
        if address in (0x50000200, 0x50000210, 0x5000C000, 0x5000C010, 0x40004000) \
                and self.keys != (0x59, 0x16, 0x88):
            return 'the register is locked'
        return None

    def output(self, port, value):
        old, self.out[port] = self.out[port], value
        rising = value & ~old
        if port == 2:
            if rising & 0x20:
                self.shift = (self.shift << 1 | value >> 4 & 1) & 0xFFFF
            if rising & 0x40:
                self.leds = self.shift
                self.led_log.append((self.now, self.leds))
        if port == 3:
            self.bus.update()
        if port != 3 and (value ^ old) & (0x0C if port == 2 else 0xFF) or (value ^ old) & 4:
            self.outputs.append((self.now, port, value & (0x0C if port == 2 else 0xFF)))

    def i2c_control(self, con):
        """STA 0x20, STO 0x10, AA 4; writing 1 to SI (8) starts the next step."""
        i2c = self.i2c
        if not con & 8:
            i2c['con'] = con | i2c['con'] & 8
            return
        status, si = 0xF8, 8
        chip = self.chips.get(i2c.get('chip'))
        if con & 0x20:
            status = 8 if i2c['state'] == 'idle' else 0x10
            i2c['state'] = 'address'
        elif con & 0x10 or i2c['state'] == 'idle':
            i2c['state'], si = 'idle', 0
        elif i2c['state'] == 'address':
            i2c['chip'] = i2c['dat'] & 0xFE
            assert i2c['chip'] in self.chips, i2c
            reading = i2c['dat'] & 1
            i2c['state'], status = ('read', 0x40) if reading else ('register', 0x18)
        elif i2c['state'] == 'register':
            i2c['register'], i2c['state'], status = i2c['dat'], 'write', 0x28
        elif i2c['state'] == 'write':
            if self.bus_errors and self.bus_errors():
                i2c['status'], i2c['con'] = 0x30, con & ~(8 | 0x10) | 8
                return
            relock = (i2c['chip'], i2c['register']) == (CS2000, 0x16) \
                and chip.get(0x16) != i2c['dat']
            if relock and not self.stuck_clock:
                self.chips[PCM1792][0x16] = self.chips[PCM1792].get(0x16, 0) & 0x7F
            if relock:
                # it locks at once, but the sticky bit tells of it once
                self.clock_locked = False
                self.chips[CS2000][0x02] = self.chips[CS2000].get(0x02, 0) | 0x80
            if i2c['chip'] == PCM1792 and not self.clock_locked:
                self.unclocked_writes.append((self.now, i2c['register'], i2c['dat']))
            chip[i2c['register']] = i2c['dat']
            self.log.append((self.now, i2c['chip'], i2c['register'], i2c['dat']))
            status = 0x28
        elif i2c['state'] == 'read':
            i2c['dat'] = chip.get(i2c['register'], 0)
            if (i2c['chip'], i2c['register']) == (CS2000, 0x02):
                self.clock_locked = self.clock_locked or not i2c['dat'] & 0x80
                chip[0x02] = i2c['dat'] & 0x7F
            status = 0x50 if con & 4 else 0x58
        if si and self.bus_errors and self.bus_errors():
            status = 0x20
        i2c['status'], i2c['con'] = status, con & ~(8 | 0x10) | si

    def flash_command(self):
        address, command = self.regs[0x5000C004] - 0x1F000, self.regs[0x5000C00C]
        assert 0x200 <= address < 0x1000, f'flash access outside the settings: {address:#x}'
        if command == 0x22:
            self.flash[address & ~0x1FF:(address & ~0x1FF) + 0x200] = b'\xff' * 0x200
        elif command == 0x21:
            old = struct.unpack_from('<I', self.flash, address)[0]
            struct.pack_into('<I', self.flash, address, old & self.regs[0x5000C008])
        else:
            self.regs[0x5000C008] = struct.unpack_from('<I', self.flash, address)[0]


class RustStu(Stu):
    """Runs the Rust firmware: time passes by the timer, while the firmware waits and, roughly, by
    the number of instructions."""
    IDLE = b'\x10\xbf'  # yield, in the firmware's loop that waits for the timer
    strict = True
    WATCHDOG_CLOCK = 15000  # 10 kHz, but up to 50 % faster by the data sheet

    def add_hooks(self):
        self.next_tick = self.watchdog = self.first_watchdog_write = None
        self.longest_wait = self.last_feed = 0
        image = bytes(self.uc.mem_read(0, 0x4000))
        for address in range(0, 0x4000, 2):
            if image[address:address + 2] == self.IDLE:
                self.uc.hook_add(UC_HOOK_CODE, self.idle, begin=address, end=address)
        self.uc.hook_add(UC_HOOK_BLOCK, self.busy)
        self.vector_tick = struct.unpack_from('<I', image, 60)[0]

    def write(self, uc, offset, size, value, base):
        address = base + offset
        if address == 0xE000E010 and value & 3 == 3:
            self.next_tick = self.now + self.period()
        elif address == 0x40004000 and value & 0x82 == 0x82 and value & 1:
            clocks, source, on = (self.regs.get(a, 0) for a in (0x50000200, 0x50000214, 0x50000208))
            if not (clocks & 8 and source & 3 == 3 and on & 1):
                raise FirmwareError('the watchdog has no clock')
            if self.first_watchdog_write is None:
                self.first_watchdog_write = value
            if self.watchdog:
                self.longest_wait = max(self.longest_wait, self.now - self.last_feed)
            self.last_feed = self.now
            self.watchdog = self.now + (1 << 4 + 2 * (value >> 8 & 7)) / self.WATCHDOG_CLOCK
        elif address == 0x40004000 and not value & 0x80:
            self.watchdog = None
        elif address == 0xE000ED0C:
            raise Restart(f'at {self.now:.1f} s')
        super().write(uc, offset, size, value, base)

    def period(self):
        return (self.regs[0xE000E014] + 1) / 11059200

    def tick(self, return_to):
        self.next_tick += self.period()
        self.interrupt(None, return_to)

    def interrupt(self, number, return_to):
        if number is None:
            saved, self.vectors = self.vectors, (self.vector_tick,)
            super().interrupt(0, return_to)
            self.vectors = saved
        elif number == 1:
            super().interrupt(number, return_to)
        else:
            raise FirmwareError(f'unexpected interrupt {number}')

    def restarted(self):
        """A new one with the memory of this one, as after a reset by the firmware."""
        new = type(self)(bytes(self.uc.mem_read(0, 0x4000)), rate=self.rate, line=self.line)
        new.uc.mem_write(0x20000000, bytes(self.uc.mem_read(0x20000000, 0x1000)))
        new.flash = self.flash
        new.regs[0x50000004] = 0x20
        return new

    def watchdog_interrupts(self):
        """Whether the interrupt is due, which comes 1024 clocks before the reset."""
        if not self.watchdog or self.now <= self.watchdog:
            return False
        if self.now > self.watchdog + 1024 / self.WATCHDOG_CLOCK:
            raise WatchdogReset(f'at {self.now:.1f} s')
        return bool(self.regs[0x40004000] & 0x40 and self.enabled & 2)

    def idle(self, uc, address, size, data):
        if self.watchdog_interrupts() and not self.in_irq:
            return self.interrupt(1, address)
        if self.now >= self.until:
            uc.emu_stop()
            return
        while self.due(self.next_tick):
            pass
        self.now = max(self.now, self.next_tick)
        self.tick(address + 2)

    def busy(self, uc, address, size, data):
        if address >= RETURN:
            return
        self.now += size / 2 * 1.5 / 11059200
        if self.watchdog_interrupts() and not self.in_irq \
                and not uc.reg_read(UC_ARM_REG_XPSR) & 0x0600FC00:
            return self.interrupt(1, address)
        while self.due(self.now):
            pass
        if self.next_tick and self.now >= self.next_tick and not self.in_irq \
                and not uc.reg_read(UC_ARM_REG_XPSR) & 0x0600FC00:
            self.tick(address)

    def pending(self):
        return None
