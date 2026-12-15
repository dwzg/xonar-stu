//! Debounced buttons.

use crate::mcu::gpio::Pin;

pub struct Button {
    pin: Pin,
    pressed_level: bool,
    pressed: bool,
    changed_for: u8,
}

impl Button {
    /// Ticks a new state has to last to count: 20 ms.
    const STABLE_TICKS: u8 = 4;

    /// A button that is pressed at the start does not count.
    pub fn new(pin: Pin, pressed_level: bool) -> Self {
        Self { pin, pressed_level, pressed: pin.is_high() == pressed_level, changed_for: 0 }
    }

    /// To be called on each tick. True once per press.
    pub fn update(&mut self) -> bool {
        let pressed = self.pin.is_high() == self.pressed_level;
        if pressed == self.pressed {
            self.changed_for = 0;
            return false;
        }
        self.changed_for += 1;
        if self.changed_for < Self::STABLE_TICKS {
            return false;
        }
        self.changed_for = 0;
        self.pressed = pressed;
        pressed
    }
}
