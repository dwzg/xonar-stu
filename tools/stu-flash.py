#!/usr/bin/env python3
"""Flash the Xonar Essence STU's controller (Nuvoton M05x) from Linux.

    stu-flash.py probe [WAIT]   enter update mode and read IDs, writes nothing;
                                again after WAIT seconds, to see that it stays there
    stu-flash.py flash IMAGE    write a 16 KB image and its boot checksum

Both stop the STU's audio until it is power-cycled. Follows the order and timing
of Asus's STU_FW_Update_V102.exe, which speaks Nuvoton's ISP protocol:

  packet to bootloader:  u32 command, u32 number, 56 bytes of data
  packet to host:        u16 byte sum of the packet, u16 -, u32 number + 1, data

The checksum at 0x1F000 is written last. The bootloader is never written.
"""
import fcntl
import glob
import hashlib
import os
import select
import struct
import sys
import time

UPDATE_APROM, READ_CONFIG, SYNC, GET_VERSION = 0xA0, 0xA2, 0xA4, 0xA6
RUN_APROM, CONNECT, GET_DEVICE_ID = 0xAB, 0xAE, 0xB1
UPDATE_DATA, GET_CHECKSUM, RESEND = 0xC3, 0xC8, 0xFF

IMAGE_SIZE = 0x4000
CHECKSUM_ADDRESS = 0x1F000
WRITE_TIMEOUT = 80.0  # as in Asus's updater
DEVICES = {0x5400: 'M054LAN', 0x5803: 'M058ZAN'}
BOOTLOADER = 0x23
ORIGINAL = '5c9879d8c673f110ce17c5c8746e7d48fc27e57b77bf57422728e0c638542678'
RUST = '0fdc2314aa228080927049a42867f15c6b1ee8db83e2ae407d83cb9a065dbf26'  # rust/image.py prints it
# USB chip GPIO states the updater uses to start the bootloader, with waits
ENTER_UPDATE_MODE = ((0x21, 0.01), (0x31, 0.2), (0x21, 0.2), (0x61, 2.0))


class FlashError(Exception):
    pass


class Corrupt(FlashError):
    pass


def find():
    for path in glob.glob('/sys/class/hidraw/hidraw*'):
        with open(path + '/device/uevent') as f:
            if '00000B05:000017CD' in f.read().upper():
                return '/dev/' + os.path.basename(path)
    raise FlashError('Xonar Essence STU not found')


class Bootloader:
    def __init__(self, fd, pause=0.05):
        self.fd, self.pause, self.number = fd, pause, 1

    def report(self, data):
        if os.write(self.fd, b'\0' + data.ljust(16, b'\0')) != 17:
            raise FlashError('short HID write')

    def prepare(self):
        """Tell the Rust firmware to stop its watchdog, which might otherwise
        interrupt the bootloader. Asus's firmware ignores this."""
        frame = bytearray(b'\xC5\0\0\x0C\x06UPDATE'.ljust(15, b'\0'))
        frame[1] = sum(frame[2:]) & 0xFF
        for part in (frame[:12], frame[12:]):
            self.report(bytes([len(part)]) + part)
            time.sleep(0.05)

    def enter(self, speed=1.0):
        self.prepare()
        time.sleep(0.2 * speed)
        for value, wait in ENTER_UPDATE_MODE:
            self.report(bytes([0, 0, 0, 0, 0, 0xB3, 0x01, value]))
            time.sleep(wait * speed)

    def drain(self):
        while select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 64)

    def command(self, code, data=b'', timeout=5.0):
        packet = struct.pack('<II', code, self.number) + data.ljust(56, b'\0')
        self.drain()
        for i in range(0, 64, 12):
            if i:
                time.sleep(self.pause)
            part = packet[i:i + 12]
            self.report(bytes([len(part)]) + part)
        self.number += 1
        reply, end = b'', time.monotonic() + timeout
        while True:
            while len(reply) < 64:
                left = end - time.monotonic()
                if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                    raise FlashError(f'no reply to command {code:02X} '
                                     f'({len(reply)} of 64 bytes) {reply.hex(" ")}')
                got = os.read(self.fd, 64)
                if got[0] > 15:
                    raise FlashError(f'unexpected report {got.hex(" ")}')
                reply += got[1:1 + got[0]]
            checksum, number = struct.unpack_from('<HxxI', reply)
            if number == self.number:
                break
            # like Asus's updater: not the reply to this packet, wait for the next
            print(f'ignored reply number {number}, expected {self.number}')
            reply = reply[64:]
        self.number += 1
        if checksum != sum(packet) & 0xFFFF:
            raise Corrupt(f'packet {number} arrived damaged')
        return reply[8:]

    def connect(self, timeout=14.0):
        # The bootloader can take seconds to answer CONNECT. Sending it again
        # meanwhile would run into that, so wait as long as Asus's updater does.
        self.number = 1
        start = time.monotonic()
        self.command(CONNECT, timeout=timeout)
        print(f'bootloader answered after {time.monotonic() - start:.1f} s')
        time.sleep(0.1)
        self.number = 1
        try:
            self.command(SYNC, struct.pack('<I', self.number))
        except FlashError as e:
            print(f'first sync: {e}')
            self.command(SYNC, struct.pack('<I', self.number))
        self.command(SYNC, struct.pack('<I', self.number))
        return self.identify()

    def identify(self):
        version = self.command(GET_VERSION)[0]
        device, = struct.unpack_from('<I', self.command(GET_DEVICE_ID))
        config = struct.unpack_from('<II', self.command(READ_CONFIG))
        return version, device, config

    def write(self, code, address, data, progress=lambda done, size: None):
        size = len(data)
        part = data[:48]
        self.number = 1
        self.command(SYNC, struct.pack('<I', self.number))
        # no retry here: this packet erases, so its failure must stop everything
        reply = self.command(code, struct.pack('<II', address, size) + part, timeout=WRITE_TIMEOUT)
        done = len(part)
        while done < size:
            part = data[done:done + 56]
            for attempt in range(5):
                try:
                    reply = self.command(0, part, timeout=WRITE_TIMEOUT)
                    break
                except Corrupt:
                    self.command(RESEND)
            else:
                raise FlashError(f'giving up at byte {done}')
            done += len(part)
            progress(done, size)
        written, = struct.unpack_from('<H', reply)
        if written != sum(data) & 0xFFFF:
            raise FlashError(f'checksum of flash is {written:04X}, expected {sum(data) & 0xFFFF:04X}')


def check_image(data):
    if len(data) != IMAGE_SIZE:
        raise FlashError(f'the image has {len(data)} bytes, not {IMAGE_SIZE}')
    stack, reset = struct.unpack_from('<II', data)
    if not 0x20000000 < stack <= 0x20001000 or stack % 4:
        raise FlashError(f'bad initial stack pointer {stack:08X}')
    if not reset & 1 or not 0xC0 <= reset < len(data.rstrip(b'\0')):
        raise FlashError(f'bad reset vector {reset:08X}')


def check_chip(version, device, config):
    print(f'bootloader V{version >> 4}.{version & 15}, chip {DEVICES.get(device, "unknown")} '
          f'({device:08X}), config {config[0]:08X} {config[1]:08X}')
    print(f'  starts from: {"program" if config[0] & 0x80 else "bootloader"}, '
          f'read protection: {"off" if config[0] & 2 else "on"}')
    if version != BOOTLOADER or device not in DEVICES:
        raise FlashError('not the bootloader or chip Asus\'s updater expects')


def flash(loader, data):
    def progress(done, size):
        print(f'\r  {done * 100 // size:3} %', end='', flush=True)
    check_image(data)
    check_chip(*loader.connect())
    print('writing program')
    loader.write(UPDATE_APROM, 0, data, progress)
    print('\nwriting boot checksum')
    loader.write(UPDATE_DATA, CHECKSUM_ADDRESS, struct.pack('<I', sum(data)))


def main():
    args = sys.argv[1:]
    probe = args[:1] == ['probe'] and (len(args) == 1 or len(args) == 2 and args[1].isdecimal())
    if not probe and not (len(args) == 2 and args[0] == 'flash'):
        sys.exit(__doc__)
    try:
        data = None
        if args[0] == 'flash':
            with open(args[1], 'rb') as f:
                data = f.read()
            check_image(data)
            names = {ORIGINAL: 'Asus original V1.02', RUST: 'Rust firmware V2.00'}
            print('image:', names.get(hashlib.sha256(data).hexdigest(), 'UNKNOWN'))
            print('Headphones off, speakers off, and do not cut the power.')
            if input('Type "flash" to write it: ') != 'flash':
                sys.exit('nothing written')
        loader = Bootloader(os.open(find(), os.O_RDWR))
        fcntl.flock(loader.fd, fcntl.LOCK_EX)  # keeps stu-mcu out
        loader.enter()
        if data is None:
            found = loader.connect()
            check_chip(*found)
            if len(args) == 2:
                print(f'waiting for {args[1]} s')
                time.sleep(int(args[1]))
                if loader.identify() != found:
                    raise FlashError('the bootloader answers differently now')
                print('the bootloader is still there')
        else:
            flash(loader, data)
            print('done and verified')
        # no reply: the controller restarts into the program, the USB chip keeps running
        try:
            loader.command(RUN_APROM, timeout=0.2)
        except FlashError:
            pass
        print('The STU restarts by itself. Wait 10 seconds, then switch it off and on once.')
    except FlashError as e:
        sys.exit(f'\nfailed: {e}\nIf a write had started, leave the STU on and run this again.\n'
                 'Otherwise, or if that fails too, switch it off and on first.')


if __name__ == '__main__':
    main()
