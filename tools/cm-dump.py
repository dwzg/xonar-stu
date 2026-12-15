#!/usr/bin/env python3
"""Read the firmware of the Xonar Essence STU's USB chip (C-Media CM6631A).

    cm-dump.py plan          print the transfers of a window; touches nothing
    cm-dump.py probe         read the flash controller's status register once
    cm-dump.py regs          read the chip registers below once each, no bypass
    cm-dump.py clock60 VALUE write register 60 alone, the clock's MCLK ratio and a
                             flag: 92 (as after power-on), B2 (MCLK 256 fs, as a
                             stream at 48 kHz sets it) or 82 (only the flag)
    cm-dump.py dump FILE [--size N] [--windows N] [--pause S]
                             read the flash from 0 to N (default 0x10000) into
                             FILE.partial, resuming where it stopped; when it is
                             complete, reset the 8051 and rename it to FILE.
                             Dump twice into two files and compare them.
                             When the chip resets itself, it waits for it and
                             reads the window again.

The CM6631A runs its 8051 code from an external flash (EN39LV010). Its USB
hardware, not that code, answers four vendor requests to the device. C-Media's
FWUpdate.exe uses them; its loader spins in place without a signature at 0x2026,
and the tool still flashes the chip in that state:

  40 01  write a controller register: wValue = register, data
  C0 02  read a controller register:  wValue = register, 1 byte
  40 03  bus cycle to the flash:      wValue = flash address, data   NEVER SENT HERE
  40 05  wValue 0: bypass the 8051 (wIndex 1 on, 0 off); wValue 1: reset it

The registers: 88/89 flash address, 8A data read, 8C control (28 before access,
43 start a read cycle, bit 0 busy; A8 before programming, never written here).
Besides the register writes of `clock60` (register 60 only, three values), this tool
repeats FWUpdate.exe's read and nothing else: bypass on, 8C = 28,
per byte {88 = address, 8C = 43, poll 8C, read 8A}, bypass off, reset the 8051.
Unlike FWUpdate.exe, it reads in windows of 256 bytes, each ending with 8C = 28
(its value at rest) and bypass off: in one long bypass, the STU's USB chip reset
itself after 1 to 2 KB. With windows, a window fails at random, maybe one in five:
the chip resets itself and connects anew, and the tool reads that window again. Request 3, the only one that drives a write cycle, is not
in the allowlist, and the flash ignores a program or erase without its unlock
cycles anyway.

The dump stops the STU's audio: the USB chip resets and connects anew. Run it
only with nothing playing. It needs write access to the USB device node (sudo).
"""
import ctypes
import fcntl
import glob
import hashlib
import os
import struct
import sys
import time

VID, PID = '0b05', '17cd'  # the STU, never any other C-Media device
OUT, IN = 0x40, 0xC0  # vendor request to the device
WRITE_REG, READ_REG, BYPASS = 1, 2, 5
ADDRESS, DATA, CONTROL = 0x88, 0x8A, 0x8C
PREPARE, READ_CYCLE, BUSY = 0x28, 0x43, 0x01
TIMEOUT_MS = 1000
POLLS = 100
WINDOW = 256  # bytes per bypass: the chip reset itself after 1 to 2 KB in one
RESETS = 150  # self-resets of the USB chip one run may cost
FAILS = 5  # failures of the same window in a row
SETTLE = 5  # seconds to wait after a failure before looking for the chip again
PAUSE = 3  # seconds for the 8051 to run between windows: 0.5 was too short

# Every transfer this tool may send: (type, request, wValue, wIndex) -> allowed data.
# None: an IN transfer of 1 byte. 'address': two bytes, any flash address.
ALLOWED = {
    (OUT, BYPASS, 0, 1): b'',  # bypass the 8051
    (OUT, BYPASS, 0, 0): b'',  # stop bypassing it
    (OUT, BYPASS, 1, 1): b'',  # hold the 8051 in reset
    (OUT, BYPASS, 1, 0): b'',  # release it
    (OUT, WRITE_REG, CONTROL, 0): (bytes([PREPARE]), bytes([READ_CYCLE])),
    (OUT, WRITE_REG, ADDRESS, 0): 'address',
    (IN, READ_REG, CONTROL, 0): None,
    (IN, READ_REG, DATA, 0): None,
}

# Chip registers the firmware programs, for `regs`: name, and the value its boot
# code writes, where it writes a constant. Reading them changes nothing in it.
REGISTERS = {
    0x08: ('playback endpoint 05: rate << 3 | format bits 2-1 | stream bit 0, '
           'the status the controller reads', None),
    0x09: ('second status byte', None),
    0x16: ('set at boot: C0 or 00', None),
    0x18: ('set at boot (2 bytes)', None),
    0x19: ('', None),
    0x1A: ('clock, set by the playback setup', None),
    0x29: ('set at boot', 0x26),
    0x2E: ('set at boot', 0xCD),
    0x60: ('clock, 2 bytes, set by the playback setup', None),
    0x61: ('', None),
    0x6D: ('set at boot', 0x10),
    0x73: ('clock select per rate, set by the playback setup', None),
    0x74: ('', None),
    0xB2: ('bit 7: XGPIO_7, rate changed', None),
    0xB3: ('GPIO outputs', None),
    0xC0: ('set at boot', 0x01),
    0xC1: ('clock, set by the playback setup', None),
    0xE6: ('set at boot', 0x40),
    0xFC: ('set at boot', 0xB8),
}
ALLOWED.update({(IN, READ_REG, r, 0): None for r in REGISTERS})

# The one register write besides the flash controller's: the clock's register 60, with the
# values its firmware's playback setup writes for 48 kHz in parts. Nothing else.
CLOCK_60 = (0x92, 0xB2, 0x82)
ALLOWED[(OUT, WRITE_REG, 0x60, 0)] = tuple(bytes([v]) for v in CLOCK_60)


def check(rtype, request, value, index, data):
    """Refuse anything that is not one of FWUpdate.exe's read transfers."""
    key = (rtype, request, value, index)
    if request == 3 or key not in ALLOWED:
        raise SystemExit(f'refused: transfer {key} is not in the allowlist')
    allowed = ALLOWED[key]
    if allowed is None:
        ok = rtype == IN and data is None
    elif allowed == 'address':
        ok = isinstance(data, bytes) and len(data) == 2
    elif isinstance(allowed, tuple):
        ok = data in allowed
    else:
        ok = data == allowed
    if not ok:
        raise SystemExit(f'refused: data {data!r} for transfer {key}')


class Ctrl(ctypes.Structure):  # struct usbdevfs_ctrltransfer
    _fields_ = [('bRequestType', ctypes.c_uint8), ('bRequest', ctypes.c_uint8),
                ('wValue', ctypes.c_uint16), ('wIndex', ctypes.c_uint16),
                ('wLength', ctypes.c_uint16), ('timeout', ctypes.c_uint32),
                ('data', ctypes.c_void_p)]


USBDEVFS_CONTROL = (3 << 30) | (ctypes.sizeof(Ctrl) << 16) | (ord('U') << 8) | 0


class Device:
    def __init__(self, path, log=None):
        self.fd = None if log is not None else os.open(path, os.O_RDWR)
        self.log = log
        self.sent = 0

    def transfer(self, rtype, request, value, index=0, data=None):
        check(rtype, request, value, index, data)
        self.sent += 1
        if self.log is not None:
            self.log.append((rtype, request, value, index, data))
            return 0
        length = 1 if data is None else len(data)
        buf = ctypes.create_string_buffer(data or b'\0', max(length, 1))
        c = Ctrl(rtype, request, value, index, length, TIMEOUT_MS,
                 ctypes.cast(buf, ctypes.c_void_p))
        n = fcntl.ioctl(self.fd, USBDEVFS_CONTROL, c)
        if data is None:
            if n != 1:
                raise OSError(f'read of register {value:02X} returned {n} bytes')
            return buf.raw[0]
        return 0

    def write_reg(self, reg, data):
        self.transfer(OUT, WRITE_REG, reg, 0, data)

    def read_reg(self, reg):
        return self.transfer(IN, READ_REG, reg)

    def read_byte(self, address):
        self.write_reg(ADDRESS, struct.pack('<H', address))
        self.write_reg(CONTROL, bytes([READ_CYCLE]))
        for _ in range(POLLS):
            if not self.read_reg(CONTROL) & BUSY or self.log is not None:
                return self.read_reg(DATA)
        raise OSError(f'flash controller busy at {address:04X}')

    def window(self, start, count):
        """Read `count` bytes in one short bypass and hand the flash back."""
        data = bytearray()
        self.transfer(OUT, BYPASS, 0, 1, b'')
        try:
            self.write_reg(CONTROL, bytes([PREPARE]))
            for address in range(start, start + count):
                data.append(self.read_byte(address))
            self.write_reg(CONTROL, bytes([PREPARE]))  # its value at rest, as probed
        finally:
            try:
                self.transfer(OUT, BYPASS, 0, 0, b'')
            except OSError as e:
                print(f'turning the bypass off failed: {e}', file=sys.stderr)
        return bytes(data)

    def reset_8051(self):
        """As FWUpdate.exe ends: the 8051 starts its code anew."""
        self.transfer(OUT, BYPASS, 1, 1, b'')
        if self.log is None:
            time.sleep(0.1)
        self.transfer(OUT, BYPASS, 1, 0, b'')


def find_stu():
    for dev in glob.glob('/sys/bus/usb/devices/*'):
        try:
            ids = [open(f'{dev}/{f}').read().strip() for f in ('idVendor', 'idProduct')]
            if ids == [VID, PID]:
                bus, num = (int(open(f'{dev}/{f}').read()) for f in ('busnum', 'devnum'))
                return f'/dev/bus/usb/{bus:03d}/{num:03d}'
        except OSError:
            continue
    raise SystemExit(f'no device {VID}:{PID} (Xonar Essence STU) connected')


def idle():
    try:
        return open('/proc/asound/STU/pcm0p/sub0/status').read().strip() == 'closed'
    except OSError:
        return True  # not connected: nothing plays on it


def require_idle():
    if not idle():
        raise SystemExit('the STU is playing: stop all playback first')


def wait_idle(timeout):
    """PipeWire runs the STU for a few seconds after it connects."""
    end = time.monotonic() + timeout
    while not idle():
        if time.monotonic() > end:
            raise SystemExit('the STU is playing: stopped; run the same command to go on')
        time.sleep(1)


def reconnect(dev):
    """After the chip reset itself: wait until it is back, idle and settled."""
    try:
        os.close(dev.fd)
    except OSError:
        pass
    end = time.monotonic() + 60
    while True:
        time.sleep(SETTLE)
        try:
            path = find_stu()
        except SystemExit:
            if time.monotonic() > end:
                raise SystemExit('the STU did not come back within 60 s')
            continue
        wait_idle(60)
        return Device(path)


def option(argv, name, default):
    if name in argv:
        i = argv.index(name)
        value = type(default)(argv[i + 1]) if isinstance(default, float) else int(argv[i + 1], 0)
        del argv[i:i + 2]
        return value
    return default


def main(argv):
    argv = list(argv)
    size = option(argv, '--size', 0x10000)
    windows = option(argv, '--windows', None)
    pause = option(argv, '--pause', PAUSE)
    if len(argv) < 2 or argv[1] not in ('plan', 'probe', 'regs', 'clock60', 'dump'):
        raise SystemExit(__doc__)
    if not 0 < size <= 0x10000:
        raise SystemExit('--size must be 1 to 0x10000: the address register has 16 bits')
    cmd = argv[1]
    if cmd == 'plan':
        log = []
        dev = Device(None, log)
        dev.window(0, 2)
        dev.reset_8051()
        for rtype, request, value, index, data in log:
            d = 'IN 1 byte' if data is None else data.hex(' ') or '-'
            print(f'{rtype:02X} {request:02X}  wValue {value:04X}  wIndex {index:04X}  {d}')
        print(f'a window of 2 bytes, then the reset at the end of a dump: {len(log)} transfers')
        return
    require_idle()
    dev = Device(find_stu())
    if cmd == 'probe':
        print(f'control register 8C = {dev.read_reg(CONTROL):02X}')
        return
    if cmd == 'regs':
        for reg, (name, boot) in REGISTERS.items():
            value = dev.read_reg(reg)
            mark = '' if boot is None else (' (as at boot)' if value == boot
                                             else f' (boot writes {boot:02X})')
            print(f'{reg:02X} = {value:02X}{mark}  {name}')
        return
    if len(argv) < 3:
        raise SystemExit(__doc__)
    if cmd == 'clock60':
        value = int(argv[2], 16)
        if value not in CLOCK_60:
            raise SystemExit(f'register 60 takes only {", ".join(f"{v:02X}" for v in CLOCK_60)} here')
        before = dev.read_reg(0x60)
        dev.write_reg(0x60, bytes([value]))
        print(f'register 60: {before:02X} -> {value:02X}, reads back {dev.read_reg(0x60):02X}')
        return
    out, partial = argv[2], argv[2] + '.partial'
    if os.path.exists(out):
        raise SystemExit(f'{out} exists')
    done = os.path.getsize(partial) if os.path.exists(partial) else 0
    print(f'{partial}: {done:#07x} bytes read before, going on to {size:#07x}')
    with open(partial, 'ab') as f:
        n = resets = failed = 0
        while done < size and (windows is None or n < windows):
            count = min(WINDOW, size - done)
            wait_idle(30)
            t = time.monotonic()
            try:
                data = dev.window(done, count)
            except OSError as e:
                resets, failed = resets + 1, failed + 1
                print(f'window at {done:#07x} failed after {time.monotonic() - t:.2f} s: {e}; '
                      f'reset {resets}', flush=True)
                if resets > RESETS or failed > FAILS:
                    raise SystemExit(f'too many failures; {done:#07x} bytes kept, '
                                     'run the same command to go on')
                dev = reconnect(dev)
                continue
            failed = 0
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            done, n = done + count, n + 1
            print(f'{done:#07x} of {size:#07x}: window in {time.monotonic() - t:.2f} s',
                  flush=True)
            time.sleep(pause)
    if done < size:
        print(f'stopped after {n} windows, as asked; the 8051 was not reset')
        return
    print(f'complete; the USB chip reset itself {resets} times on the way')
    dev.reset_8051()
    os.rename(partial, out)
    image = open(out, 'rb').read()
    print(f'{out}: {size} bytes, sha256 {hashlib.sha256(image).hexdigest()}')
    sig = image[0x2026:0x2028].hex() if size >= 0x2028 else '-'
    print(f'reset vector {image[:3].hex()}, signature at 2026: {sig} (55aa = application)')


if __name__ == '__main__':
    main(sys.argv)
