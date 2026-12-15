"""Tests the Rust firmware in the emulator, mostly against Asus's original."""
import os
import pathlib
import random
import struct
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
import stu_emu  # noqa: E402
from stu_emu import (CS2000, P06, PCM9211, RATE_CHANGED, SOURCE_BUTTON, SPDIF_CHANGE,  # noqa: E402
                     SPDIF_ERROR, USB_STATUS, Restart, RustStu, Stu, WatchdogReset)
from test_original import ORIGINAL, RATES, group, needs_asus  # noqa: E402

RUST = pathlib.Path(os.environ.get('STU_IMAGE', HERE.parent / 'rust/STU_V200.bin')).read_bytes()
READY = 12
SPDIF_48K = 0x09


class OriginalByPins(Stu):
    """The original reading the simulated USB chip bit by bit."""

    def add_hooks(self):
        self.uc.hook_add(stu_emu.UC_HOOK_CODE, self.delay, begin=stu_emu.DELAY, end=stu_emu.DELAY)


def settings(chips):
    """The chips' registers without the clock chip's status: the firmware reads its
    sticky Unlock bit, which clears it, and Asus's firmware never reads it."""
    return {chip: {r: v for r, v in regs.items() if (chip, r) != (CS2000, 0x02)}
            for chip, regs in chips.items()}


def rust(**kwargs):
    stu = RustStu(RUST, **kwargs)
    stu.chips[PCM9211][0x38] = SPDIF_48K
    return stu


def press(stu, time, port=0, bit=SOURCE_BUTTON, length=0.15, bounce=True):
    """A press with bouncing contacts. The input button is low while pressed."""
    active = 0 if port == 0 else 1
    for start, level in ((time, active), (time + length, 1 - active)):
        for i in range(3 if bounce else 0):
            stu.at(start + i * 0.002, stu.pin, port, bit, level)
            stu.at(start + i * 0.002 + 0.001, stu.pin, port, bit, 1 - level)
        stu.at(start + 0.007, stu.pin, port, bit, level)


class ModelTest(unittest.TestCase):
    @needs_asus
    def test_original_reads_the_simulated_usb_chip(self):
        """Checks the simulation: Asus's code works with the real chip."""
        for rate in RATES:
            stu = OriginalByPins(ORIGINAL, rate=rate).run(READY)
            self.assertEqual((stu.mode, stu.muted, stu.bus.errors), (group(rate), False, []))
            self.assertGreater(stu.bus.transfers, 0)


class RateTest(unittest.TestCase):
    def good(self, stu):
        self.assertEqual((stu.mode, stu.muted), (group(stu.rate), False))
        self.assertEqual(stu.bus.errors, [])

    @needs_asus
    def test_every_rate_as_original(self):
        for rate in RATES:
            new, old = rust(rate=rate).run(READY), Stu(ORIGINAL, rate=rate)
            old.chips[PCM9211][0x38] = SPDIF_48K
            old.run(READY)
            self.good(new)
            self.assertEqual(settings(new.chips), settings(old.chips))
            self.assertEqual(new.leds, old.leds)

    def test_every_gap(self):
        for line in ('held', 'pulse'):
            for i in range(1, 120):
                stu = rust(line=line)
                stu.at(10, stu.set_rate, 192000)
                stu.at(10 + i / 100, stu.set_rate, 48000)
                with self.subTest(line=line, gap=i / 100):
                    self.good(stu.run(13))

    def test_power_on(self):
        for start in range(0, 80, 4):
            for gap in (0.1, 0.5, 1, 2):
                stu = rust(rate=None)
                stu.at(start / 10, stu.set_rate, 192000)
                stu.at(start / 10 + gap, stu.set_rate, 48000)
                with self.subTest(start=start / 10, gap=gap):
                    self.good(stu.run(14))

    def test_random(self):
        for seed in range(250):
            rng = random.Random(seed)
            stu = rust(rate=rng.choice(RATES + (None,)), line=rng.choice(('held', 'pulse')))
            time = 0
            for _ in range(rng.randrange(2, 25)):
                time += rng.choice((0.001, 0.01, 0.1, 0.5, 1)) * rng.random()
                stu.at(time, stu.set_rate, rng.choice(RATES + (None,)))
                if rng.random() < 0.3:
                    stu.at(time + rng.random(), stu.pulse, 0, rng.choice((USB_STATUS, P06)))
                if rng.random() < 0.3:
                    stu.at(time + rng.random(), stu.command, 5, b'\x9c\x16')
            stu.at(time + 0.1, stu.set_rate, rng.choice(RATES))
            with self.subTest(seed=seed):
                self.good(stu.run(max(time + 2, 5)))

    def test_muted_while_chips_change(self):
        for old in RATES:
            for new in RATES:
                stu = rust(rate=old).run(10)
                count = len(stu.log)
                stu.set_rate(new)
                stu.run(11)
                muted = False
                for _, chip, register, value in stu.log[count:]:
                    if (chip, register) == (PCM9211, 0x6A):
                        muted = value == 1
                    else:
                        self.assertTrue(muted or (chip, register, value) == (0x98, 0x12, 0x50))
                self.good(stu)

    def test_no_signal(self):
        stu = rust(rate=48000).run(10)
        stu.set_rate(None)
        self.assertTrue(stu.run(11).muted)
        count = len(stu.log)
        self.assertEqual(len(stu.run(20).log), count)
        stu.set_rate(96000)
        self.good(stu.run(21))

    def test_settles(self):
        stu = rust().run(10)
        before = len(stu.log), stu.reads
        self.assertEqual((len(stu.run(60).log), stu.reads), before)

    def test_usb_chip_that_comes_late(self):
        stu = rust()
        stu.usb_silent = True
        self.assertTrue(stu.run(20).muted)
        stu.usb_silent = False
        self.good(stu.run(21))

    def test_bus_errors(self):
        """Failed transfers are repeated, and never leave wrong chips unmuted."""
        for seed in range(60):
            rng = random.Random(seed)
            stu = rust()
            stu.bus_errors = lambda: rng.random() < 0.1
            for i in range(12):
                stu.at(8 + i, stu.set_rate, rng.choice(RATES))
            for i in range(8 * 4, 20 * 4):
                stu.run(i / 4 + 0.24)
                if not stu.muted and stu.now % 1 > 0.9:
                    with self.subTest(seed=seed, time=stu.now):
                        self.assertEqual(stu.mode, group(stu.rate))
            stu.bus_errors = None
            with self.subTest(seed=seed):
                self.good(stu.run(22))


class NoEdgesTest(unittest.TestCase):
    """The firmware also works if the chip does not latch edges while their
    interrupt is off, which the manual implies but nobody has tried."""

    def rust(self):
        stu = rust()
        stu.edges = False
        return stu

    def test_usb(self):
        for i in range(1, 60):
            stu = self.rust()
            stu.at(10, stu.set_rate, 192000)
            stu.at(10 + i / 50, stu.set_rate, 48000)
            with self.subTest(gap=i / 50):
                self.assertEqual((stu.run(13).mode, stu.muted), (48000, False))

    def test_change_during_setup_without_any_signal(self):
        """Only the second look after a setup can find this one."""
        stu = self.rust().run(10)
        count = len(stu.log)
        stu.set_rate(192000)
        while len(stu.log) < count + 5:
            self.assertLess(stu.now, 11)
            stu.run(stu.now + 0.005)
        stu.line = 'pulse'
        stu.pin(0, RATE_CHANGED, 0)
        stu.set_rate(48000)
        self.assertEqual((stu.run(12).mode, stu.muted), (48000, False))

    def test_spdif(self):
        stu = self.rust()
        press(stu, READY)
        self.assertFalse(stu.run(14).muted)
        stu.pin(0, SPDIF_ERROR, 1)
        self.assertTrue(stu.run(14.1).muted)
        stu.chips[PCM9211][0x38] = 0xC
        stu.pin(0, SPDIF_ERROR, 0)
        self.assertEqual((stu.run(15).muted, stu.chips[0x98][0x14]), (False, 0))


class AsioTest(unittest.TestCase):
    """ASIO raises the bit-perfect pin about when it changes the rate."""

    def play(self, stu, gap, until):
        stu.at(20, stu.pin, 0, USB_STATUS, 1)
        stu.at(20 + gap, stu.set_rate, 192000)
        stu.run(until)
        return (stu.mode, stu.muted, stu.leds & 0x40) == (192000, False, 0x40)

    @needs_asus
    def test_start_of_playback(self):
        failed = {}
        for name, make in (('original', lambda: Stu(ORIGINAL)), ('rust', rust)):
            failed[name] = sum(not self.play(make(), i / 20, 27) for i in range(1, 60))
        print(f'\nASIO start, wrong of 59: {failed}')
        self.assertGreater(failed['original'], 0)
        self.assertEqual(failed['rust'], 0)

    def test_led_goes_off(self):
        stu = rust()
        self.assertTrue(self.play(stu, 0.1, 22))
        stu.pin(0, USB_STATUS, 0)
        self.assertEqual(stu.run(22.1).leds & 0x40, 0)


class ControlTest(unittest.TestCase):
    @needs_asus
    def test_inputs_as_original(self):
        for presses in range(1, 6):
            new, old = rust(), Stu(ORIGINAL)
            old.chips[PCM9211][0x38] = SPDIF_48K
            for i in range(presses):
                press(new, READY + i * 5)
                old.at(READY + i * 5, old.pulse, 0, SOURCE_BUTTON, 0)
            new.run(READY + presses * 5), old.run(READY + presses * 5)
            self.assertEqual(settings(new.chips), settings(old.chips))
            self.assertEqual(new.leds, old.leds)
            self.assertEqual(new.out[3] & 4, old.out[3] & 4)
            self.assertEqual(new.flash, old.flash)

    def test_long_press_counts_once(self):
        stu = rust()
        press(stu, READY, length=3)
        self.assertEqual(stu.run(READY + 6).leds & 0xF, 2)

    def test_short_glitch_does_not_count(self):
        stu = rust()
        for i in range(20):
            stu.at(READY + i * 0.1, stu.pin, 0, SOURCE_BUTTON, 0)
            stu.at(READY + i * 0.1 + 0.012, stu.pin, 0, SOURCE_BUTTON, 1)
        self.assertEqual(stu.run(READY + 4).leds & 0xF, 1)

    def test_gain(self):
        stu = rust()
        stu.level[1][0] = 0
        self.assertEqual((stu.run(READY).out[1] & 4, stu.leds & 0x30), (0, 0x20))
        press(stu, READY, 1, 0)
        self.assertEqual((stu.run(READY + 1).out[1] & 4, stu.leds & 0x30), (4, 0x10))
        press(stu, READY + 1, 1, 0)
        self.assertEqual((stu.run(READY + 2).out[1] & 4, stu.leds & 0x30), (0, 0x20))

    def test_gain_is_never_high_by_accident(self):
        for start in (None, 0.5, 3, 8):
            stu = rust()
            stu.level[1][0] = 0
            if start:
                stu.at(start, stu.set_rate, 192000)
            stu.run(READY)
            first = next(t for t, port, value in stu.outputs if port == 1)
            self.assertLess(first, 0.01)
            self.assertFalse([o for o in stu.outputs if o[1] == 1 and o[2] & 4])

    @needs_asus
    def test_settings_survive_a_change_of_firmware(self):
        for first, second in ((rust, lambda: Stu(ORIGINAL)), (lambda: Stu(ORIGINAL), rust), (rust, rust)):
            stu = first()
            for i in range(9):  # more than the 7 pages
                if isinstance(stu, RustStu):
                    press(stu, READY + i * 5)
                else:
                    stu.at(READY + i * 5, stu.pulse, 0, SOURCE_BUTTON, 0)
            stu.run(READY + 46)
            other = second()
            other.flash = stu.flash
            other.chips[PCM9211][0x38] = SPDIF_48K
            other.run(READY)
            self.assertEqual(stu.leds & 0xF, 2)
            self.assertEqual(other.leds & 0xF, 2)

    @needs_asus
    def test_outputs_not_before_original(self):
        new, old = rust().run(READY), Stu(ORIGINAL).run(READY)
        times = [{v: t for t, p, v in reversed(s.outputs) if p == 2 and t > 1} for s in (new, old)]
        for value in (0x4, 0xC):
            self.assertGreaterEqual(times[0][value], times[1][value] - 0.01)


class PinTest(unittest.TestCase):
    MODES = [0x50004000 + port * 0x40 for port in range(4)]

    def levels(self, stu):
        """Of all outputs but the heartbeat."""
        return {(port, bit): stu.out[port] >> bit & 1 for port in range(4) for bit in range(8)
                if stu.regs[self.MODES[port]] >> 2 * bit & 3 in (1, 2)
                and (port, bit) not in ((3, 4), (3, 5), (3, 6))}

    @needs_asus
    def test_outputs_as_original(self):
        new, old = rust().run(READY), Stu(ORIGINAL).run(READY)
        for address in self.MODES:
            self.assertEqual(new.regs[address], old.regs[address])
        self.assertEqual(self.levels(new), self.levels(old))


class SpdifTest(unittest.TestCase):
    def on_spdif(self):
        stu = rust()
        press(stu, READY)
        return stu

    def test_error_and_recovery(self):
        """Comes back without the "changed" signal too."""
        for change in (False, True):
            stu = self.on_spdif()
            self.assertFalse(stu.run(14).muted)
            stu.pin(0, SPDIF_ERROR, 1)
            self.assertEqual(stu.run(14.05).chips[0x98][0x12], 0x51)
            for _ in range(20):  # still has a rate
                if change:
                    stu.pulse(0, SPDIF_CHANGE, 0)
                self.assertTrue(stu.run(stu.now + 0.1).muted)
            stu.pin(0, SPDIF_ERROR, 0)
            self.assertFalse(stu.run(stu.now + 0.6).muted)

    def test_failed_mute_is_repeated(self):
        stu = self.on_spdif().run(14)
        self.assertFalse(stu.muted)
        stu.bus_errors = lambda: True
        stu.pin(0, SPDIF_ERROR, 1)
        self.assertFalse(stu.run(15).muted)
        stu.bus_errors = None
        self.assertTrue(stu.run(15.5).muted)
        count = len(stu.log)
        self.assertEqual(len(stu.run(20).log), count)
        stu.pin(0, SPDIF_ERROR, 0)
        self.assertFalse(stu.run(21).muted)

    def test_no_pcm_from_the_start(self):
        stu = self.on_spdif()
        stu.level[0][SPDIF_ERROR] = 1
        unmuted = []
        stu.run(READY)
        while stu.now < 16:
            stu.run(stu.now + 0.01)
            if stu.leds & 2 and not stu.muted:
                unmuted.append(stu.now)
        self.assertEqual(unmuted, [])

    def test_new_rate(self):
        stu = self.on_spdif().run(14)
        for status, oversampling in ((0xF, 1), (0xC, 0), (0x8, 2)):
            stu.chips[PCM9211][0x38] = status
            stu.pulse(0, SPDIF_CHANGE, 0)
            stu.run(stu.now + 1)
            self.assertEqual((stu.chips[0x98][0x14], stu.chips[0x9C][0x16], stu.muted),
                             (oversampling, 8, False))

    def test_no_signal_then_signal(self):
        for status in (0x00, 0x07, 0x89):  # none, 32 kHz as in the original, still measuring
            stu = self.on_spdif()
            stu.chips[PCM9211][0x38] = status
            self.assertTrue(stu.run(16).muted)
            stu.chips[PCM9211][0x38] = SPDIF_48K
            self.assertFalse(stu.run(17).muted)

    def test_errors_during_setup_do_not_mute(self):
        for i in range(60):
            stu = self.on_spdif().run(14)
            stu.chips[PCM9211][0x38] = 0xC
            stu.pulse(0, SPDIF_CHANGE, 0)
            stu.at(14.011 + i / 400, stu.pulse, 0, SPDIF_ERROR)
            with self.subTest(i=i):
                self.assertFalse(stu.run(15).muted)

    def test_usb_rate_does_not_matter(self):
        stu = self.on_spdif().run(14)
        count = len(stu.log)
        stu.set_rate(192000)
        self.assertEqual(len(stu.run(16).log), count)


class ClockTest(unittest.TestCase):
    """A bad lock of the clock chip, without a change of rate: noise on the device."""

    def setups(self, stu):
        return sum(1 for _, chip, register, _ in stu.log if (chip, register) == (0x98, 0x14))

    def test_bad_lock_is_repaired(self):
        for rate in RATES:
            stu = rust(rate=rate).run(READY)
            stu.bad_lock()
            stu.run(READY + 1.6)
            with self.subTest(rate=rate):
                self.assertEqual((stu.clock_faulty, stu.mode, stu.muted), (False, group(rate), False))
                self.assertEqual(CommandTest.ask(self, stu, 10), b'\x01\x00' + bytes(4))

    def test_dac_written_only_with_a_clock(self):
        """The DAC's I2C needs the clock chip's output, which stops while it locks anew."""
        stu = rust()
        stu.status_bits = 0x02
        for i, rate in enumerate(RATES + (48000,)):
            stu.at(READY + i, stu.set_rate, rate)
        stu.at(READY + 8, stu.first_stream, 0.01)
        stu.at(READY + 9, stu.bad_lock)
        stu.at(READY + 11, stu.command, 1, b'\x01')
        stu.run(READY + 13)
        self.assertEqual(stu.unclocked_writes, [])
        self.assertEqual((stu.clock_faulty, stu.mode, stu.muted), (False, 48000, False))

    def test_every_setup_relocks(self):
        """So that selecting USB again repairs it too, as it did on the device."""
        stu = rust().run(READY)
        stu.bad_lock()
        stu.command(1, b'\x01')
        self.assertFalse(stu.run(READY + 0.5).clock_faulty)

    def test_a_moment_is_no_fault(self):
        """The DAC reports one while the clock chip locks anew."""
        for i in range(20):
            stu = rust().run(READY + i / 20)
            count = self.setups(stu)
            stu.bad_lock()
            stu.at(stu.now + 0.3, lambda: stu.chips[0x98].__setitem__(0x16, 0))
            with self.subTest(start=i / 20):
                self.assertEqual(self.setups(stu.run(READY + 5)), count)

    def test_after_a_rate_change(self):
        stu = rust().run(READY)
        stu.set_rate(96000)
        stu.at(stu.now + 2, stu.bad_lock)
        stu.run(stu.now + 4)
        self.assertEqual((stu.clock_faulty, stu.mode, stu.muted), (False, 96000, False))

    def test_fault_that_stays_costs_little(self):
        stu = rust().run(READY)
        stu.stuck_clock = True
        stu.bad_lock()
        start = self.setups(stu)
        muted = 0
        while stu.now < READY + 300:
            stu.run(stu.now + 0.05)
            muted += stu.muted
        self.assertLess(self.setups(stu) - start, 20)
        self.assertLess(muted, 300 / 0.05 * 0.02)
        stu.stuck_clock = False  # and it still repairs one that it can
        stu.run(stu.now + 70)
        self.assertEqual((stu.clock_faulty, stu.muted), (False, False))

    def test_not_with_spdif(self):
        """Measured with USB only."""
        stu = rust()
        press(stu, READY)
        stu.run(14)
        count = self.setups(stu)
        stu.bad_lock()
        self.assertEqual(self.setups(stu.run(20)), count)


class FirstStreamTest(unittest.TestCase):
    """The USB chip's first stream after power-on: relock at once, before the watch."""

    def counters(self, stu):
        data = CommandTest.ask(self, stu, 10, wait=0.3)
        return dict(zip(('repairs', 'early', 'unchanged'), struct.unpack('<HHH', data)))

    def test_relocks_after_the_first_stream(self):
        """Also if the bad lock comes some time after the status bit: a setup takes about
        90 ms to the clock chip, and the firmware waits 50 ms more before it."""
        for delay in (0.0, 0.12):
            for i in range(12):
                stu = rust()
                stu.status_bits = 0x02
                start = READY + i * 0.013
                stu.at(start, stu.first_stream, delay, i % 2 == 1)
                stu.run(start + 0.4)
                with self.subTest(delay=delay, start=start):
                    self.assertEqual((stu.clock_faulty, stu.mode, stu.muted), (False, 48000, False))
                    counters = self.counters(stu)
                    self.assertEqual((counters['repairs'], counters['early']), (0, 1))

    def test_no_relock_if_it_streamed_before(self):
        stu = rust().run(READY)
        self.assertEqual(self.counters(stu), {'repairs': 0, 'early': 0, 'unchanged': 0})

    def test_stops_reading_after_the_first_stream(self):
        stu = rust()
        stu.status_bits = 0x02
        stu.run(READY)
        reads = stu.reads
        stu.run(READY + 1)
        self.assertGreater(stu.reads - reads, 10)
        stu.first_stream()
        reads = stu.run(READY + 2).reads
        self.assertEqual(stu.run(READY + 30).reads, reads)
        self.assertEqual(self.counters(stu)['early'], 1)

    def test_rate_changes_while_waiting(self):
        stu = rust()
        stu.status_bits = 0x02
        for i, rate in enumerate((96000, 44100, 192000, 48000)):
            stu.at(READY + i, stu.set_rate, rate)
        stu.run(READY + 5)
        self.assertEqual((stu.mode, stu.muted), (48000, False))
        stu.at(stu.now, stu.first_stream, 0.01)
        self.assertEqual((stu.run(stu.now + 0.4).clock_faulty, stu.muted), (False, False))

    def test_counts_a_signal_without_a_new_rate(self):
        stu = rust().run(READY)
        stu.pin(0, RATE_CHANGED, 1)
        stu.run(READY + 0.5)
        self.assertEqual(self.counters(stu)['unchanged'], 1)

    def test_not_with_spdif(self):
        stu = rust()
        stu.status_bits = 0x02
        press(stu, READY)
        stu.run(14)
        reads = stu.reads
        self.assertEqual(stu.run(20).reads, reads)


class WatchdogTest(unittest.TestCase):
    """The emulator's watchdog is as fast as the data sheet allows: 4.4 s."""

    def hang(self, stu, error):
        start = stu.now
        stu.command(11, b'WATCHDOG')
        with self.assertRaises(error):
            stu.run(start + 6)
        self.assertGreater(stu.now, start + 4)

    def test_restarts_a_hanging_firmware(self):
        stu = rust(rate=96000).run(READY)
        for _ in range(3):
            self.hang(stu, Restart)
            self.assertEqual(stu.out[2] & 0xC, 0)  # analog outputs off
            stu = stu.restarted().run(READY)
            self.assertEqual((stu.mode, stu.muted, stu.out[2] & 0xC), (96000, False, 0xC))
            stu.command(9)
            self.assertEqual(stu.run(READY + 0.5).tx[5], 0x40)

    def test_hardware_restarts_it_if_it_cannot(self):
        stu = rust().run(READY)
        stu.enabled = 0
        self.hang(stu, WatchdogReset)

    def test_restarts_if_the_receiver_never_answers(self):
        stu = rust()
        stu.bus_errors = lambda: True
        with self.assertRaises(Restart):
            stu.run(10)

    def test_old_interrupt_flag(self):
        stu = rust()
        stu.run(1)
        self.assertEqual(stu.first_watchdog_write & 8, 8)

    def test_stops_for_an_update(self):
        stu = rust().run(READY)
        stu.command(12, b'UPDATE')
        self.assertIsNone(stu.run(READY + 0.5).watchdog)
        self.assertEqual(stu.out[2] & 0xC, 0)  # analog outputs off
        self.assertIsNone(stu.run(READY + 9).watchdog)
        stu.run(READY + 11)  # nobody started the bootloader
        self.assertIsNotNone(stu.watchdog)
        self.assertEqual((stu.out[2] & 0xC, stu.mode, stu.muted), (0xC, 48000, False))
        self.assertEqual(stu.tx[3:6], b'\x0c\x01\x5a')

    def test_starts_on_a_bad_bus(self):
        for seed in range(30):
            rng = random.Random(seed)
            stu = rust()
            stu.bus_errors = lambda: rng.random() < 0.2
            stu.run(30)
            stu.bus_errors = None
            stu.run(31)
            with self.subTest(seed=seed):
                self.assertEqual((stu.mode, stu.muted), (48000, False))

    def test_leaves_a_busy_firmware_alone(self):
        stu = rust()
        rng = random.Random(1)
        stu.bus_errors = lambda: stu.now > 5 and rng.random() < 0.05
        for i in range(400):  # a rate that does not settle
            stu.at(5 + i * 0.1, stu.set_rate, rng.choice(RATES))
        for i in range(12):
            stu.at(10 + i, press, stu, 10 + i)
            stu.at(10 + i, stu.command, 7, bytes.fromhex('2288994433444477'))
            stu.at(10 + i, stu.command, 8)
        stu.run(150)
        self.assertLess(stu.longest_wait, 3)


class CommandTest(unittest.TestCase):
    def ask(self, stu, code, data=b'', wait=2):
        stu.tx = b''
        stu.command(code, data)
        stu.run(stu.now + wait)
        reply = stu.tx
        self.assertEqual((len(reply), reply[0], reply[3]), (15, 0xC5, code))
        self.assertEqual(sum(reply[2:5 + reply[4]]) & 0xFF, reply[1])
        return reply[5:5 + reply[4]]

    def test_commands(self):
        stu = rust().run(READY)
        self.assertEqual(self.ask(stu, 6), b'\x02\x00')
        self.assertEqual(self.ask(stu, 5, b'\x9c\x16'), b'\x10')
        self.assertEqual(self.ask(stu, 4, b'\x98\x10\x55'), b'\x5a')
        self.assertEqual(stu.chips[0x98][0x10], 0x55)
        self.assertEqual(self.ask(stu, 2, b'\x01'), b'\x5a')
        self.assertEqual((stu.leds, stu.out[1] & 4), (0x11, 4))
        self.assertEqual(self.ask(stu, 3, b'\x12\x34'), b'\x5a')
        self.assertEqual(stu.leds, 0x1234)
        for number, leds in ((2, 2), (3, 4), (0, 8), (1, 1)):
            self.assertEqual(self.ask(stu, 1, bytes([number])), b'\x5a')
            self.assertEqual(stu.leds & 0xF, leds)
        self.assertEqual(self.ask(stu, 7, bytes.fromhex('2288994433444477'), 5), b'\x5a')
        self.assertEqual(self.ask(stu, 8, b'', 9), b'\x5a')
        self.assertEqual(stu.leds, 0x11)
        self.assertEqual(self.ask(stu, 10), bytes(6))
        for code, data in ((0, b''), (11, b''), (11, b'WATCHDOC'), (12, b''),
                           (13, b''), (1, b''), (4, b'\x98'), (7, b'\x22'), (255, b'')):
            self.assertEqual(self.ask(stu, code, data), b'\xff')

    def diagnostics(self, stu):
        data = self.ask(stu, 9, wait=0.2)
        self.assertEqual(len(data), 10)
        return dict(zip(('causes', 'ticks', 'setups', 'during', 'failures'),
                        struct.unpack('<BIHHB', data)))

    def test_diagnostics(self):
        stu = rust()
        stu.regs[0x50000004] = 0x25
        first = self.diagnostics(stu.run(READY))
        self.assertEqual((first['causes'], first['setups'], first['during'], first['failures']),
                         (5, 1, 0, 0))
        self.assertAlmostEqual(first['ticks'] * 0.005, READY, delta=0.2)
        stu.set_rate(96000)
        stu.run(stu.now + 1)
        stu.set_rate(192000)
        stu.at(stu.now + 0.1, stu.set_rate, 48000)  # while the chips are set up
        second = self.diagnostics(stu.run(stu.now + 2))
        self.assertEqual((second['setups'], second['during']), (4, 1))
        errors = iter([True])
        stu.bus_errors = lambda: next(errors, False)
        stu.set_rate(96000)
        self.assertEqual(self.diagnostics(stu.run(stu.now + 1))['failures'], 1)

    def test_failures_stop_at_255(self):
        stu = rust().run(READY)
        stu.bus_errors = lambda: True
        for _ in range(100):
            self.assertEqual(self.ask(stu, 5, b'\x9c\x16', wait=0.3), b'\xff')
        stu.bus_errors = None
        self.assertEqual(self.diagnostics(stu)['failures'], 255)

    def test_bit_perfect_led(self):
        stu = rust().run(READY)
        stu.pin(0, USB_STATUS, 1)
        self.assertEqual(stu.run(stu.now + 1).leds, 0x61)
        self.ask(stu, 1, b'\x02')  # says nothing about S/PDIF
        self.assertEqual(stu.leds, 0x22)
        self.ask(stu, 1, b'\x01')
        self.assertEqual(stu.leds, 0x61)
        stu.pin(0, USB_STATUS, 0)
        self.assertEqual(stu.run(stu.now + 1).leds, 0x21)

    def test_garbage_then_command(self):
        rng = random.Random(1)
        stu = rust().run(READY)
        for _ in range(60):
            stu.rx += rng.randbytes(rng.randrange(1, 16))
            stu.run(stu.now + 2)
            stu.tx = b''
            self.assertEqual(self.ask(stu, 6, wait=0.3), b'\x02\x00')

    def test_long_length(self):
        stu = rust().run(READY)
        stu.rx += bytes([0xC5, 0, 0, 5, 200]) + bytes(10)
        self.assertEqual(stu.run(13).tx[3:6], b'\x05\x01\xff')


if __name__ == '__main__':
    unittest.main()
