//! Restarts the chip if the main loop hangs.
//!
//! First by interrupt, 0.1 s later by hardware. After the latter the chip starts
//! its bootloader, which may then wait for an update instead of going on.

use super::{CLOCK, CORE, PERIPHERAL_CLOCKS, Register, Restart, SYSTEM, unlock};
use crate::board;

const CONTROL: Register = Register::at(0x4000_4000);
const CLOCK_SOURCE: Register = Register::at(CLOCK + 0x14);
const OSCILLATORS: Register = Register::at(CLOCK);
const RESET_CAUSES: Register = Register::at(SYSTEM + 0x04);

/// Enable, interrupt after 2^16 clocks and then reset, start counting anew. The
/// bits for the flags stay 0, since writing 1 clears them.
const RUN: u32 = 6 << 8 | 0x80 | 0x40 | 0x02 | 0x01;
const INTERRUPT_FLAG: u32 = 0x08;
const INTERRUPT: u32 = 1 << 1;

/// The oscillator of its own has 10 kHz, give or take half of it: 4.4 to 13 s.
/// It also runs if the crystal fails.
pub(super) fn start() {
    unlock();
    OSCILLATORS.modify(0, 1 << 3);
    CLOCK_SOURCE.modify(0, 3);
    PERIPHERAL_CLOCKS.modify(0, 1);
    // an old flag would restart the chip at once, and again and again
    CONTROL.write(RUN | INTERRUPT_FLAG);
    Register::at(CORE + 0x280).write(INTERRUPT);
    Register::at(CORE + 0x100).write(INTERRUPT);
}

pub(super) extern "C" fn interrupt() {
    board::fail_safe(Restart::Hang)
}

/// Has to be called at least every 4 s. Only from places that a hang would not
/// reach: not from interrupts or waiting loops.
pub fn feed() {
    unlock();
    CONTROL.write(RUN);
}

/// Until the next [`feed`].
pub fn stop() {
    unlock();
    CONTROL.write(0);
}

/// What has restarted the chip: 1 power, 2 reset pin, 4 watchdog, 8 and 0x10 low
/// voltage, or a [`Restart`]. The bootloader clears some of them. Its own way to
/// start the firmware, 0x20 in the register, is left out.
pub fn reset_causes() -> u8 {
    RESET_CAUSES.read().to_le_bytes()[0] & 0x1F | super::restarts()
}
