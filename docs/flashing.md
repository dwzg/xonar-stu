# Flashing

Works from Linux with Python 3. Asus's updater is only for Windows, and only writes Asus's
firmware.

## Choose an image

**New firmware:** download `STU_V200.bin` from the
[latest release](https://github.com/dwzg/xonar-stu/releases/latest), or
[build it](development.md#build); both give the same file.

**Back to the original:** Asus's firmware is not ours to publish, so you take it from
Asus's download, [STU_V1_2.zip](https://dlcdnets.asus.com/pub/ASUS/Audio_Card/Xonar_Essence_STU/STU_V1_2.zip).
The script checks that it is the right file, and writes `firmware/STU_V102.bin`:

    python3 tools/stu-original.py STU_V1_2.zip

## Flash it

1. **Headphones and speakers off.** Stop all playback. STU, USB hub and computer must not
   lose power or go to sleep from here on.

2. See if the bootloader answers. This writes nothing:

       sudo tools/stu-flash.py probe

   It should report bootloader V2.3 and the chip M058ZAN. Stop here if it does not.

3. Flash. Use the path of your image:

       systemd-inhibit --what=sleep:idle sudo tools/stu-flash.py flash STU_V200.bin

   The tool names the image before it asks you. If it says `UNKNOWN`, and you have not
   changed the firmware yourself, the file is damaged: do not go on.

   Flashing takes 8 to 10 minutes and may seem to stand still at first. Do not interrupt it.
   The USB, COA and TOS LEDs blink meanwhile.

4. Wait 10 seconds, switch the STU off and on, and wait 15 more.

5. Check it. This plays only silence, for two minutes, and needs `aplay` (alsa-utils):

       sudo tests/test_device.py

6. Put the headphones on only after music plays well at low volume.

Asus's updater for Windows overwrites the new firmware with Asus's.

## If it fails

Leave the STU on and run the command again. If the bootloader does not answer then, switch
the STU off and on first.

The bootloader is in memory of its own and starts first, and the tool never writes to it. So
this should always work, but it has not been tried after a real failure. The chip is
protected against reading: nobody can make a backup, or restore a broken bootloader over USB.

How it works is described under [Updating](hardware.md#updating).
