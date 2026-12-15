"""Tests stu-flash.py against a simulated USB chip and Nuvoton bootloader."""
import hashlib
import importlib.util
import pathlib
import socket
import struct
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('stu_flash', ROOT / 'tools/stu-flash.py')
fl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fl)
IMAGE = (ROOT / 'rust/STU_V200.bin').read_bytes()

KNOWN = {0, fl.CONNECT, fl.SYNC, fl.GET_VERSION, fl.GET_DEVICE_ID, fl.READ_CONFIG, fl.UPDATE_APROM,
         fl.UPDATE_DATA, fl.RESEND}


class FakeStu(threading.Thread):
    """Answers like the ISP bootloader. damage: numbers of packets to corrupt once."""

    def __init__(self, sock, damage=(), die_after=None, device=0x5803, flip=None, slow=0,
                 stale=False):
        super().__init__(daemon=True)
        self.sock, self.damage, self.die_after = sock, set(damage), die_after
        self.device, self.flip, self.slow = device, flip, slow
        self.flash, self.order, self.gpio, self.running = {}, [], [], False
        self.stale = stale
        self.before_write, self.last = [], None
        self.packets, self.connected = 0, False
        self.to_firmware = b''

    def run(self):
        buffer = b''
        while report := self.sock.recv(64):
            assert len(report) == 17 and report[0] == 0
            body = report[1:]
            if body[0] == 0:
                assert body[5:7] == b'\xb3\x01'
                self.gpio.append(body[7])
                self.running = self.gpio[-4:] == [0x21, 0x31, 0x21, 0x61]
                buffer = b''
                continue
            assert body[0] <= 12
            if not self.running:
                self.to_firmware += body[1:1 + body[0]]
                continue
            buffer += body[1:1 + body[0]]
            if len(buffer) >= 64:
                packet, buffer = buffer[:64], buffer[64:]
                reply = self.handle(packet)
                if self.stale and self.packets == 1:
                    reply = struct.pack('<HxxI', 1, 99).ljust(64, b'\0') + reply
                for i in range(0, len(reply), 15):
                    part = reply[i:i + 15]
                    self.sock.send(bytes([len(part)]) + part.ljust(15, b'\0'))

    def handle(self, packet):
        self.packets += 1
        if self.die_after and self.packets > self.die_after:
            self.running = False
            return b''
        if self.packets in self.damage:
            packet = packet[:20] + bytes([packet[20] ^ 0x40]) + packet[21:]
        code, number = struct.unpack_from('<II', packet)
        data = b''
        if code not in KNOWN or (code != fl.CONNECT and not self.connected):
            return b''
        if code == fl.SYNC:
            assert struct.unpack_from('<I', packet, 8)[0] == number
        elif code == fl.CONNECT:
            time.sleep(self.slow)
            self.connected = True
        elif code == fl.GET_VERSION:
            data = b'\x23'
        elif code == fl.GET_DEVICE_ID:
            data = struct.pack('<I', self.device)
        elif code == fl.READ_CONFIG:
            data = struct.pack('<II', 0xFFBFFF7D, 0x1F000)
        elif code in (fl.UPDATE_APROM, fl.UPDATE_DATA):
            self.address, self.size = struct.unpack_from('<II', packet, 8)
            self.before_write.append(self.last)
            self.start, self.order = self.address, self.order + [code]
            self.store(packet[16:])
        elif code == fl.RESEND:
            self.address, self.size = self.undo
        elif code == 0:
            self.store(packet[8:])
        if code in (0, fl.UPDATE_APROM, fl.UPDATE_DATA) and self.size == 0:
            data = struct.pack('<H', sum(self.read(self.start, self.address)) & 0xFFFF)
        self.last = code, number
        return struct.pack('<HxxI', sum(packet) & 0xFFFF, number + 1) + data.ljust(56, b'\0')

    def store(self, data):
        self.undo = self.address, self.size
        data = data[:self.size]
        for i, byte in enumerate(data):
            self.flash[self.address + i] = byte ^ (self.address + i == self.flip)
        self.address += len(data)
        self.size -= len(data)

    def read(self, start, end):
        return bytes(self.flash.get(i, 0xFF) for i in range(start, end))


class FlashTest(unittest.TestCase):
    def setup_stu(self, **kwargs):
        host, device = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(host.close)
        stu = FakeStu(device, **kwargs)
        stu.start()
        self.sock = host
        return stu, fl.Bootloader(host.fileno(), pause=0)

    def check_flash(self, image):
        stu, loader = self.setup_stu()
        loader.enter(0)
        fl.flash(loader, image)
        self.assertEqual(stu.read(0, 0x4000), image)
        self.assertEqual(stu.read(0x1F000, 0x1F004), struct.pack('<I', sum(image)))
        self.assertEqual(stu.order, [fl.UPDATE_APROM, fl.UPDATE_DATA])
        self.assertEqual(len(stu.flash), 0x4004)
        self.assertEqual(stu.before_write, [(fl.SYNC, 1), (fl.SYNC, 1)])

    def test_images(self):
        for path, digest in (('firmware/STU_V102.bin', fl.ORIGINAL),
                             ('rust/STU_V200.bin', fl.RUST)):
            with self.subTest(path):
                if not (ROOT / path).exists():
                    self.skipTest("needs Asus's firmware, see tools/stu-original.py")
                image = (ROOT / path).read_bytes()
                self.assertEqual(hashlib.sha256(image).hexdigest(), digest)
                self.check_flash(image)

    def test_checksum_is_the_one_asus_ships(self):
        path = ROOT / 'firmware/STU_V102.bin'
        if not path.exists():
            self.skipTest("needs Asus's firmware, see tools/stu-original.py")
        # the content of STU_102cs.bin
        self.assertEqual(struct.pack('<I', sum(path.read_bytes())), b'\x15\xc6\x0a\x00')

    def test_damaged_packets_are_sent_again(self):
        stu, loader = self.setup_stu(damage=(20, 100, 150))
        loader.enter(0)
        fl.flash(loader, IMAGE)
        self.assertEqual(stu.read(0, 0x4000), IMAGE)

    def test_damaged_resend_request_stops_before_checksum(self):
        stu, loader = self.setup_stu(damage=(100, 101))
        loader.enter(0)
        with self.assertRaises(fl.FlashError):
            fl.flash(loader, IMAGE)
        self.assertEqual(stu.order, [fl.UPDATE_APROM])

    def test_bad_flash_cell_stops_before_checksum(self):
        stu, loader = self.setup_stu(flip=0x1234)
        loader.enter(0)
        with self.assertRaisesRegex(fl.FlashError, 'checksum of flash'):
            fl.flash(loader, IMAGE)
        self.assertEqual(stu.order, [fl.UPDATE_APROM])

    def test_interrupted_flash_can_be_repeated(self):
        fl.WRITE_TIMEOUT, saved = 0.2, fl.WRITE_TIMEOUT
        self.addCleanup(setattr, fl, 'WRITE_TIMEOUT', saved)
        stu, loader = self.setup_stu(die_after=100)
        loader.enter(0)
        with self.assertRaisesRegex(fl.FlashError, 'no reply'):
            fl.flash(loader, IMAGE)
        self.assertEqual(stu.order, [fl.UPDATE_APROM])
        stu.die_after = None
        loader.enter(0)
        fl.flash(loader, IMAGE)
        self.assertEqual(stu.read(0, 0x4000), IMAGE)

    def test_wrong_chip_is_not_written(self):
        stu, loader = self.setup_stu(device=0x1234)
        loader.enter(0)
        with self.assertRaisesRegex(fl.FlashError, 'not the bootloader'):
            fl.flash(loader, IMAGE)
        self.assertEqual(stu.flash, {})

    def test_bad_images_are_refused(self):
        for image in (b'', IMAGE[:-1], bytes(0x4000), b'\xff' * 0x4000):
            with self.assertRaises(fl.FlashError):
                fl.check_image(image)

    def test_slow_connect_is_sent_once(self):
        stu, loader = self.setup_stu(slow=1.5)
        loader.enter(0)
        self.assertEqual(loader.connect()[0], 0x23)
        self.assertEqual(stu.packets, 6)

    def test_stale_reply_is_ignored(self):
        stu, loader = self.setup_stu(stale=True)
        loader.enter(0)
        self.assertEqual(loader.connect()[0], 0x23)

    def test_no_bootloader(self):
        stu, loader = self.setup_stu()
        with self.assertRaisesRegex(fl.FlashError, 'no reply'):
            loader.connect(timeout=0.1)
        self.assertEqual(stu.packets, 0)

    def test_probe_writes_nothing(self):
        stu, loader = self.setup_stu()
        loader.enter(0)
        self.assertEqual(loader.connect(), (0x23, 0x5803, (0xFFBFFF7D, 0x1F000)))
        self.assertEqual(loader.identify(), (0x23, 0x5803, (0xFFBFFF7D, 0x1F000)))
        self.assertEqual(stu.flash, {})

    def test_firmware_is_told_to_stop_its_watchdog(self):
        stu, loader = self.setup_stu()
        loader.enter(0)
        loader.connect()
        frame = stu.to_firmware
        self.assertEqual((len(frame), frame[0], frame[3:11]), (15, 0xC5, b'\x0c\x06UPDATE'))
        self.assertEqual(sum(frame[2:11]) & 0xFF, frame[1])


if __name__ == '__main__':
    unittest.main()
