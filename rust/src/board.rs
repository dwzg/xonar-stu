//! What the controller's pins are connected to in the Essence STU.

use crate::mcu::clock::sleep;
use crate::mcu::gpio::{self, Edges, Pin};
use crate::mcu::watchdog;
use crate::mcu::{self, Restart};

/// High while the computer says that it sends the music unchanged.
pub const BIT_PERFECT: Pin = Pin::new(0, 0);
/// High while the S/PDIF signal is missing, out of range or not PCM.
pub const SPDIF_ERROR: Pin = Pin::new(0, 1);
pub const SPDIF_CHANGED: Pin = Pin::new(0, 4); // falls
pub const INPUT_BUTTON: Pin = Pin::new(0, 5); // low while pressed
/// Meaning unknown. While it is high, the original routes the receiver's unused
/// analog input to its output before each setup.
pub const PARK_OUTPUT: Pin = Pin::new(0, 6);
/// High from a USB sample rate change until the USB chip's status is read.
pub const USB_RATE_CHANGED: Pin = Pin::new(0, 7);

pub const GAIN_BUTTON: Pin = Pin::new(1, 0); // high while pressed
pub const HIGH_GAIN: Pin = Pin::new(1, 2);
const CHIP_RESET: Pin = Pin::new(1, 4); // low resets
/// Not bonded out in the controller's QFN-33 package. The original sets it low
/// at the reset and leaves it so.
const ALWAYS_LOW: Pin = Pin::new(1, 6);

/// Connect the analog outputs, one after the other.
pub const OUTPUTS: [Pin; 2] = [Pin::new(2, 2), Pin::new(2, 3)];
pub const LED_DATA: Pin = Pin::new(2, 4);
pub const LED_CLOCK: Pin = Pin::new(2, 5);
pub const LED_LATCH: Pin = Pin::new(2, 6);

/// Switches the analog stage to the AUX input.
pub const AUX_RELAY: Pin = Pin::new(3, 2);
/// A blue LED inside the case, toggled about once a second by the original.
pub const HEARTBEAT: Pin = Pin::new(3, 6);

/// Sets up the pins with everything off, and resets the audio chips.
pub fn init() {
    const RESET_MS: u32 = 130;
    // before they become outputs
    for pin in [HIGH_GAIN, AUX_RELAY, LED_DATA, LED_CLOCK, LED_LATCH] {
        pin.set(false);
    }
    disconnect_outputs();
    gpio::configure([0x0000, 0x5114, 0x5555, 0x5F5F]);
    Edges::enable(
        &[BIT_PERFECT, SPDIF_ERROR, USB_RATE_CHANGED],
        &[SPDIF_CHANGED],
        &[BIT_PERFECT, SPDIF_ERROR, SPDIF_CHANGED],
    );
    sleep(RESET_MS);
    CHIP_RESET.set(false);
    ALWAYS_LOW.set(false);
    sleep(RESET_MS);
    CHIP_RESET.set(true);
}

fn disconnect_outputs() {
    for pin in OUTPUTS {
        pin.set(false);
    }
}

/// Silence, and no watchdog that could disturb the bootloader, for long enough
/// that the computer can start it. Goes on as before if it does not.
pub fn prepare_update() {
    const WAIT_MS: u32 = 10_000;
    let connected = OUTPUTS.map(Pin::is_high);
    disconnect_outputs();
    watchdog::stop();
    sleep(WAIT_MS);
    watchdog::feed();
    for (pin, connected) in OUTPUTS.into_iter().zip(connected) {
        pin.set(connected);
    }
}

/// For errors that should not happen: silence, then a new start.
pub fn fail_safe(reason: Restart) -> ! {
    disconnect_outputs();
    mcu::restart(reason)
}
