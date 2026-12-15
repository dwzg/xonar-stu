# The USB chip's firmware, and the bad lock of the clock chip

On Windows, the first stream after the STU is switched on leaves the clock chip CS2000
badly locked: noise with the music faint in it, until the CS2000 locks anew
([the symptom](hardware.md#bad-lock-of-the-clock-chip)). The controller's firmware V2.00
makes it lock anew right after that stream. This page is about the cause, which is in the
USB chip, a C-Media CM6631A, and its firmware:

- **The cause, measured**: until its first stream the USB chip runs its master clock
  (MCLK), the CS2000's reference, at 128 times the sample rate: 6.144 MHz at 48 kHz,
  below what the CS2000 accepts. The controller sets the CS2000 up against it after
  power-on. The first stream switches MCLK to 256 times, and the CS2000 follows, badly.
  Writing only those two bits of the USB chip's register `60` does it as well.
- **Why Linux does not show it**: its USB audio driver programs the USB chip as it binds,
  about 1 s after power-on, before the controller sets the CS2000 up.
- **A fix at the root**, in the USB chip's firmware, is built (`tools/cm-patch.py`) and
  **not flashed**, see [why](#why-it-is-not-flashed).

The firmware was read from the STU over USB ([the dump](#the-dump)) and disassembled.

> [!WARNING]
> An erased or damaged CM6631A firmware takes the USB connection with it, and with it the
> only way to flash the controller. Never run C-Media's `FWUpdate.exe` with the STU
> connected. Never send the STU vendor request 3 (`40 03`), and never write `A8` to
> register `8C`: they program and erase the flash. `tools/cm-dump.py` refuses them. A HID
> report whose first byte is 0 writes any register too ([the serial
> bridge](#the-serial-bridge)): only `stu-flash.py` sends such reports, and only to `B3`.

## What is known about the CM6631A on the STU

From its data sheet (Rev. 1.0, 16 pages, a mirror at kyohritsu.com) and the board:

| | |
| --- | --- |
| CPU | an 8051 inside, running firmware from an external parallel flash: "Max. 64KB, 55ns" |
| Flash | U7, cFeon EN39LV010-70: 128 KB parallel NOR, TSOP-32, of which 64 KB can be addressed (XPEE_A0 to A15, pins 65 to 81; data XPEE_D0 to D7, pins 41 to 48; CEN 82, WRN 83, RDN 84) |
| Clocks | X2, 12.000 MHz crystal, for USB and an internal PLL; OSC3, 49.152 MHz, on XD6 (pin 20); OSC2, 45.1584 MHz, on XD7 (pin 21). The data sheet: "Only single 12MHz crystal input is required (embedded PLL function) or optional oscillator inputs" |
| To the controller | slave I2C (XSSDA 56, XSSCL 57) at address `10`, the status register; XGPIO_7 (pin 54) is P0.7, "rate changed"; XPWDN (pin 19) is P0.6, with a 4.7 kΩ pull-up, low before and during the first stream |
| Other | XRST (pin 98) resets the chip; XTEST (pin 99) high selects a "test mode" |

The audio clock the STU reports through its feedback endpoint is the same in the first
stream and later ones (48,000 Hz, 0.7 ppm from the PC's USB clock, measured on Windows):
the rate is right throughout, only MCLK's ratio to it changes.

## C-Media's tools

Found on diyaudio.com, not in this repository: they are not ours to publish. Kept in
`re/cm-tool`, which git ignores:

| File | SHA-256 |
| --- | --- |
| `Firmware_Tool_2.1.0.9.zip` | `34c4f69fe1aa4ecb5fef8899daac3d70060578907977dcf35b6c50dac997387c` |
| `CM6631AConfigurateTool.zip` | `fc1464cdae8866525518f5968e66fa51346437672286ebfbd00c910427bb14d7` |
| `CM6631A_firmware_for_PCM5102A_32bit_384k.zip` | `dd39b1c7bf80be1c929ff67aea0450bde033210af67e3e174703beaddbf01aea` |

None of them was run. `FWUpdate.exe` and `FPGATEST.sys` were decompiled with Ghidra 12.2.

### The update tool, `Firmware_Tool_2.1.0.9`

- The manual (Rev. 1.9, December 2012) offers two functions: erase, and update from a
  `.hex` file. Its code also has a read, used to verify what it wrote, and a function
  that saves the flash to a file.
- With the chip in normal operation, `FWUpdate.exe` sends its requests as IOCTL `222148`
  through `CMFWUpdate.sys`, which passes them on to the USB audio driver. In the boot mode
  (`VID_0D8C&PID_5200`) it sends them as IOCTL `220014` to `FPGATEST.sys` ("IsoUsb
  Driver" 1.0.7.1 by C-Media), which makes them vendor requests to the device. The buffer
  is the same: request, direction, wIndex, wValue, length, data.
- The requests, all vendor requests to the device:

| Request | wValue | Data | What it does |
| --- | --- | --- | --- |
| `40 01` | register | the value | write a register of the flash controller |
| `C0 02` | register | 1 byte back | read one |
| `40 03` | flash address | bytes | a bus cycle to the flash: the erase sends the flash's command sequences with it (`5555`←`AA`, `2AAA`←`55`, `5555`←`80`, …, `10` for the chip, `30` for a sector), the update its data |
| `40 05` | 0, wIndex 1 or 0 | | "Bypass 8051" on or off |
| `40 05` | 1, wIndex 1 or 0 | | hold the 8051 in reset, release it |

- The registers: `88`/`89` flash address, `8A` the data read, `8C` control. `8C` gets `28`
  before an access, `43` starts a read cycle (bit 0 reads 1 while it is busy), `A8` comes
  before programming.
- Its read: bypass on, `8C` = `28`, then per byte `88` = address, `8C` = `43`, poll `8C`
  until bit 0 is clear, read `8A`. Then bypass off, and the 8051 reset (100 ms). It reads
  `7FFF` bytes, `FFFF` for devices with the IDs `19E7` and `19E8`.
- Its update clears the signature at `2026` first and writes `55 AA` there last.

**These requests are answered by the chip's hardware, not by its firmware.** The loader
jumps to the application only if `2026` holds `55 AA`, otherwise it loops in place, and
the update tool is built to erase and write a chip in that state (the boot mode) with the
same requests. And
on the STU they are answered while the 8051 is bypassed, cut off from its code. So no
disassembly could show them to only read. The read is safe for another reason: it never
sends request 3, and the flash ignores a program or erase without its unlock cycles.

### Firmware images

- `CM6631AConfigurateTool/UsbDAC.Bin` is Intel hex despite its name: C-Media's reference
  firmware, from address `2000`, which the configuration tool (`CM6631ADACKit.exe`, with a
  manual) adapts.
- `CM6631A_firmware_for_PCM5102A_32bit_384k.hex`: a third party's build, 20,879 bytes at
  `0000` to `6F72`. Below `2000` is the loader (see above), from `2000` the application.
  The end record has 8 data bytes, `66 31 01 02 0D 8C 00 04`: chip 6631, VID `0D8C`, PID
  `0004`, presumably checked by the update tool.
- At `2033` a USB device descriptor: `12 01 00 02 EF 02 01 40 8C 0D 04 00 …`.
- The reference firmware's own setup handler takes the standard requests 6, 8, 9, 10 and
  11; the others are answered by the hardware. Of the vendor requests it handles `40 11`
  and `40 12`, and passes any other to a table of handlers.

## The dump

`tools/cm-dump.py` repeats the update tool's read. It also reads the chip registers
described below (`regs`), and writes register `60` with one of three values for the test
of the cause (`clock60`); its allowlist refuses every other transfer. It needs root for
the USB device node, and refuses to start while the STU plays:

    sudo tools/cm-dump.py probe                    # one read of register 8C
    sudo tools/cm-dump.py dump re/cm6631a-stu-a.bin
    sudo tools/cm-dump.py dump re/cm6631a-stu-b.bin
    cmp re/cm6631a-stu-a.bin re/cm6631a-stu-b.bin

**Measured on the STU** (Linux, `snd-usb-audio` bound; the requests need no claimed
interface):

- The probe reads `8C` = `28` in normal operation, the update tool's value before an
  access.
- **In one long bypass the chip resets itself** after 1 to 2 KB, about 2 s: a read fails
  with `EPROTO`, the chip leaves the bus without a reset from the host, and connects again
  2 s later with its firmware running. Presumably the 8051 does not get to something it
  must do in time. C-Media's tool reads 32 KB in one bypass, so their firmware or chip
  setup differs there.
- So the dump reads in windows of 256 bytes (0.35 s each, about 1.4 ms per byte): bypass
  on, read, `8C` = `28`, bypass off, 3 s pause. Turning the bypass off without the 8051
  reset works.
- Windows still fail at random, with the same self-reset: once in 3 to 7 windows on some
  runs, 2 times in 245 windows on another, 29 in 256 on the next. The tool waits for the
  chip to come back and idle, and reads that window again. Every window also costs the
  controller failed I2C reads of the status register and setups, without sound (74
  setups over both dumps). Collisions with those reads are a candidate for why the 8051
  hangs, unproven.
- Every bypass stops the audio, so it is no tool to run while listening. After a complete
  dump the 8051 is reset, as the update tool does.

**The result:** two dumps, 64 KB each, identical, SHA-256
`908d11075b72f8de78ff082d2366e93ca1e1325ccbc263740283ccd6370ef4f7`. Not in this repository
either: it is Asus's firmware.

| Address | Content |
| --- | --- |
| `0000`–`003F` | the loader, byte for byte C-Media's |
| `2000`–`6C7E` | Asus's application, 19 KB; `55 AA` at `2026` |
| elsewhere | `FF` |

- A different build from the reference: about 1,500 of 20,480 bytes agree by position.
- Strings: `ASUSTek`, `Xonar Essence STU`, and C-Media's defaults (`USB2.0 Audio Device`,
  `SPDIF Output`, `Line In`, …).
- Two device descriptors: `0B05:17CD` at `203A`, the one the STU shows, bcdDevice 1.03;
  and `0B05:27CD` at `220B`, presumably for another mode.

## What the firmware does

Read from the disassembly (Ghidra 12.2, 8051; about 80 % of the code reached after
seeding the entry points that tables of function pointers hide). Addresses are in the
dump. **Read from the code** unless marked as measured.

### Layout


| Address | |
| --- | --- |
| `2000` | reset → `2028`; external interrupt 0 (`2003`) only sets a flag; timer 0 → `5F7D`; external interrupt 1 → `47C6`, the USB interrupt: status in XDATA `0020`/`0021`, acknowledged through `0022`/`0023`; serial port → `54A8` |
| `203A`–`2562` | descriptors: UAC2 at high speed (`2056`), at full speed (`214B`), UAC1 (`2227`, `22FD`), strings |
| `352C` | the playback setup, see [the first stream](#the-first-stream) |
| `31C9` | setup requests. Standard: GET DESCRIPTOR `3C86`, SET CONFIGURATION `5730`, GET INTERFACE `57F1`, SET INTERFACE `4FFE`; the hardware answers the others. Class requests go to handlers by entity through tables (entity types at `68E0`). Vendor: `40 11`, `40 12`, `C0 13` |
| `4552` | setup of the chip: after power-on, and presumably on resume from USB suspend |
| `4040` | the I2C slave at address `10`, see below |
| `6910` | the clock's rate ranges for GET RANGE: 44.1 to 192 kHz |
| `69F1` | rates, 5 bytes each: the rate (3 bytes), its index × 8, kHz: 32, 44.1, 48, 64, 88.2, 96, 176.4, 192, 8, 16 kHz |

The chip's own registers are reached through XDATA: register number in `00` (and `27`
for the high byte), data in `02`/`03`, command in `01` (`04` write a byte, `14` write
two, `0C` read into `04`). The USB requests `40 01` and `C0 02` reach the same registers.
**Measured**: `C0 02` reads back all six constants the boot code writes (`29` = `26`, `2E`
= `CD`, `6D` = `10`, `C0` = `01`, `E6` = `40`, `FC` = `B8`), and `18`/`19` = `0249`.
`tools/cm-dump.py regs` reads the registers of this section.

| Register | |
| --- | --- |
| `08` | playback endpoint `05`: bits 6 to 3 the rate's index (1 = 44.1 kHz … 7 = 192), bits 2 and 1 the format, bit 0 set while it streams. Endpoints `06`, `07`, `88`, `89`, `8A` have `0A`, `0B`, `0C`, `0E`, `0F` |
| `09` | sent after `08`; the playback setup writes 0 |
| `60` | audio clocks: bits 6 and 5 the MCLK ratio (`00` 128 fs, `01` 256 fs), bit 4 a flag, bits 2 to 0 the rate (44.1 kHz `1`, 48 `2`, 88.2 `4`, 96 `5`, 176.4 `6`, 192 `7`), bit 7 set. See [the cause](#the-cause) |
| `61` | bits 3 and 2 the BCLK ratio (`00` 64 fs, `01` 128 fs), bits 1 and 0 the word length by format |
| `73` | clock select, bits 2 to 0: 44.1 kHz `4`, 48 `1`, 88.2 `6`, 96 `2`, 176.4 `7`, 192 `3`; `0` after power-on |
| `C1`, `1A` | clock, by format and from a table at `6A91` (`6A41` is identical) |
| `B2` | bit 7 is XGPIO_7, "rate changed" |
| `B3` | GPIO outputs. The HID reports `00 00 00 00 00 B3 01 xx` that start the controller's bootloader write this register, see [the serial bridge](#the-serial-bridge) |

### The serial bridge

The controller's commands, and the bootloader's packets when flashing, go through the
HID interface, which the firmware bridges to its serial port:

- **To the controller**: SET_REPORT on the control endpoint (`49EA`, output report). The
  first byte is the count, at most 15; the bytes go into a send ring of 16 bytes
  (IRAM `B8`–`C7`), which the serial interrupt (`54A8`) empties. If the ring is full, the
  request waits.
- **From the controller**: the serial interrupt puts received bytes into a ring of 16
  (`A6`–`B5`). Each pass of the main loop (`5E25`, only while USB is configured), `5831`
  moves up to 15 of them into one report of 16 bytes on endpoint 4 IN, written byte by
  byte into the registers `30`–`3F` and armed with `48`. The next report waits until the
  computer has fetched this one (flag `19`). The endpoint is polled every 1 ms
  (bInterval 4, high speed).
- **Serial port**: mode 1, timer 1 reloading `FF`, which at 48 MHz gives the 125,000 baud
  measured on the controller.
- **Register access**: an output report whose first byte is 0 is no serial data. Bytes 4
  and 5 are a register address, byte 6 a count (at most 9), and the values follow: the
  firmware writes them to the registers from that address on (`4A34`, with its own write
  routine `5D63`). Address `00FF` instead sets up a read. So `00 00 00 00 00 B3 01 xx`
  writes `xx` to `B3`, the GPIO outputs, and a report like it could write any register,
  `8C` included.

So the USB chip passes a 64-byte packet of the bootloader on in about 5 ms each way on the
serial port and 5 reports, 5 ms on USB. It is not why flashing takes 8.5 minutes, about
1.7 s per packet: `stu-flash.py` spends about 0.3 s of that sending six reports 50 ms
apart, as Asus's updater does, and the rest is presumably the controller's bootloader,
which is read-protected. Not measured per packet.

### The status register

The controller's I2C read of register 0 is served by the 8051 (`4040`): it sends register
`08`, bit 7 added while a flag is set, then register `09`, and clears XGPIO_7. So the
status is register `08`: the documented rate code in bits 5 to 3 is the rate's index.

**Bits 2 and 1 are the format.** SET INTERFACE with an alternate setting other than 0
(`4D0E`, for endpoint `05` → `5543`) calls the playback setup (`352C`) with `11` for
alternate setting 2 (24 bit) and `00` for alternate setting 1 (16 bit). After power-on
they read `01`, which no stream writes: the register's reset value. So bit 2 goes to 1 at
the first stream and stays, as measured on Windows. Alternate setting 0 clears bit 0
(`5D05`).

### The first stream

The playback setup (`352C`):

1. raises XGPIO_7 if the format bits or register `09` change. At the first stream after
   power-on they always do (`01` → `11`), so the controller gets "rate changed" without
   a change of rate;
2. sets the rate and format bits of `08`;
3. writes `60`/`61`, `09`, `C1`, `1A`, and last the clock select `73`, for the rate and
   format;
4. sets bit 0 of `08`.

C-Media's reference image has the same routine (`3087`), but writes `73` first.

A SET CUR of the sample rate (`4152`, clock source `12`) looks the rate up in the table at
`69F1` (unknown rates become 48 kHz) and, for endpoint `05`, puts it into the rate bits
of `08` (`4B42`), raising XGPIO_7 when it differs.

**Nothing at boot writes `73`, `60`/`61`, `C1` or `1A`.** Until the first stream the
audio clocks run on the registers' reset values; every later stream writes the same
values again, or those of another rate. **Measured** with `cm-dump.py regs`, after
switching the STU on with no driver on its audio interfaces, and after a stream of
48 kHz, 24 bit:

| Register | After power-on | After a stream |
| --- | --- | --- |
| `08` | `12`: 48 kHz, format `01` | `16`: 48 kHz, format `11` |
| `60`/`61` | `92` `06` | `A2` `06` |
| `73` | `00` | `01` |
| `1A` | `00` | `C0` |
| `C1` | `E4` | `E4` |

## The bad lock

### The cause

The playback setup writes, for 44.1/48, 88.2/96 and 176.4/192 kHz:

| Register | 44.1 / 48 kHz | 88.2 / 96 kHz | 176.4 / 192 kHz | After power-on |
| --- | --- | --- | --- | --- |
| `60` | `A1` / `A2` | `A4` / `A5` | `86` / `87` | `92` |
| `61` | `04` + format | `00` + format | `00` + format | `06` |
| `73`, bits 2-0 | `4` / `1` | `6` / `2` | `7` / `3` | `0` |

What the bits mean shows in C-Media's reference image: in another branch (bit `1C` set,
presumably the configuration tool's settings) it builds the same registers from the
tool's options instead of constants. Register `60` = `80` + MCLK option (byte `1009`) ×
`20` + a flag (`1006` bit 4) + the rate; register `61` = BCLK option (`1008`) × 4 + the
format. The tool offers ×128, ×256, ×512 for MCLK and ×64, ×128, ×256 for BCLK, in that
order, and C-Media's image for the PCM5102A, which needs BCLK at 64 fs, stores 0 for
BCLK. So the STU's values mean:

| | 48 kHz | 96 kHz | 192 kHz | After power-on (48 kHz) |
| --- | --- | --- | --- | --- |
| MCLK | ×256: 12.288 MHz | ×256: 24.576 MHz | ×128: 24.576 MHz | **×128: 6.144 MHz** |
| BCLK | ×128 | ×64 | ×64 | ×128 |

That fits the controller: for USB it sets the CS2000's reference divider to 1 at 44.1 and
48 kHz and to 2 above, which puts each of these references into the 8 to 14 MHz that the
CS2000 needs behind its divider ([data
sheet](https://www.mouser.com/datasheet/2/76/cirrus%20logic_cs2000-cp_f2-1159910.pdf),
RefClkDiv). The 6.144 MHz after power-on are below that range, and no divider helps.

So: the controller sets the CS2000 up about 1 s after power-on, against MCLK at 128 fs,
out of its range. The first stream doubles MCLK; the CS2000 follows without reporting
Unlock, but badly, until it is made to lock anew. Later streams only switch between
references in range.

### How it was found

On Linux, with the audio driver kept off the STU's audio interfaces after power-on: with
`/sys/bus/usb/devices/usbN/interface_authorized_default` set to 0 before switching the
STU on, its interfaces come up unauthorized, and the controller's HID interface is then
authorized alone. Requests went out over usbfs. The DAC's bit 7 and the controller's
counters were read over HID while it ran.

**Bit 7 of the DAC is also set for a moment whenever the CS2000 locks anew.** With V2.00's
relock after the first stream, every test showed such a pulse together with the relock,
bad lock or not. So the tests below ran on a build without that relock, which has only
the watch: a repair by the watch, after bit 7 on two reads 0.5 s apart, marks a bad lock
that lasted.

**Reproduced**: Windows's requests for its first stream (alternate setting 2, 0, SET CUR
48 kHz, 2), 12 s after power-on, left the CS2000 badly locked, and the watch repaired
it. The Linux driver's probe, sent after the controller's setup, did not: it switches
between 16 and 24 bit, and the controller set the chips up again for each.

**Narrowed down**, without any audio data:

| Requests | DAC's bit 7 | Controller's setups before it | Repaired by the watch |
| --- | --- | --- | --- |
| alternate setting 2 | 1 at 0.36 s | none | yes |
| 2, then 0 at once | not caught | none | yes |
| SET CUR 48 kHz, then 2 | 1 at 0.35 s | none | yes |
| 2, 0, SET CUR 48 kHz, 2 (Windows) | 1 at 0.31 s | none | yes |

The first streaming alternate setting is enough; the order, the rate, staying in it and
the audio data play no part, and the controller does nothing in between.

**Confirmed** with `cm-dump.py clock60`, with V2.00: register `60` alone, 15 s after
power-on, nothing else (`08`, `73`, `1A` unchanged, so the relock does not fire):

| Write | DAC's bit 7 | Repaired by the watch |
| --- | --- | --- |
| `92` to `B2`: the MCLK bits only, 128 to 256 fs | 1 from 0.4 s after the write | yes, after 3 s |
| `92` to `82`: the flag only | 0 for 10 s | no |

The result does not depend on what the bits are called: changing bits 6 and 5 of `60` after
the controller's setup causes the bad lock.

### Fixes

- **In the controller** (V2.00): it reads the USB chip's status every 50 ms until bit 2
  goes from 0 to 1, and 50 ms later makes the CS2000 lock anew. Measured against the
  reproduction: the relock is done about 0.4 s after the request, about 0.1 s after the
  bad lock sets in, and nothing is left. The watch stays as a second line. The controller
  cannot do better: before the first stream no divider brings MCLK into range.
- **On the host**: select a streaming alternate setting, and 0 again, as soon as the STU
  connects. Linux's driver happens to.
- **In the USB chip's firmware**: program the clocks for 48 kHz at boot. Built, not
  flashed, see below.

## The patch (not flashed)

`tools/cm-patch.py DUMP` patches a dump made with `cm-dump.py` (SHA-256 `908d1107…`) and
writes `re/cm6631a-stu-patched.bin` (SHA-256 `e994dd77…`); neither is in this
repository, both are Asus's code. It changes 72 bytes:

- `4623`: the setup routine `4552` ends with `LCALL 5DE6` (GPIO 5 on, register `B3`),
  then returns. The call goes to `6C80` instead.
- `6C80`–`6CC5`, in the empty flash after the firmware (it ends at `6C7E`), new code:

```
6C80  PUSH 04                keep R4 as the original leaves it
      R7 = register 08       (LCALL 5F39, the firmware's read)
      CJNE A,#12,end         only in the state after power-on: 48 kHz, format 01,
      R7 = register 73
      ANL A,#07; JNZ end     and the clock not selected yet
      60/61 = A2 06          (LCALL 5EC8) MCLK 256 fs, BCLK 128 fs, 24 bit
      1A = C0                (LCALL 5D63)
      73 = (73 & F8) | 01    clock select for 48 kHz, last, as in 352C
end   POP 04
      LJMP 5DE6              the original call, which returns to the caller
```

The values and their order are the playback setup's for 48 kHz, 24 bit (`352C`); the
tool checks them against its code (`3510`, `35E2`, `359E`, the table at `6A91`). Register
`08`, the status the controller reads, is not written: the controller sees what it sees
today. The first stream at 48 kHz then writes the same values again and changes no
clock; one at another rate changes the rate, which the controller sets up for anyway.
At 16 bit only the word length in `61` changes.

**Checked**, without the device:

- Ghidra decodes the patched image as above.
- The tool runs the end of `4552` from `4623` on the original and the patched image in a
  small 8051 emulator that models the register window as the helpers use it (register
  in `00`/`27`, data in `02`/`03`, command in `01`: bit 2 starts, bit 3 reads, bit 4
  writes 2 bytes; inferred from the helpers). After power-on the patched image writes
  `60`/`61`, `1A`, `73`, then `B3` as before, and leaves `R0` to `R7`, `A`, `DPTR` and
  the stack pointer as the original does. With the clocks already programmed or another
  status in `08` it writes nothing more than the original.
- `tests/test_cm_patch.py` repeats that, and is skipped without the dump.

**Not known**, and only the device would tell:

- When `4552` runs. Its constants are in the registers right after power-on, so at
  least then; it is also reached through a table of handlers (`5F2D`) and from `5E82`,
  which looks like a resume from USB suspend
  (it writes `FB` = `3B`, its counterpart `5EA6` writes `BB` and clears GPIO 5). After a
  suspend in which the chip kept its registers, the patch does nothing; if it lost them,
  it programs 48 kHz again, presumably before any stream, but possibly after the
  controller's setup: then it would bring the bad lock back once, as today.
- Whether the register window is ever used from an interrupt while `4552` runs; the
  original's own writes there would have the same problem.
- One more byte of stack than the original (the `PUSH`), and `PUSH 04` assumes register
  bank 0, as the firmware's helpers do (`MOV R2,06`).

### Why it is not flashed

The controller's V2.00 already makes the CS2000 lock anew
after the first stream, and the gain is the fraction of a second before that relock.
Writing the USB chip's flash needs request `40 03` and `A8` in `8C`, which every tool here
refuses. The chip resets itself during long bypasses, so a write would be interrupted
and resumed many times, with sectors erased in between. If it ends in a broken
application, C-Media's boot mode (`0d8c:5200`, see above) should still accept a new
image, provided the signature at `2026` is written last; that mode has never been seen
on this STU. Without it, a dead USB chip takes the audio and the only USB path to the
controller with it, until the TSOP-32 flash is written with a programmer. So, if ever:
first read the flash with an external programmer, then write the application sectors
(`2000` up) only, the signature last, and read everything back.

## Not known

- Whether the bad lock happens with Asus's firmware too. Its setup at power-on is the
  same, and on the first stream it writes the CS2000's registers again with the same
  values, which does not make it lock anew; so presumably yes, on Windows.
- Whether S/PDIF can show it: what the CS2000's reference is with S/PDIF selected.
- What register address `00FF` of the HID register access reads, and how. A host could
  also program the clocks right after the STU connects with that access; not tried.
