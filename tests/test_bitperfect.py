"""Tests stu-bitperfect.py and the LED service in stu-mcu.py, without an STU."""
import contextlib
import copy
import importlib.util
import io
import os
import pathlib
import socket
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), HERE.parent / f'tools/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bp, mcu = load('stu-bitperfect'), load('stu-mcu')


def volume(value=65536):
    return {side: {'value': value, 'value_percent': f'{value * 100 // 65536}%', 'db': ''}
            for side in ('front-left', 'front-right')}


SINKS = [{'index': 7, 'name': 'alsa_output.pci', 'mute': False, 'volume': volume()},
         {'index': 9, 'name': 'alsa_output.usb-ASUSTek_Xonar_Essence_STU-00.analog-stereo',
          'mute': False, 'volume': volume()}]
STREAM = {'sink': 9, 'corked': False, 'mute': False, 'volume': volume(),
          'sample_specification': 's16le 2ch 44100Hz'}


class ProblemTest(unittest.TestCase):
    def ask(self, hardware=('pipewire', 24, 2, 44100), sink=None, more=(), **changes):
        sinks = copy.deepcopy(SINKS)
        sinks[1].update(sink or {})
        return bp.problem(sinks, [{**STREAM, **changes}, *more], hardware)

    def test_unchanged(self):
        self.assertIsNone(self.ask())
        for kind in ('s24le', 's24-32le', 's32le'):
            self.assertIsNone(self.ask(sample_specification=f'{kind} 2ch 44100Hz'))
        # neither paused streams nor those of other devices matter
        self.assertIsNone(self.ask(more=[{**STREAM, 'corked': True}, {**STREAM, 'sink': 7}]))

    def test_changed(self):
        for reason, changes in {
            'the volume of the STU is 40%': {'sink': {'volume': volume(26215)}},
            'the volume of the stream is 150%': {'volume': volume(98304)},
            'the STU is muted': {'sink': {'mute': True}},
            'the stream is muted': {'mute': True},
            '2 streams are mixed': {'more': [STREAM]},
            '44100 Hz are converted to 48000 Hz': {'hardware': ('pipewire', 24, 2, 48000)},
            '24 bits are cut to 16': {'hardware': ('pipewire', 16, 2, 44100),
                                      'sample_specification': 's24le 2ch 44100Hz'},
            'the stream has the format float32le': {
                'sample_specification': 'float32le 2ch 44100Hz'},
            '6 channels become 2': {'sample_specification': 's16le 6ch 44100Hz'},
            'nothing plays': {'corked': True},
        }.items():
            with self.subTest(reason):
                self.assertEqual(self.ask(**changes), reason)

    def test_balance(self):
        uneven = volume()
        uneven['front-left'] = volume(60000)['front-left']
        self.assertIn('volume', self.ask(volume=uneven))

    def test_without_pipewire(self):
        self.assertIsNone(bp.problem([], [], ('mpd', 24, 2, 96000)))
        self.assertEqual(bp.problem([], [], None), 'nothing plays')
        self.assertIn('does not know', bp.problem(SINKS[:1], [STREAM], ('pipewire', 24, 2, 44100)))


class LedTest(unittest.TestCase):
    """Runs the service with a clock of its own. script: (time, datagram or exception)."""

    def run_service(self, script, results=()):
        now, sent, script, results = [0.0], [], list(script), list(results)

        class Requests:
            def __init__(self, fileno):
                assert fileno == 3

            def settimeout(self, seconds):
                self.timeout = seconds

            def recv(self, size):
                if not script or script[0][0] > now[0] + self.timeout:
                    now[0] += self.timeout
                    raise TimeoutError
                at, data = script.pop(0)
                now[0] = max(now[0], at)
                if isinstance(data, BaseException):
                    raise data
                return data[:size]

        def show(on):
            sent.append((round(now[0]), on))
            result = results.pop(0) if results else True
            if isinstance(result, BaseException):
                raise result
            return result

        with (mock.patch.object(mcu, 'show_bit_perfect', show),
              mock.patch.object(mcu, 'signal'),
              mock.patch.object(mcu, 'socket', mock.Mock(socket=Requests)),
              mock.patch.object(mcu, 'time', mock.Mock(monotonic=lambda: now[0])),
              contextlib.redirect_stdout(io.StringIO()) as output):
            try:
                mcu.led()
            except SystemExit:
                pass
        return sent, output.getvalue(), round(now[0])

    def test_on_and_off(self):
        self.assertEqual(self.run_service([(0, b'\x1e'), (10, b'\x1e'), (15, b'\0')]),
                         ([(0, True), (10, True), (15, False)], '', 135))

    def test_goes_off_by_itself(self):
        self.assertEqual(self.run_service([(0, b'\x1e'), (10, b'\x1e')])[0],
                         [(0, True), (10, True), (40, False)])

    def test_other_datagrams(self):
        """They are ignored, and do not keep the LED on."""
        junk = [(i, data) for i, data in enumerate((b'', b'\x0a\x00', bytes(99)), 5)]
        self.assertEqual(self.run_service(junk)[0], [])
        self.assertEqual(self.run_service([(0, b'\x1e'), *junk])[0], [(0, True), (30, False)])

    def test_off_while_off(self):
        self.assertEqual(self.run_service([(0, b'\0')])[0], [])

    def test_stopped(self):
        self.assertEqual(self.run_service([(0, b'\x1e'), (3, SystemExit())])[0],
                         [(0, True), (3, False)])

    def test_stopped_while_it_talks_to_the_stu(self):
        self.assertEqual(self.run_service([(0, b'\x1e'), (10, b'\x1e')], [True, SystemExit()])[0],
                         [(0, True), (10, True), (10, False)])

    def test_busy(self):
        self.assertEqual(self.run_service([(0, b'\x1e')], [False])[0], [(0, True)])
        self.assertEqual(self.run_service([(0, b'\x1e'), (9, b'\0')], [True, False, False])[0],
                         [(0, True), (9, False), (14, False), (19, False)])

    def test_errors(self):
        for error in (OSError('gone'), mcu.StuError('not found')):
            sent, output, _ = self.run_service([(0, b'\x1e'), (10, b'\x1e')], [error])
            self.assertEqual(sent, [(0, True), (10, True), (40, False)])
            self.assertEqual(output, f'{error}\n')
        # switched off while the LED was on: nothing left to switch off
        self.assertEqual(self.run_service([(0, b'\x1e')], [True, OSError()])[0],
                         [(0, True), (30, False)])


class RequestTest(unittest.TestCase):
    def show(self, on=True, version=b'\x02\x00', busy=False):
        with tempfile.TemporaryDirectory() as folder:
            hid, usb = pathlib.Path(folder, 'hidraw'), pathlib.Path(folder, 'usb')
            hid.touch(), usb.touch()
            with (open(hid) as blocker,
                  mock.patch.object(mcu, 'find', lambda: str(hid)),
                  mock.patch.object(mcu, 'usb_device', lambda path: str(usb)),
                  mock.patch.object(mcu, 'command', lambda fd, code: version),
                  mock.patch.object(mcu.fcntl, 'ioctl') as ioctl):
                if busy:
                    mcu.fcntl.flock(blocker, mcu.fcntl.LOCK_EX)
                try:
                    result = mcu.show_bit_perfect(on)
                except SystemExit as e:
                    result = str(e)
        return result, [call.args[1:] for call in ioctl.call_args_list]

    def test_request(self):
        for on in (True, False):  # struct usbdevfs_ctrltransfer, 24 bytes
            data = bytes([0x40, 7, on, 0, 0, 0, 0, 0]) + (1000).to_bytes(4, 'little') + bytes(12)
            self.assertEqual(self.show(on), (True, [(0xC0185500, data)]))

    def test_firmware(self):
        result, sent = self.show(version=b'\x01\x02')
        self.assertIn('Rust firmware', result)
        self.assertEqual(sent, [])

    def test_keeps_away_while_flashing(self):
        self.assertEqual(self.show(busy=True), (False, []))


class WatchTest(unittest.TestCase):
    def test_wait_for_change(self):
        def wait(*lines):
            read, write = os.pipe()
            with os.fdopen(read, 'rb') as events:
                for line in lines:
                    os.write(write, line)
                start = bp.select.select
                timeouts = []

                def fake(r, w, x, timeout):
                    timeouts.append(timeout)
                    return start(r, w, x, 0)
                bp.select = type('select', (), {'select': fake})
                try:
                    bp.wait_for_change(events)
                finally:
                    bp.select = select_module
                os.close(write)
            return timeouts

        select_module = bp.select
        self.assertEqual(wait(), [10])
        self.assertEqual(wait(b"Event 'new' on client #5\n"), [10, 10])
        self.assertEqual(wait(b"Event 'change' on sink-input #5\n"), [10, 0.3])
        self.assertEqual(wait(b"Event 'change' on sink #5\n"), [10, 0.3])

    def test_tells_the_led(self):
        with tempfile.TemporaryDirectory() as folder:
            bp.SOCKET = f'{folder}/led'
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as led:
                led.bind(bp.SOCKET)
                verdicts = iter(('nothing plays', None, None, 'the STU is muted', 'x', None))
                bp.look, saved_look = lambda: next(verdicts), bp.look
                bp.wait_for_change, saved_wait = lambda events: None, bp.wait_for_change
                bp.subprocess.Popen, saved_popen = (
                    lambda *a, **k: type('P', (), {'stdout': None, 'kill': lambda self: None})(),
                    bp.subprocess.Popen)
                try:
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        with self.assertRaises(StopIteration):
                            bp.watch()
                finally:
                    bp.look, bp.wait_for_change = saved_look, saved_wait
                    bp.subprocess.Popen = saved_popen
                led.settimeout(0.1)
                got = [led.recv(9)[0] for _ in range(5)]
        self.assertEqual(got, [30, 30, 0, 30, 0])  # 0 at the end, as the program stops
        self.assertEqual(output.getvalue().count('\n'), 5)


if __name__ == '__main__':
    unittest.main()
