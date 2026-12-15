#!/usr/bin/env python3
"""Light the Xonar Essence STU's BIT PERFECT LED while PipeWire passes music on
unchanged. Needs the Rust firmware and stu-led.socket.

    stu-bitperfect.py           watch and tell the LED
    stu-bitperfect.py status    say once whether playback is unchanged, or why not

"Unchanged" means: one stream plays, as integers and in stereo, at the rate that
the STU runs at, and no volume is below (or above) 100 %. Streams in floating point,
such as a browser's, do not count: their music may be unchanged, but nothing shows it.
A program that uses the STU directly, past PipeWire, does count.
"""
import json
import pathlib
import re
import select
import signal
import socket
import subprocess
import sys

SINK = 'ASUSTek_Xonar_Essence_STU'
PCM = pathlib.Path('/proc/asound/STU/pcm0p/sub0')
SOCKET = '/run/stu-led.sock'
SECONDS, RENEW = 30, 10  # the LED goes off by itself after SECONDS
BITS = {'s16': 16, 's24': 24, 's24-32': 24, 's32': 24}  # s32 is how players send 24 bits
FULL = 65536


def problem(sinks, streams, hardware):
    """Why the music is not passed on unchanged, or None if it is.

    sinks and streams are from pactl, hardware is (owner, format, channels, rate) or
    None if the device is closed.
    """
    if hardware is None:
        return 'nothing plays'
    owner, width, channels, rate = hardware
    if owner != 'pipewire':
        return None
    sink = next((s for s in sinks if SINK in s['name']), None)
    if sink is None:
        return 'PipeWire does not know the STU'
    streams = [s for s in streams if s['sink'] == sink['index'] and not s['corked']]
    if not streams:
        return 'nothing plays'
    if len(streams) > 1:
        return f'{len(streams)} streams are mixed'
    stream = streams[0]
    for name, item in (('the STU', sink), ('the stream', stream)):
        if item['mute']:
            return f'{name} is muted'
        for volume in item['volume'].values():
            if volume['value'] != FULL:
                return f'the volume of {name} is {volume["value_percent"].strip()}'
    kind, count, stream_rate = re.fullmatch(r'(\S+) (\d+)ch (\d+)Hz',
                                            stream['sample_specification']).groups()
    bits = BITS.get(re.sub('[lb]e$', '', kind))
    if bits is None:
        return f'the stream has the format {kind}'
    if bits > width:
        return f'{bits} bits are cut to {width}'
    if int(count) != channels:
        return f'{count} channels become {channels}'
    if int(stream_rate) != rate:
        return f'{stream_rate} Hz are converted to {rate} Hz'
    return None


def hardware():
    try:
        parameters = (PCM / 'hw_params').read_text()
        owner = re.search(r'owner_pid\s*: (\d+)', (PCM / 'status').read_text())
        if not owner:
            return None
        name = pathlib.Path(f'/proc/{owner[1]}/comm').read_text().strip()
        return (name, int(re.search(r'format: S(\d+)', parameters)[1]),
                int(re.search(r'channels: (\d+)', parameters)[1]),
                int(re.search(r'rate: (\d+)', parameters)[1]))
    except (OSError, TypeError):  # not connected, or closed in between
        return None


def pactl(what):
    return json.loads(subprocess.run(['pactl', '-f', 'json', 'list', what], check=True,
                                     capture_output=True, text=True).stdout)


def look():
    state = hardware()
    if state is None or state[0] != 'pipewire':
        return problem([], [], state)
    return problem(pactl('sinks'), pactl('sink-inputs'), state)


def tell(seconds):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.sendto(bytes([seconds]), SOCKET)


def watch():
    events = subprocess.Popen(['pactl', 'subscribe'], stdout=subprocess.PIPE)
    shown = ''
    try:
        while True:
            reason = look()
            if reason is None:
                tell(SECONDS)
            elif shown is None:
                tell(0)
            if reason != shown:
                print('bit perfect' if reason is None else f'not bit perfect: {reason}',
                      flush=True)
                shown = reason
            wait_for_change(events.stdout)
    finally:
        events.kill()
        if shown is None:
            tell(0)


def wait_for_change(events):
    """Until something about playback changes, or it is time to renew the LED."""
    timeout = RENEW
    while select.select([events], [], [], timeout)[0]:
        lines = events.read1(65536)
        if not lines:
            sys.exit('PipeWire has stopped')
        # not "client": this program's own calls are such events
        if re.search(rb"on (sink|sink-input|server) ", lines):
            timeout = 0.3  # changes come in groups


if __name__ == '__main__':
    if sys.argv[1:] == ['status']:
        print(look() or 'bit perfect')
    elif len(sys.argv) == 1:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit())
        watch()
    else:
        sys.exit(__doc__)
