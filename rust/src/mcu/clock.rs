//! The crystal, the tick, and waiting.

use core::arch::asm;
use core::sync::atomic::{AtomicU32, Ordering};

use super::{CLOCK, CORE, Register, unlock};

pub const FREQUENCY: u32 = 11_059_200;
pub const TICK_MS: u32 = 5;

static TICKS: AtomicU32 = AtomicU32::new(0);

pub(super) fn start() {
    let power = Register::at(CLOCK);
    let status = Register::at(CLOCK + 0x0C);
    let source = Register::at(CLOCK + 0x10);
    unlock();
    power.modify(0, 1);
    while status.read() & 1 == 0 {}
    source.modify(7, 0);

    let control = Register::at(CORE + 0x10);
    let reload = Register::at(CORE + 0x14);
    let current = Register::at(CORE + 0x18);
    reload.write(FREQUENCY / 1000 * TICK_MS - 1);
    current.write(0);
    control.write(7);
}

/// The timer interrupt, the only one besides the watchdog's.
pub(super) extern "C" fn tick() {
    // nothing else writes, so load and store are enough; the chip has no more
    TICKS.store(TICKS.load(Ordering::Relaxed).wrapping_add(1), Ordering::Relaxed);
}

/// A point in time. Comparisons hold for 124 days, longer than any wait.
#[derive(Clone, Copy)]
pub struct Time(u32);

impl Time {
    pub fn now() -> Self {
        Self(TICKS.load(Ordering::Relaxed))
    }

    pub fn ticks(self) -> u32 {
        self.0
    }

    pub const fn since_start(ms: u32) -> Self {
        Self(ms.div_ceil(TICK_MS))
    }

    pub fn after(ms: u32) -> Self {
        Self(Self::now().0.wrapping_add(ms.div_ceil(TICK_MS)))
    }

    pub fn reached(self) -> bool {
        Self::now().0.wrapping_sub(self.0) < 1 << 31
    }
}

/// Waits by spinning like the original, not with WFI: the manual does not
/// promise that the timer runs while the processor sleeps.
pub fn wait_for_tick() {
    let start = TICKS.load(Ordering::Relaxed);
    while TICKS.load(Ordering::Relaxed) == start {
        // SAFETY: does nothing. The emulator skips to the next tick here.
        unsafe { asm!("yield", options(nomem, nostack, preserves_flags)) }
    }
}

/// Waits at least this long: the tick that is already running does not count.
pub fn sleep(ms: u32) {
    let end = Time::after(ms + TICK_MS);
    while !end.reached() {
        wait_for_tick();
    }
}

/// For times shorter than a tick.
pub fn wait_us(us: u32) {
    const CYCLES_PER_ROUND: u32 = 4;
    let rounds = us * FREQUENCY.div_ceil(1_000_000) / CYCLES_PER_ROUND + 1;
    // SAFETY: only counts a register down.
    unsafe {
        asm!("2: subs {n}, #1", "bne 2b", n = inout(reg) rounds => _, options(nomem, nostack));
    }
}
