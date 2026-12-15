# Tools for Linux

They need Python 3 and systemd, the LED also PipeWire with its PulseAudio service and
`pactl`.

    sudo install tools/stu-mcu.py /usr/local/bin/stu-mcu

## State

    sudo stu-mcu status

shows the firmware, and whether the controller's mode fits the rate that is playing. With
the new firmware also how long it has been running, what started it, and how many errors it
has seen. Programs that play keep playing.

## Repair without flashing

For the original firmware V1.02. With any other this does nothing.

    sudo stu-mcu resync

selects the USB input again, which makes the controller read the current rate. That is about
2 seconds of silence. To have it done each time the STU connects, if it is needed:

    sudo install -m 644 linux/stu-resync.service /etc/systemd/system/
    sudo install -m 644 linux/90-xonar-stu.rules /etc/udev/rules.d/
    sudo systemctl daemon-reload && sudo udevadm control --reload

The fault can also happen later, when programs change the rate. Then only `resync` by hand
helps, or another firmware.

## Sample rates

PipeWire converts everything to 48 kHz unless it is told which rates it may use. For the
STU, in `~/.config/pipewire/pipewire.conf.d/rates.conf`:

    context.properties = {
        default.clock.allowed-rates = [ 44100 48000 88200 96000 176400 192000 ]
    }

Then `systemctl --user restart pipewire`. PipeWire changes the rate only while nothing else
plays.

With the original firmware each change of the rate can cause the fault.

## The BIT PERFECT LED

**Needs the new firmware.** Asus's never switches the LED off again (in the emulator), so
the service leaves it alone.

The STU cannot tell whether the computer sends the music unchanged; Asus's Windows driver
just says so whenever ASIO plays. The service here looks: it lights the LED while PipeWire
passes on one stream of integers, at its own rate, with all volumes at 100 %.

    sudo install tools/stu-bitperfect.py /usr/local/bin/stu-bitperfect
    sudo install -m 644 linux/stu-led.socket linux/stu-led.service /etc/systemd/system/
    sudo install -m 644 linux/stu-bitperfect.service /etc/systemd/user/
    sudo systemctl daemon-reload && sudo systemctl enable --now stu-led.socket
    systemctl --user daemon-reload && systemctl --user enable --now stu-bitperfect

`stu-bitperfect status` says why the LED is off. Browsers never light it: they play in
floating point.

**Turn the STU's knob down before you set the volume to 100 %**: it may be much louder.

The service that watches PipeWire runs as the user and has no access to the STU, since that
would include flashing it. It asks `stu-led.socket`, which takes nothing but a number of
seconds, from members of the group `audio`.

## Remove them

    systemctl --user disable --now stu-bitperfect
    sudo systemctl disable --now stu-led.socket
    sudo rm -f /usr/local/bin/stu-{mcu,bitperfect} /etc/udev/rules.d/90-xonar-stu.rules \
        /etc/systemd/system/stu-{resync.service,led.socket,led.service} \
        /etc/systemd/user/stu-bitperfect.service
