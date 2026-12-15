# What is known about the Xonar Essence STU

From Asus's firmware V1.02 and its updater, the data sheets, and measurements on one
device. **Measured** marks what was seen on the device. The rest is how the firmware
uses the hardware; the circuit board itself was not examined.

## Chips

| Chip | Job | I²C address (8 bit) |
| --- | --- | --- |
| C-Media CM6631A | USB audio, USB ID `0b05:17cd` | `10` |
| Nuvoton M058ZAN | controller: Cortex-M0, 12.000 MHz crystal (see below), 32 KB flash, 4 KB RAM | – |
| TI PCM9211 | S/PDIF receiver and digital switch | `80` |
| TI PCM1792A | DAC | `98` |
| Cirrus Logic CS2000 | clock | `9C` |

Audio does not pass through the controller. It sets up the other chips, and handles
buttons, LEDs, output relays and commands.

## Controller pins

| Pin | Direction | Meaning |
| --- | --- | --- |
| P0.0 | in | "bit perfect", high while the computer says so, see below |
| P0.1 | in | PCM9211 ERROR: high without a usable S/PDIF signal |
| P0.4 | in | falls when the S/PDIF rate changes |
| P0.5 | in | input button, low while pressed |
| P0.6 | in | USB chip pin 19, XPWDN: "external device power down control signal (default tri-state)", with a 4.7 kΩ pull-up: high while the USB chip does not drive it. **Measured** 0.02 V before and during the first stream after switching on. While high, the PCM9211 is switched to its unused ADC before a setup |
| P0.7 | in | USB chip pin 54, XGPIO_7: rate changed, high until the USB chip's status is read (**measured** by its effect). Set by the USB chip's firmware when a stream's rate or format changes, so also at the first stream after power-on |
| P1.0 | in | gain button, high while pressed |
| P1.2 | out | high gain |
| P1.4 | out | reset of the audio chips, low for 130 ms at the start |
| P1.6 | – | not bonded out in the QFN-33 package; Asus's firmware sets it low anyway |
| P2.2, P2.3 | out | connect the analog outputs, 6.9 and 7.2 s after the start |
| P2.4, P2.5, P2.6 | out | LED shift register: data, clock, latch |
| P3.0, P3.1 | – | serial port to the USB chip: 125,000 baud, from the divider Asus's firmware uses for 115,200 at 11.0592 MHz |
| P3.2 | out | switches the analog stage to the AUX input |
| P3.4, P3.5 | – | I²C data and clock |
| P3.6 | out | a blue LED inside the case, toggled about once a second as a heartbeat |

The crystal is marked 12.0, and **measured** by the firmware's tick against a PC's clock: 4.6075 ms
instead of 5 ms, so 12.000 MHz. Asus's firmware and the Rust firmware both calculate with
11.0592 MHz, so all their times are 7.8 % shorter than written, alike.

LEDs, 16 bits, highest first: `01` USB, `02` coax, `04` Toslink, `08` AUX, `10` high
gain, `20` low gain, `40` bit perfect.

## USB chip status

Register 0 of the USB chip. Bit 6 set: invalid. Bits 5 to 3 are the rate:

| 1 | 2 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- |
| 44.1 kHz | 48 | 88.2 | 96 | 176.4 | 192 |

Bits 2 and 1 are the format: `01` after power-on, `11` for 24 bit and `00` for 16 bit
once a stream has set them. Bit 0 is set while a stream runs. So bit 2 is 0 only until the
first stream with 24 bit. From the USB chip's firmware, which serves this register
([details](cm6631a-firmware.md#the-status-register)); bit 2 is also **measured**.

The chip stretches the I²C clock, and reading the status ends the signal on P0.7.

## Bit perfect

The computer switches P0.0 with a USB control request to the USB chip: type `40` (vendor,
to the device), request 7, value 1 for on or 0 for off, index 0, no data. **Measured** with
the Rust firmware: the LED lights on 1, and the controller sets nothing up again.

Asus's Windows driver (10.0.12.17, from its disassembly) sends 1 when an ASIO program starts
to play, right after it opens the stream, and 0 when it stops. It does not check whether the
music is unchanged. It has nothing else that is special to the STU, except that ASIO uses 24
bits by default, and nothing against the noise.

The USB chip has no time limit: the LED stays on if the program dies.

## Setup for a sample rate

**Measured** for USB: the registers below, at all six rates.

| Rate | CS2000 `16` | PCM1792A `14` |
| --- | --- | --- |
| 44.1, 48 kHz | `10` (S/PDIF: `08`) | `02` (128 times oversampling) |
| 88.2, 96 kHz | `08` | `00` (64 times) |
| 176.4, 192 kHz | `08` | `01` (32 times) |

In the original's order:

1. mute: PCM9211 `6A` = `01`
2. read the rate: USB chip, or PCM9211 `38` for S/PDIF (`8`/`9`, `B`/`C`, `E`/`F` for
   the three rows above)
3. connect the input. USB: PCM9211 `6E` = `0F`, `6F` = `48`, `60` = `45`, `6B` = `44`,
   `6C` = `00`. S/PDIF: `37` = `00`, `6B` = `00`, `6D` = `00`, `6F` = `48`; before that
   `34` = `01` for coax, `C3` for Toslink
4. CS2000 `03` = `01`, `05` = `01`, `07` = `10`, `16` as above
5. PCM1792A `12` = `D0`, `14` as above
6. end the mute: PCM9211 `6A` = `00`, PCM1792A `12` = `50`

The original waits about 100 ms after each write, so all of it takes about 2 s.

The CS2000's register `04` is never written, so it runs as a frequency synthesizer from its
reference clock, not from CLK_IN: its output is the reference divided by 1 (`16` = `10`) or 2
(`08`), with the ratio `00100000`, which is 1.0 in this mode. With USB the reference is the
USB chip's master clock: 256 times the rate at 44.1 to 96 kHz, 128 times at 176.4 and
192 kHz, so 11.3 to 24.6 MHz, which the divider brings into the 8 to 14 MHz the CS2000
needs. From the USB chip's firmware, and confirmed by [the bad
lock](cm6631a-firmware.md#the-cause). With S/PDIF it is not known.

## Bad lock of the clock chip

**Measured** on Windows 11 with Microsoft's USB audio driver, with the new firmware before
it relocked the clock chip: after the STU was switched on, the first stream brought noise,
with the music faint in it, and it stayed. The controller's registers were all right for
the rate (48 kHz), it had set up only once, and nothing pointed to a lost rate change. So
it is a fault of its own, beside the lost rate changes.

| Tried | Noise |
| --- | --- |
| reset of the PCM1792A (`14` = `42`), its registers written again | stays |
| PCM9211 muted, so that the DAC gets zeros | stays: it is not in the data |
| full setup for USB again (command 1), with the same values | stays |
| 16 bits instead of 24 | stays |
| 96 kHz, then 48 kHz again | gone |
| only CS2000 `16` = `08`, then `10` again | gone |

The CS2000 locks anew only when a register such as the divider changes; writing the same
value does not do it. Its Unlock bit (`02`, bit 7, sticky until read) was **not** set in
the bad state.

Bit 7 of the PCM1792A's register `16` (22), which the data sheet calls reserved, shows it:
`83` with the noise (bits 0 and 1 are the zero flags, so `03` is silence), `03` or `00`
without. In normal playback at all six rates it was never set, except for a moment
whenever the CS2000 locks anew.

### The cause

**Measured**: it is the **first stream after the STU is switched on**, 6 times in 6 tries
on Windows, each time 10 s or more after switching on. Windows asks only for the clock's
range, volume and mute when the STU connects, and sets nothing until something plays. At
the start of a stream it selects the streaming interface's alternate setting (2 for
24 bit, 1 for 16), selects 0 again 3 to 4 ms later, sets the sample rate (48 kHz, which
the USB chip already reports), and selects the alternate setting again, all within 8 ms.
Later streams and changes of the format do no harm. LRCK stays at 48 kHz throughout (the
PCM9211's rate meter, `37` = `05`).

The USB chip's firmware programs its audio clocks only for a stream, never at power-on.
Until the first stream they run on the registers' reset values, which give a master clock
of 128 times the rate, 6.144 MHz at 48 kHz: below the CS2000's range, and no divider
helps. The controller sets the CS2000 up against it after power-on. The first stream
doubles the master clock, and the CS2000 follows without reporting Unlock, but badly,
until it is made to lock anew.

**Reproduced and confirmed** on Linux, with the audio driver kept off the STU after
power-on: selecting a streaming alternate setting is enough, and so is writing only the
master clock's ratio in the USB chip's register `60` from the host. Linux's driver
programs the USB chip about 1 s after power-on, before the controller's setup, which is
why Linux does not show the fault. All of it in [the USB chip's
firmware](cm6631a-firmware.md#the-bad-lock).

### What the firmware does about it

- 50 ms after the USB chip's status shows its first stream (bit 2 going from 0 to 1,
  read every 50 ms until then), it makes the CS2000 lock anew. Measured on the
  reproduction: the relock is done about 0.4 s after the stream starts, about 0.1 s after
  the bad lock sets in, and nothing is left.
- The watch: while USB plays, it reads the DAC's bit 7 every 0.5 s and makes the CS2000
  lock anew when it is set twice in a row.
- Each setup makes the CS2000 lock anew, by writing the other divider first.
- After that it waits until the CS2000's Unlock bit reads 0 before writing the DAC. The
  PCM1792A's I²C uses its system clock, which in fast mode works only between 8 and
  40 MHz (data sheet), and the CS2000 holds its output low while it locks: a build that
  did not wait had one failed I²C transfer after each power-on.

Not known: whether the original firmware shows it too (presumably, on Windows: its setup
writes the same values), and whether S/PDIF can.

## Commands over USB

HID, interface with reports of 16 bytes and no report ID. Both ways the first byte is
the number of data bytes that follow, and the USB chip passes those on to the
controller's serial port. At most 12 per report to the STU, with 50 ms between reports;
up to 15 come back.

A frame has 15 bytes: `C5`, checksum, `00`, command, length, data, padding. The checksum
is the low byte of the sum from the third byte to the end of the data. Replies look the
same, with the command's number.

| Command | Data | Reply |
| --- | --- | --- |
| 1 select input | 1 USB, 2 coax, 3 Toslink, 0 AUX | `5A` |
| 2 gain | 1 high, 0 low | `5A` |
| 3 show LEDs | 16 bits, high byte first | `5A` |
| 4 write I²C register | chip, register, value | `5A` |
| 5 read I²C register | chip, register | the value |
| 6 version | – | `01 02` |
| 7 blink the LEDs | `22 88 99 44 33 44 44 77` | `5A` |
| 8 show the LEDs one by one | – | `5A` |

`FF` is the reply to errors. Unknown commands get none. **Measured**: 1, 5 and 6.

## Flash

| Address | Content |
| --- | --- |
| `00000`–`03FFF` | firmware image, 16 KB. Asus's uses 8.7 KB of it |
| `1F000` | sum of the image's bytes, 32 bits. V1.02: `000AC615` |
| `1F200`–`1FFFF` | settings, 7 pages of 512 bytes |

Settings are three words: `33CC4211`, `FFFFFFFF`, `965A` + gain (`01` high, `00` low) +
input (1 to 4, with 4 for AUX). Each change goes to the next page, the last valid page
counts, and when all are full they are erased.

**Measured** configuration words: `F8BFFF7D 0001F000`. The chip starts from its
bootloader and is protected against reading. The `config.ini` in Asus's download says
something else. Do not write these words.

## Updating

**Measured**, except where noted. `tools/stu-flash.py` does all of this.

1. Four HID reports `00 00 00 00 00 B3 01 xx` start the bootloader. They set outputs of
   the USB chip, apparently the controller's reset and boot pins: `B3` is the USB chip's
   register of its GPIO outputs. `xx` is `21`, `31`,
   `21`, `61`, followed by 10 ms, 200 ms, 200 ms and 2 s. The USB, COA and TOS LEDs
   blink. **Never send these otherwise.**
2. The bootloader speaks Nuvoton's ISP protocol in packets of 64 bytes, sent in HID
   reports as above. To it: command and packet number (32 bits each, low byte first),
   data. Back: sum of the packet's bytes (16 bits), two unused bytes, packet number + 1,
   data.
3. `AE` connect. Send it once; the answer took 4.5 s. Then start again at packet number
   1 and send `A4` sync, with the number as data, twice.
4. `A6` version (`23` is V2.3), `B1` device ID (`00005803`, M058ZAN), `A2` configuration.
5. `A4` sync with number 1, then `A0` write program: address, size, data. Further data
   goes in packets with command `00`. The last reply has the checksum of what was
   written. `FF` asks for a repeat after a damaged packet.
6. The same with `C3` for the 4 bytes at `1F000`. The bootloader seems to compare them
   with the program before it starts it (not tried).
7. `AB` starts the program. The USB connection stays up throughout.

`A3` erases everything and `A1` writes the configuration. Neither is needed here.

**Measured** too: a reset by the controller's watchdog starts the bootloader, not the
firmware, and it then waited for an update (after one, without switching the STU off in
between). A reset that the firmware asks for itself starts the firmware again.

The USB chip sometimes does not answer the first read of its status after a rate change,
or so it seems: about every third change has one failed transfer, other reads have none.

## Not known

- how the bootloader behaves after an interrupted update
- whether other units have other bootloaders or chips
- whether the controller's watchdog would run on when HID reports start the bootloader.
  `stu-flash.py` has the Rust firmware stop it before, and then the bootloader stays
