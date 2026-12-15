#!/usr/bin/env python3
"""Checks on the real STU that the controller follows the sample rate.

    sudo tests/test_device.py
    sudo tests/test_device.py watchdog    make the Rust firmware hang, see if it restarts

Plays only silence, for about 2 minutes. Stop all playback first. Needs the USB
input selected and alsa-utils.
"""
import fcntl
import importlib.util
import os
import pathlib
import subprocess
import sys
import time

spec = importlib.util.spec_from_file_location(
    'stu_mcu', pathlib.Path(__file__).resolve().parent.parent / 'tools/stu-mcu.py')
mcu = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(mcu)

RATES = (44100, 48000, 88200, 96000, 176400, 192000)
GAPS = (0.1, 0.3, 0.5, 0.9, 1.3, 1.8, 2.3, 2.8)
PLAYING = (0x00, 0x50)  # receiver not muted, DAC not muted


def play(rate, seconds):
    player = subprocess.Popen(
        ['aplay', '-q', '-D', 'hw:STU,0', '-t', 'raw', '-f', 'S24_3LE', '-c', '2',
         '-r', str(rate), '/dev/zero'], stderr=subprocess.PIPE, text=True)
    time.sleep(seconds)
    if player.poll() is not None:
        sys.exit(f'cannot play: {player.stderr.read().strip()}')
    player.terminate()
    player.wait()


def check(fd, rate, name):
    def read(chip, register):
        return mcu.command(fd, mcu.READ_I2C, bytes([chip, register]))[0]
    mode, muted = mcu.mode(fd), (read(0x80, 0x6A), read(0x98, 0x12))
    good = mcu.fits(mode, rate) and muted == PLAYING
    print(f'{name:32} {mcu.MODES.get(mode, mode)}, {"playing" if muted == PLAYING else "MUTED"}'
          f'  {"ok" if good else "WRONG"}', flush=True)
    return good


def watchdog(fd):
    """The outputs go off and on again, so no headphones."""
    def started():
        data = mcu.command(fd, mcu.DIAGNOSTICS)
        return data[0], int.from_bytes(data[1:5], 'little') / 200
    if mcu.command(fd, mcu.VERSION) < mcu.RUST:
        sys.exit('this firmware has no watchdog')
    print('before: causes {:#x}, running for {:.0f} s'.format(*started()), flush=True)
    mcu.exchange(fd, 11, b'WATCHDOG', 0.5)
    start = time.monotonic()
    time.sleep(20)  # longer than it takes; questions would disturb the bootloader
    while len(mcu.exchange(fd, mcu.VERSION, b'', 0.5)) != 15:
        if time.monotonic() - start > 40:
            sys.exit('it did not come back. Switch the STU off and on.')
    causes, seconds = started()
    print(f'answers again after {time.monotonic() - start:.0f} s: causes {causes:#x}, '
          f'running for {seconds:.0f} s')
    good = seconds < 40 and causes & 0x40
    print('the watchdog works' if good else 'WRONG: that was not the watchdog')
    sys.exit(not good)


def main():
    fd = os.open(mcu.find(), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    if sys.argv[1:] == ['watchdog']:
        watchdog(fd)
    if not mcu.usb_selected(fd):
        sys.exit('select the USB input first')
    print('firmware version:', mcu.command(fd, mcu.VERSION).hex(' '))
    results = []
    for rate in RATES:
        play(rate, 3)
        results.append(check(fd, rate, f'{rate} Hz'))
    for gap in GAPS:
        play(192000, 0.1)
        time.sleep(max(gap - 0.1, 0))
        play(48000, 1)
        time.sleep(3)
        results.append(check(fd, 48000, f'192000, {gap} s later 48000 Hz'))
        play(96000, 1)
        time.sleep(3)
        results.append(check(fd, 96000, '  then 96000 Hz'))
    print(f'{sum(results)} of {len(results)} right')
    sys.exit(not all(results))


if __name__ == '__main__':
    main()
