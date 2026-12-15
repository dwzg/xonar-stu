"""Asus's firmware V1.02 in the emulator: its fault, and what the Rust firmware is
compared with.

Needs the unicorn module, and Asus's firmware: see tools/stu-original.py. Without
the latter everything here is skipped.
"""
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
from stu_emu import USB_STATUS, Stu  # noqa: E402



def image(path):
    path = HERE.parent / path
    return path.read_bytes() if path.exists() else None


ORIGINAL = image('firmware/STU_V102.bin')
needs_asus = unittest.skipUnless(ORIGINAL, "needs Asus's firmware, see tools/stu-original.py")
RATES = (44100, 48000, 88200, 96000, 176400, 192000)


def group(rate):
    return 48000 if rate <= 48000 else 96000 if rate <= 96000 else 192000


def double_change(image, gap, **kwargs):
    stu = Stu(image, **kwargs)
    stu.at(20, stu.set_rate, 192000)
    stu.at(20 + gap, stu.set_rate, 48000)
    return stu.run(30)


@needs_asus
class RateTest(unittest.TestCase):
    def good(self, stu):
        self.assertEqual((stu.mode, stu.muted), (group(stu.rate), False))

    def test_original_shows_the_fault(self):
        for gap in (0.5, 0.9, 1.3):  # wrong on the real device too
            stu = double_change(ORIGINAL, gap)
            self.assertEqual((stu.mode, stu.muted), (192000, False))
            for rate in (96000, 48000):
                stu.set_rate(rate)
                self.assertEqual(stu.run(stu.now + 10).mode, 192000)
        for gap in (2.3, 2.8, 3.8):  # right on the real device too
            self.good(double_change(ORIGINAL, gap))

    def test_power_on(self):
        """The computer sets 192 kHz and then 48 kHz while the firmware starts."""
        failed = 0
        for start in range(0, 80, 4):
            for gap in (0.1, 0.5, 1, 2):
                stu = Stu(ORIGINAL, rate=None)
                stu.at(start / 10, stu.set_rate, 192000)
                stu.at(start / 10 + gap, stu.set_rate, 48000)
                stu.run(25)
                failed += (stu.mode, stu.muted) != (48000, False)
        self.assertGreater(failed, 0)
        print(f'\npower-on: original wrong in {failed} of 80 cases')

    def test_settles(self):
        """No endless setup: after one change the chips are left alone."""
        stu = Stu(ORIGINAL)
        stu.at(20, stu.set_rate, 96000)
        stu.run(30)
        writes, reads = len(stu.log), stu.reads
        stu.run(120)
        self.assertEqual((len(stu.log), stu.reads), (writes, reads))



@needs_asus
class OriginalTest(unittest.TestCase):
    def test_commands_of_the_rust_firmware_do_nothing(self):
        stu = Stu(ORIGINAL).run(12)
        count, leds = len(stu.log), stu.leds
        for code, data in ((9, b''), (10, b'\x1e'), (12, b'UPDATE')):
            stu.tx = b''
            stu.command(code, data)
            stu.run(stu.now + 3)
            self.assertEqual(stu.tx, b'')  # no answer at all
        stu.command(6)
        self.assertEqual(stu.run(stu.now + 2).tx[3:5], b'\x06\x02')
        self.assertEqual((len(stu.log), stu.leds), (count, leds))

    def test_bit_perfect_led_stays_on(self):
        """Why stu-mcu.py only uses the LED with the Rust firmware."""
        stu = Stu(ORIGINAL).run(20)
        self.assertEqual(stu.leds & 0x40, 0)
        stu.pin(0, USB_STATUS, 1)
        self.assertEqual(stu.run(26).leds & 0x40, 0x40)
        stu.pin(0, USB_STATUS, 0)
        self.assertEqual(stu.run(40).leds & 0x40, 0x40)

    def test_version(self):
        stu = Stu(ORIGINAL).run(12)
        stu.command(6)
        stu.run(14)
        self.assertEqual((stu.tx[0], stu.tx[3:7]), (0xC5, b'\x06\x02\x01\x02'))


if __name__ == '__main__':
    unittest.main()
