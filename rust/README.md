# New firmware for the Xonar Essence STU's controller

Replaces Asus's V1.02 on the Nuvoton M058ZAN, a Cortex-M0. It does what the original does,
without its bugs. See [flashing](../docs/flashing.md) to install it,
[development](../docs/development.md) to build and test it, and the
[main README](../README.md#what-was-tested) for what was tested on the device.

It is not a clean-room project: it was written with knowledge of the original, from its
disassembly and the data sheets. It contains none of Asus's code.

## Different from the original

- no sample rate change gets lost; about 0.25 s of silence per change, not 2 s (in the
  emulator; on the device, at most 0.6 s from the start of playback)
- S/PDIF stays silent while the data is not PCM (Dolby, DTS), and comes back by
  itself after an error
- the BIT PERFECT LED goes off when ASIO playback ends
- buttons are debounced; damaged commands do not block later ones
- keeps looking for a missing signal
- makes the clock chip lock anew right after the USB chip's first stream, which leaves it
  badly locked otherwise, and watches for a bad lock besides (see
  [hardware](../docs/hardware.md#bad-lock-of-the-clock-chip))
- a watchdog restarts the controller within 4 to 13 s if it hangs
- at a restart after an error the outputs are off
- more commands, see below

Settings in the data flash have the original's format. Page 0 of the data flash
(the bootloader's checksum) and the bootloader itself are never written.

## Commands

Those of the original ([list](../docs/hardware.md#commands-over-usb)), and:

| Command | Data | Reply |
| --- | --- | --- |
| 9 diagnostics | – | 10 bytes, see below |
| 10 clock counters | – | 16 bits each, low byte first: bad locks of the clock chip repaired by the watch; relocks after the USB chip's first stream; "rate changed" signals without a new rate |
| 11 hang, to test the watchdog | `WATCHDOG` | none |
| 12 prepare for an update: outputs and watchdog off for 10 s | `UPDATE` | `5A`, after that |

Unknown commands get the reply `FF`.

`stu-mcu status` shows the diagnostics. They are, low bytes first:

| Bytes | Content |
| --- | --- |
| 1 | what has restarted the controller: 1 power, 2 reset pin, 4 watchdog by hardware, 8 and 16 low voltage, 32 the firmware itself after an error, 64 the firmware itself after a hang. The bootloader clears some of them |
| 4 | time since the start, in steps of 5 ms |
| 2 | setups for a signal |
| 2 | signal changes during a setup, which the original would have missed |
| 1 | failed I²C transfers, 255 for that many or more |

## Structure

| File | Content |
| --- | --- |
| `main.rs` | start and main loop, one round per tick of 5 ms |
| `player.rs` | follows the signal of the selected input |
| `audio.rs` | the three audio chips |
| `usb_chip.rs`, `signal.rs` | the USB chip's status, sample rates |
| `commands.rs` | commands from the computer |
| `settings.rs` | input and gain in the data flash |
| `board.rs`, `button.rs`, `leds.rs` | pins, buttons, LEDs |
| `mcu/` | the controller's own units; the only unsafe code |

The only interrupts are the timer and the watchdog. Rate changes are found in three ways:
the edges that the chip latches, the pin's level, and a second look after each setup.
