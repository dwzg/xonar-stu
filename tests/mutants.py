"""Checks the tests: each deliberately broken Rust firmware has to fail them."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).parent
RUST = HERE.parent / 'rust'
# name: file, text, replacement
MUTANTS = {
    'no second read': (
        'player.rs', 'self.playing = Some(signal);', 'self.playing = Some(signal); return;'),
    'loses changes during a setup': (
        'player.rs', 'self.playing = Some(signal);',
        'self.playing = Some(signal); Edges::take(); return;'),
    'no mute': ('player.rs', 'self.chips.mute(input).is_err()', 'false'),
    'ignores USB edges': (
        'player.rs', 'edges.has(board::USB_RATE_CHANGED) || edges.has(board::BIT_PERFECT)',
        'false'),
    'ignores S/PDIF errors': (
        'player.rs', 'edges.has(board::SPDIF_ERROR) || board::SPDIF_ERROR.is_high()', 'false'),
    'plays data that is not PCM': ('audio.rs', 'if board::SPDIF_ERROR.is_high() =>', 'if false =>'),
    'forgets a failed mute': (
        'player.rs', 'self.playing.is_some() || self.mute_due', 'self.playing.is_some()'),
    'watchdog without interrupt': ('mcu/watchdog.rs', '| 0x40 |', '|'),
    'forgets why it restarted': ('mcu/mod.rs', 'if value & !0xFF == MARK', 'if false'),
    'watchdog never started': ('mcu/mod.rs', 'watchdog::start();', ''),
    'watchdog fed while waiting': (
        'mcu/clock.rs', 'let start = TICKS.load(Ordering::Relaxed);',
        'let start = TICKS.load(Ordering::Relaxed); super::watchdog::feed();'),
    'watchdog runs during an update': ('board.rs', 'watchdog::stop();', ''),
    'ignores the bit perfect pin': (
        'player.rs', '== Source::Usb && board::BIT_PERFECT.is_high()', '== Source::Usb && false'),
    'bit perfect with S/PDIF': (
        'player.rs', 'source == Source::Usb && board::BIT', 'board::BIT'),
    'a pin left high': ('board.rs', 'ALWAYS_LOW.set(false);', ''),
    'no debounce': ('button.rs', 'STABLE_TICKS: u8 = 4', 'STABLE_TICKS: u8 = 1'),
    'I2C without clock': ('mcu/i2c.rs', 'PERIPHERAL_CLOCKS.modify(0, 1 << 8);', ''),
    'no clock stretching': ('usb_chip.rs', 'if I2c::SCL.is_high()', 'if true'),
    'no retry': ('mcu/i2c.rs', 'ATTEMPTS: u32 = 3', 'ATTEMPTS: u32 = 1'),
    'settings never erased': ('settings.rs', 'Page::all().for_each(Page::erase);', ''),
    'no clock watch': (
        'player.rs', 'input == DigitalInput::Usb && self.clock_check', 'false && self.clock_check'),
    'clock relocks only on a new divider': ('audio.rs', '(FUNCTION_1, other),', ''),
    'repairs a moment': ('player.rs', 'Ok(true) if !self.clock_suspect', 'Ok(true) if false'),
    'no backoff': ('player.rs', 'CLOCK_CHECK_MS << self.repairs_in_row', 'CLOCK_CHECK_MS << 0'),
    'no relock after the first stream': (
        'player.rs', 'Ok(_) if idle => FirstStream::Started', 'Ok(_) if false => FirstStream::Started'),
    'relocks at once': ('player.rs', 'Time::after(RELOCK_DELAY_MS)', 'Time::now()'),
    'reads the USB chip forever': (
        'player.rs', 'Ok(_) => FirstStream::Over,', 'Ok(_) => FirstStream::Awaited { next: retry, idle },'),
    'DAC written without a clock': ('audio.rs', '        self.wait_for_lock();\n', ''),
    'wrong checksum': ('commands.rs', 'frame[2..HEADER_SIZE + length]', 'frame[3..HEADER_SIZE]'),
}


def build(folder, file, text, replacement):
    shutil.copytree(RUST, folder, ignore=shutil.ignore_patterns('target', '*.bin'))
    path = folder / 'src' / file
    source = path.read_text()
    assert source.count(text) == 1, (file, text)
    path.write_text(source.replace(text, replacement))
    subprocess.run([sys.executable, 'image.py'], cwd=folder, check=True, capture_output=True)


def main():
    missed = 0
    with tempfile.TemporaryDirectory() as temp:
        runs = []
        for number, (name, mutant) in enumerate(MUTANTS.items()):
            folder = pathlib.Path(temp, str(number))
            build(folder, *mutant)
            log = open(folder / 'log', 'w+')
            environment = {**os.environ, 'STU_IMAGE': str(next(folder.glob('*.bin')))}
            runs.append((name, log, subprocess.Popen(
                [sys.executable, HERE / 'test_rust.py'], env=environment,
                stdout=subprocess.DEVNULL, stderr=log)))
        for name, log, process in runs:
            try:
                process.wait(540)
            except subprocess.TimeoutExpired:
                process.kill()
                missed += 1
                print(f'{name}: TIMEOUT, not decided', flush=True)
                continue
            log.seek(0)
            output = log.read()
            tests = sorted(set(re.findall(r'^(?:FAIL|ERROR): (\w+)', output, re.M)))
            missed += not tests
            result = 'NOT CAUGHT' if re.search(r'^Ran \d+ tests', output, re.M) else 'TESTS DID NOT RUN'
            print(f'{name}: {", ".join(tests) or result}', flush=True)
    sys.exit(missed > 0)


if __name__ == '__main__':
    main()
