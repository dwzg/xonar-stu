# xonar-stu

[![ci](https://github.com/dwzg/xonar-stu/actions/workflows/ci.yml/badge.svg)](https://github.com/dwzg/xonar-stu/actions/workflows/ci.yml)

The Asus Xonar Essence STU, a USB DAC and headphone amplifier from 2013, sometimes plays
noise instead of music over USB. There are two causes: a bug in the firmware of its
controller, on Windows and Linux alike, and on Windows a clock that is set up wrong until
the first stream after power-on. Here is new firmware for the controller that fixes both,
a repair tool for Linux that does without flashing, and the tools for Linux that they need.

> [!WARNING]
> Flashing is at your own risk and can leave you with a broken STU. Everything here was
> tried on **one** device. This is an independent project, not affiliated with or endorsed
> by Asus.

## Which one?

| | [Lost rate change](#lost-rate-changes) | [Bad lock](#bad-lock-of-the-clock-chip), Windows only | Flashing | What else changes |
| --- | --- | --- | --- | --- |
| [Repair tool](docs/linux.md#repair-without-flashing), Linux | is repaired when the STU connects, or by hand | does not occur on Linux | no | nothing |
| [New firmware](rust/README.md) V2.00, in Rust | cannot arise | is repaired right after the first stream | yes | 0.25 s of silence per rate change instead of 2, restarts by itself if it hangs, the BIT PERFECT LED goes off again and [works on Linux](docs/linux.md#the-bit-perfect-led) |

You can go back to Asus's firmware at any time. Flashing needs Linux, for example from a USB
stick. After that the STU works with any system, as before.

## Quick start with the new firmware

Needs Linux and Python 3. Read [how to flash safely](docs/flashing.md) first.

1. Get this repository, and `STU_V200.bin` from the
   [latest release](https://github.com/dwzg/xonar-stu/releases/latest).
2. **Headphones and speakers off.** Stop all playback.
3. See if the bootloader answers. This writes nothing:

       sudo tools/stu-flash.py probe

4. Flash, which takes 8 to 10 minutes:

       systemd-inhibit --what=sleep:idle sudo tools/stu-flash.py flash STU_V200.bin

5. Wait 10 seconds, then switch the STU off and on.

## The faults

### Lost rate changes

The controller sets up the clock chip and the DAC for the sample rate. That takes it about
2 seconds, and meanwhile it does not notice if the rate changes again: it switches off the
interrupts that would tell it. The USB chip reports the next change only after the last one
was read, so from then on the controller hears of none. The DAC stays in the mode of an old
rate.

Computers often try two rates in quick succession, for example when the STU is switched on
or an ASIO program starts. On the device, going from 192 to 48 kHz within 0.5 to 1.8 seconds
left the original firmware stuck every time. S/PDIF is not affected.

The wrong mode is measured. That it is the noise one hears fits all observations, but nobody
has compared the two directly.

### Bad lock of the clock chip

On Windows, the first stream after switching the STU on brought noise with the music faint
in it (6 times in 6 tries), and it stayed, with every register right for the rate. The
cause is in the USB chip: until its first stream it runs the master clock, the clock chip's
reference, at half its later frequency, below what the clock chip accepts. The controller
sets the clock chip up against it after power-on; when the first stream doubles the clock,
the clock chip follows, but badly, until it is made to lock anew. Linux's driver programs
the USB chip as soon as it connects, before the controller's setup, so Linux does not show
it.

The new firmware makes the clock chip lock anew right after the USB chip's first stream,
and watches for a bad lock besides. Asus's firmware presumably shows it too (not tried):
there, changing the rate in Windows' sound settings to another one and back should repair
it, as it did before the new firmware relocked. Found by reading the USB chip's
firmware, and reproduced and confirmed on Linux:
[symptom](docs/hardware.md#bad-lock-of-the-clock-chip),
[cause](docs/cm6631a-firmware.md).

## What was tested

| Part | On the device | Only in the emulator, or not at all |
| --- | --- | --- |
| Flashing tool | writes the original and the new firmware | going on after a failed flash |
| Repair tool | repairs the lost rate change | |
| New firmware V2.00 | passes the 22 checks of `tests/test_device.py` and restarts by itself when made to hang; USB, S/PDIF and the buttons work in use; against the bad lock reproduced on Linux, it relocks and nothing is left | dropouts of the S/PDIF signal, Windows |
| BIT PERFECT LED | lights; what PipeWire sends is then identical to the file, at 44.1 kHz with 16 bits and 96 kHz with 24 | |

## What is where

| Folder | Content |
| --- | --- |
| `tools/` | `stu-flash.py` flashes, `stu-original.py` gets Asus's firmware from its download, `stu-mcu.py` shows the state and repairs, `stu-bitperfect.py` watches PipeWire for the LED, `cm-dump.py` reads the USB chip's firmware, `cm-patch.py` builds the fix in it, [not flashed](docs/cm6631a-firmware.md#the-patch-not-flashed) |
| `linux/` | systemd units and the udev rule |
| `rust/` | the new firmware, [described here](rust/README.md) |
| `tests/` | all tests, the emulator, and the check on the real device |
| `docs/` | [flashing](docs/flashing.md), [Linux tools](docs/linux.md), [hardware and protocols](docs/hardware.md), [the USB chip and the bad lock](docs/cm6631a-firmware.md), [development](docs/development.md) |

## License

[MIT](LICENSE), for what is in this repository. Asus's firmware is not in it.
