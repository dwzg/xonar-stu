//! The front panel LEDs, behind a shift register.

use crate::board::{LED_CLOCK, LED_DATA, LED_LATCH};
use crate::mcu::clock::{sleep, wait_us};
use crate::mcu::watchdog;

pub const HIGH_GAIN: u16 = 0x10;
pub const LOW_GAIN: u16 = 0x20;
pub const BIT_PERFECT: u16 = 0x40;

/// The LED of input 0 to 3.
pub const fn input(number: u32) -> u16 {
    1 << number
}

pub struct Leds {
    shown: u16,
}

impl Leds {
    pub fn new() -> Self {
        shift_out(0);
        Self { shown: 0 }
    }

    pub fn show(&mut self, leds: u16) {
        if leds != self.shown {
            self.shown = leds;
            shift_out(leds);
        }
    }

    /// Shows others until the next change.
    pub fn override_with(&mut self, leds: u16) {
        shift_out(leds);
    }

    /// Plays a pattern and returns to the normal ones.
    pub fn animate(&mut self, pattern: &[u16]) {
        const STEP_MS: u32 = 950;
        for leds in pattern {
            shift_out(*leds);
            watchdog::feed();
            sleep(STEP_MS);
        }
        shift_out(self.shown);
    }
}

/// Highest bit first.
fn shift_out(leds: u16) {
    for bit in (0..16).rev() {
        LED_DATA.set(leds >> bit & 1 != 0);
        LED_CLOCK.set(true);
        wait_us(1);
        LED_CLOCK.set(false);
    }
    LED_LATCH.set(true);
    wait_us(1);
    LED_LATCH.set(false);
}
