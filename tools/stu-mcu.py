#!/usr/bin/env python3
"""Repair the Xonar Essence STU's "noise instead of music" state over USB HID.

The STU's controller (firmware V1.02) sets the DAC and clock chip up for the
sample rate. While it does so (about 2 s, longer after power-on) it loses the
USB chip's next "rate changed" signal, and then never gets another one: it
stays in the old rate's mode and music turns into noise. Selecting the USB
input again makes it read the current rate and recover.

    stu-mcu.py status   show the mode and whether it fits the running stream
    stu-mcu.py resync   select the USB input again (about 2 s of silence)
    stu-mcu.py auto     after connect: wait for the controller, resync if needed
    stu-mcu.py led      run by stu-led.socket: light the BIT PERFECT LED on request

A frame to the controller is 15 bytes: C5, checksum, 0, command, length, data.
It goes out in HID reports of [length <= 12][bytes]. Only these commands are
used: 1 = select input, 5 = read I2C register, 6 = version, and with the Rust
firmware 9 = diagnostics and 10 = the clock chip's counters.
Never send the updater's 00 00 00 00 00 B3 01 xx reports: they switch the
controller into its firmware update mode.
"""
import fcntl
import glob
import os
import pathlib
import re
import select
import signal
import socket
import struct
import sys
import time

SELECT_INPUT, READ_I2C, VERSION, DIAGNOSTICS, CLOCK_REPAIRS = 1, 5, 6, 9, 10
USB = 1
ORIGINAL = b'\x01\x02'  # the version that needs the repair
RUST = b'\x02\x00'  # and later
CAUSES = ('power-on', 'reset pin', 'WATCHDOG (hardware)', 'low voltage', 'low voltage',
          'FIRMWARE ERROR', 'WATCHDOG')
BOOT_SECONDS = 12  # the controller needs about 8 s after power-on
USBDEVFS_CONTROL = 0xC0185500  # on 64-bit Linux
BIT_PERFECT_REQUEST = 7
IDLE_SECONDS, RETRY_SECONDS = 120, 5
# (clock chip divider, DAC oversampling) the firmware sets for each rate class
MODES = {(0x10, 2): '44.1/48 kHz', (0x08, 0): '88.2/96 kHz', (0x08, 1): '176.4/192 kHz'}


class StuError(SystemExit):
    """Ends the program, unlike a stop signal not a service that goes on without the STU."""


def find():
    for path in glob.glob('/sys/class/hidraw/hidraw*'):
        with open(path + '/device/uevent') as f:
            if '00000B05:000017CD' in f.read().upper():
                return '/dev/' + os.path.basename(path)
    raise StuError('Xonar Essence STU not found')


def command(fd, cmd, data=b'', timeout=1.5):
    """Send a command, again if the reply is damaged. All commands used can be repeated."""
    for _ in range(4):
        reply = exchange(fd, cmd, data, timeout)
        if (len(reply) == 15 and reply[0] == 0xC5 and reply[3] == cmd
                and sum(reply[2:5 + reply[4]]) & 0xFF == reply[1]):
            return reply[5:5 + reply[4]]
        time.sleep(0.5)
    raise StuError(f'no valid reply to command {cmd}: {reply.hex(" ") or "nothing"}')


def exchange(fd, cmd, data, timeout):
    frame = bytearray(15)
    frame[0], frame[3], frame[4] = 0xC5, cmd, len(data)
    frame[5:5 + len(data)] = data
    frame[1] = sum(frame[2:5 + len(data)]) & 0xFF
    while select.select([fd], [], [], 0)[0]:
        os.read(fd, 64)
    for i in (0, 12):
        part = bytes(frame[i:i + 12])
        os.write(fd, bytes([0, len(part)]) + part.ljust(15, b'\0'))
        time.sleep(0.05)
    reply, end = b'', time.monotonic() + timeout
    while len(reply) < 15 and time.monotonic() < end:
        if select.select([fd], [], [], 0.1)[0]:
            report = os.read(fd, 64)
            reply += report[1:1 + report[0]]
    return reply


def mode(fd):
    return (command(fd, READ_I2C, bytes([0x9C, 0x16]))[0],
            command(fd, READ_I2C, bytes([0x98, 0x14]))[0])


def usb_selected(fd):
    """False while the STU plays S/PDIF, where selecting USB would interrupt it."""
    return command(fd, READ_I2C, bytes([0x80, 0x6B]))[0] in (0x44, 0x22)


def stream_rate():
    try:
        with open('/proc/asound/STU/pcm0p/sub0/hw_params') as f:
            found = re.search(r'^rate: (\d+)', f.read(), re.M)
    except FileNotFoundError:
        return None
    return int(found[1]) if found else None


def fits(current, rate):
    wanted = (0x10, 2) if rate <= 48000 else (0x08, 0) if rate <= 96000 else (0x08, 1)
    return current == wanted


def resync(fd):
    if command(fd, SELECT_INPUT, bytes([USB]), timeout=8) != b'\x5a':
        raise StuError('the controller refused to select USB')


def diagnostics(fd):
    causes, ticks, setups, during, failures = struct.unpack('<BIHHB', command(fd, DIAGNOSTICS))
    names = dict.fromkeys(name for bit, name in enumerate(CAUSES) if causes >> bit & 1)
    minutes = ticks // 12000
    return (f'running for {minutes // 1440} d {minutes // 60 % 24} h {minutes % 60} min, '
            f'started by: {", ".join(names) or "power-on"}\n'
            f'{setups} setups, {during} rate changes during one (missed by Asus\'s firmware), '
            f'{failures}{"+" if failures == 255 else ""} failed I2C transfers')


def show_bit_perfect(on):
    """Tell the USB chip what Asus's Windows driver tells it when ASIO starts or stops.

    The USB chip passes it on to the controller. Returns whether that is done: not if
    another program uses the STU, it may be flashing.
    """
    path = find()
    with open(path, 'r+b', buffering=0) as hid:
        try:
            fcntl.flock(hid, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if command(hid.fileno(), VERSION) < RUST:
            # Asus's firmware never switches the LED off again, and interrupts the music
            raise StuError('the LED needs the Rust firmware')
        with open(usb_device(path), 'r+b', buffering=0) as usb:
            # to the device, vendor request, without data
            request = struct.pack('@BBHHHIP', 0x40, BIT_PERFECT_REQUEST, on, 0, 0, 1000, 0)
            fcntl.ioctl(usb, USBDEVFS_CONTROL, request)
    return True


def usb_device(hidraw):
    """The USB device that a /dev/hidraw* belongs to."""
    path = pathlib.Path('/sys/class/hidraw', os.path.basename(hidraw), 'device').resolve()
    path = next(p for p in path.parents if (p / 'busnum').exists())
    bus, device = (int((path / name).read_text()) for name in ('busnum', 'devnum'))
    return f'/dev/bus/usb/{bus:03}/{device:03}'


def led():
    """Takes datagrams of one byte: light the LED for so many seconds, 0 = off.

    Ends when there are none for a while, and never leaves the LED on.
    """
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    requests = socket.socket(fileno=3)  # from systemd
    off_at = None  # when to switch the LED off, None: it is off
    try:
        while True:
            requests.settimeout(IDLE_SECONDS if off_at is None
                                else max(0.01, off_at - time.monotonic()))
            try:
                data = requests.recv(16)
            except TimeoutError:
                if off_at is None:
                    return
                data = b'\0'
            if len(data) != 1:
                continue
            seconds = data[0]
            try:
                if seconds:
                    # also if it is on: the STU may have been switched off and on
                    if show_bit_perfect(True):
                        off_at = time.monotonic() + seconds
                elif off_at is not None:
                    off_at = None if show_bit_perfect(False) else time.monotonic() + RETRY_SECONDS
            except (OSError, StuError) as e:  # not connected, or not the right firmware
                print(e, flush=True)
                if not seconds:
                    off_at = None
    finally:
        if off_at is not None:
            show_bit_perfect(False)


def main():
    action = sys.argv[1] if len(sys.argv) == 2 else ''
    if action not in ('status', 'resync', 'auto', 'led'):
        sys.exit(__doc__)
    if action == 'led':
        return led()
    if action == 'auto':
        time.sleep(BOOT_SECONDS)
    fd = os.open(find(), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)  # two programs at once would mix up their messages
    if not usb_selected(fd):
        print('S/PDIF input is selected, nothing to do')
        return
    version = command(fd, VERSION)
    rate, current = stream_rate(), mode(fd)
    verdict = 'no stream' if rate is None else 'ok' if fits(current, rate) else 'WRONG MODE'
    name = f'V{version[0]}.{version[1]:02}'
    print(f'firmware: {name}, stream: {rate or "-"}, '
          f'controller: {MODES.get(current, current)}, {verdict}')
    if action == 'status' and version >= RUST:
        print(diagnostics(fd))
        data = command(fd, CLOCK_REPAIRS)  # FF from builds without the clock's counters
        if len(data) == 6:
            repairs, relocks, unchanged = struct.unpack('<HHH', data)
            print(f'{relocks} relocks of the clock chip after the first stream, {repairs} bad '
                  f'locks repaired by the watch, {unchanged} "rate changed" signals without '
                  'a new rate')
    if action == 'resync' or (action == 'auto' and verdict != 'ok' and version == ORIGINAL):
        resync(fd)
        print(f'resynced, controller: {MODES.get(mode(fd), "unknown")}')


if __name__ == '__main__':
    main()
