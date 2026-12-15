//! The Nuvoton M058ZAN. All unsafe code of the firmware is in this module:
//! only it can create [`Register`]s, so the rest cannot touch arbitrary memory.

pub mod clock;
pub mod flash;
pub mod gpio;
pub mod i2c;
mod startup;
pub mod uart;
pub mod watchdog;

use core::mem::MaybeUninit;
use core::ptr;
use core::sync::atomic::{AtomicU32, Ordering};

const SYSTEM: u32 = 0x5000_0000;
const PERIPHERAL_RESET: Register = Register::at(SYSTEM + 0x0C);
const WRITE_PROTECTION: Register = Register::at(SYSTEM + 0x100);
const CLOCK: u32 = 0x5000_0200;
const PERIPHERAL_CLOCKS: Register = Register::at(CLOCK + 0x08);
const CORE: u32 = 0xE000_E000;

/// A 32-bit register of the chip.
#[derive(Clone, Copy)]
struct Register(u32);

impl Register {
    const fn at(address: u32) -> Self {
        Self(address)
    }

    fn read(self) -> u32 {
        // SAFETY: registers are created in this module only, from the addresses in
        // the manual. Reading them has no effect on memory.
        unsafe { ptr::read_volatile(self.0 as *const u32) }
    }

    fn write(self, value: u32) {
        // SAFETY: as for read. No register used makes the chip write to RAM.
        unsafe { ptr::write_volatile(self.0 as *mut u32, value) }
    }

    fn modify(self, clear: u32, set: u32) {
        self.write(self.read() & !clear | set);
    }
}

/// Allows writes to the clock and flash control registers.
fn unlock() {
    for key in [0x59, 0x16, 0x88] {
        WRITE_PROTECTION.write(key);
    }
}

/// Switches to the crystal and starts tick and watchdog. Must come first.
pub fn start() {
    // interrupts the bootloader may have left on
    Register::at(CORE + 0x180).write(u32::MAX);
    Register::at(CORE + 0x280).write(u32::MAX);
    watchdog::start();
    clock::start();
}

/// Why the firmware restarts itself.
#[derive(Clone, Copy)]
pub enum Restart {
    Error = 0x20,
    Hang = 0x40,
}

/// The reasons for restarts so far, with a mark that tells them from what is in
/// the memory after power-on.
#[unsafe(link_section = ".noinit")]
static RESTARTS: MaybeUninit<AtomicU32> = MaybeUninit::uninit();
const MARK: u32 = 0x5AFE_B007 & !0xFF;

fn restarts() -> u8 {
    // SAFETY: any content of the memory is a valid value.
    let value = unsafe { ptr::read_volatile(RESTARTS.as_ptr()) }.into_inner();
    if value & !0xFF == MARK { value.to_le_bytes()[0] } else { 0 }
}

/// Restarts the chip, past the bootloader: it starts the program that ran last.
pub fn restart(reason: Restart) -> ! {
    let reasons = u32::from(restarts()) | reason as u32;
    // SAFETY: an atomic variable can be written through a shared reference, and
    // this does not read the old value.
    unsafe { RESTARTS.assume_init_ref() }.store(MARK | reasons, Ordering::SeqCst);
    Register::at(CORE + 0xD0C).write(0x05FA_0004);
    loop {
        core::hint::spin_loop();
    }
}
