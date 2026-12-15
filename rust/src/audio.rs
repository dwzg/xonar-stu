//! The audio chips: S/PDIF receiver and digital switch (PCM9211), clock chip
//! (CS2000) and DAC (PCM1792A). Register values are those of the original.

use crate::board;
use crate::mcu::clock::sleep;
use crate::mcu::i2c::{BusError, I2c};
use crate::mcu::watchdog;
use crate::signal::{RateClass, Signal};
use crate::usb_chip;

mod receiver {
    pub const ADDRESS: u8 = 0x80;

    pub const ERROR_OUTPUT: u8 = 0x20;
    pub const DIR_1: u8 = 0x21;
    pub const DIR_2: u8 = 0x22;
    pub const DIR_3: u8 = 0x23;
    pub const OSCILLATOR: u8 = 0x24;
    pub const ERROR_CAUSES: u8 = 0x25;
    pub const AUTO_SOURCE_CAUSES: u8 = 0x26;
    pub const RATE_RANGE: u8 = 0x27;
    pub const DIR_FORMAT: u8 = 0x2F;
    pub const DIR_CLOCK: u8 = 0x30;
    pub const CRYSTAL_CLOCKS: u8 = 0x31;
    pub const DIR_SECOND_CLOCKS: u8 = 0x32;
    pub const CRYSTAL_SECOND_CLOCKS: u8 = 0x33;
    pub const INPUT: u8 = 0x34;
    pub const RATE_TARGET: u8 = 0x37;
    pub const RATE: u8 = 0x38;
    pub const RESET: u8 = 0x40;
    pub const TRANSMITTER: u8 = 0x60;
    pub const MUTE: u8 = 0x6A;
    pub const MAIN_SOURCE: u8 = 0x6B;
    pub const AUX_SOURCE: u8 = 0x6C;
    pub const MAIN_ENABLE: u8 = 0x6D;
    pub const PINS_A_C_ENABLE: u8 = 0x6E;
    pub const PIN_FUNCTIONS: u8 = 0x6F;

    /// Values of `MAIN_SOURCE`.
    pub const FROM_SPDIF: u8 = 0x00;
    pub const FROM_ADC: u8 = 0x22;
    pub const FROM_USB: u8 = 0x44;
}

mod clock_chip {
    pub const ADDRESS: u8 = 0x9C;

    pub const CONTROL: u8 = 0x02;
    pub const DEVICE_1: u8 = 0x03;
    pub const GLOBAL: u8 = 0x05;
    pub const RATIO: u8 = 0x07;
    pub const FUNCTION_1: u8 = 0x16;

    /// In `CONTROL`: the PLL is or was unlocked, since the last read.
    pub const UNLOCKED: u8 = 0x80;

    /// Values of `FUNCTION_1`: the divider for the reference clock.
    pub const REFERENCE: u8 = 0x10;
    pub const HALF_REFERENCE: u8 = 0x08;
}

mod dac {
    pub const ADDRESS: u8 = 0x98;

    pub const CONTROL: u8 = 0x12;
    pub const OVERSAMPLING: u8 = 0x14;
    pub const FLAGS: u8 = 0x16;

    /// In `FLAGS`, a bit that the data sheet calls reserved. Measured: set for a
    /// moment while the clock chip locks anew, and for good when its lock went
    /// bad and there was noise instead of music.
    pub const CLOCK_FAULT: u8 = 0x80;

    /// Values of `CONTROL`, all with 24-bit I2S.
    pub const PLAY: u8 = 0x50;
    pub const MUTE: u8 = 0x51;
    pub const LOAD_ATTENUATION: u8 = 0xD0;
}

/// Where the digital signal comes from.
#[derive(Clone, Copy, PartialEq)]
pub enum DigitalInput {
    Usb,
    Coax,
    Toslink,
}

pub struct AudioChips {
    bus: I2c,
}

impl AudioChips {
    /// Sets up the receiver, with the original's pauses. If it never answers, the
    /// watchdog restarts the chip, and with it the receiver.
    pub fn new(mut bus: I2c) -> Self {
        use receiver::*;
        const PAUSE_MS: u32 = 100;
        const SETUP: [(u8, u8); 17] = [
            (RESET, 0x00),
            (RESET, 0x33),
            (RESET, 0xC0),
            (CRYSTAL_CLOCKS, 0x0A),
            (CRYSTAL_SECOND_CLOCKS, 0x22),
            (ERROR_OUTPUT, 0x00),
            (OSCILLATOR, 0x00),
            (AUTO_SOURCE_CAUSES, 0x81),
            (CRYSTAL_SECOND_CLOCKS, 0x22),
            (ERROR_CAUSES, 0x19),
            (DIR_1, 0x00),
            (DIR_2, 0x01),
            (DIR_3, 0x04),
            (RATE_RANGE, 0x00),
            (DIR_FORMAT, 0x04),
            (DIR_CLOCK, 0x12),
            (DIR_SECOND_CLOCKS, 0x22),
        ];
        for (register, value) in SETUP {
            while bus.write_register(ADDRESS, register, value).is_err() {}
            watchdog::feed();
            sleep(PAUSE_MS);
        }
        Self { bus }
    }

    /// For commands from the computer.
    pub fn bus(&mut self) -> &mut I2c {
        &mut self.bus
    }

    /// Connects an input to the receiver and waits until it is locked.
    pub fn select(&mut self, input: DigitalInput) -> Result<(), BusError> {
        const LOCK_MS: u32 = 70;
        let value = match input {
            DigitalInput::Usb => return Ok(()), // needs no receiver
            DigitalInput::Coax => 0x01,         // RXIN1, with the amplifiers on
            DigitalInput::Toslink => 0xC3,      // RXIN3, with them off
        };
        self.bus.write_register(receiver::ADDRESS, receiver::INPUT, value)?;
        sleep(LOCK_MS);
        Ok(())
    }

    /// The USB chip's status. Also ends its "rate changed" signal, whose edge the
    /// controller has latched.
    pub fn usb_status(&mut self) -> Result<u8, BusError> {
        usb_chip::read_status(&mut self.bus)
    }

    /// None if there is no signal to play, or if the chip does not answer.
    pub fn signal(&mut self, input: DigitalInput) -> Option<Signal> {
        match input {
            DigitalInput::Usb => self.usb_status().ok().and_then(Signal::from_usb_status),
            // has a rate, but would be noise
            DigitalInput::Coax | DigitalInput::Toslink if board::SPDIF_ERROR.is_high() => None,
            DigitalInput::Coax | DigitalInput::Toslink => self
                .bus
                .read_register(receiver::ADDRESS, receiver::RATE)
                .ok()
                .and_then(Signal::from_receiver_status),
        }
    }

    pub fn mute(&mut self, input: DigitalInput) -> Result<(), BusError> {
        let receiver = self.bus.write_register(receiver::ADDRESS, receiver::MUTE, 1);
        if input == DigitalInput::Usb {
            return receiver;
        }
        // S/PDIF also provides the clock, so silence at the receiver may not be
        // enough. The original does this too.
        self.bus.write_register(dac::ADDRESS, dac::CONTROL, dac::MUTE).and(receiver)
    }

    /// Sets the chips up for a signal and ends the mute. They must be muted.
    pub fn play(&mut self, input: DigitalInput, class: RateClass) -> Result<(), BusError> {
        /// Until clock chip and DAC run with the new setup. The clock chip takes 5 ms.
        const SETTLE_MS: u32 = 100;
        self.route(input)?;
        self.set_clock(input, class)?;
        self.wait_for_lock();
        self.set_dac(class)?;
        sleep(SETTLE_MS);
        self.bus.write_register(receiver::ADDRESS, receiver::MUTE, 0)?;
        self.bus.write_register(dac::ADDRESS, dac::CONTROL, dac::PLAY)
    }

    fn route(&mut self, input: DigitalInput) -> Result<(), BusError> {
        use receiver::*;
        if board::PARK_OUTPUT.is_high() {
            self.bus.write_register(ADDRESS, MAIN_SOURCE, FROM_ADC)?;
        }
        self.write_all(
            ADDRESS,
            match input {
                DigitalInput::Usb => &[
                    (PINS_A_C_ENABLE, 0x0F),
                    (PIN_FUNCTIONS, 0x48),
                    (TRANSMITTER, 0x45),
                    (MAIN_SOURCE, FROM_USB),
                    (AUX_SOURCE, 0x00),
                ],
                DigitalInput::Coax | DigitalInput::Toslink => &[
                    (RATE_TARGET, 0x00),
                    (MAIN_SOURCE, FROM_SPDIF),
                    (MAIN_ENABLE, 0x00),
                    (PIN_FUNCTIONS, 0x48),
                ],
            },
        )
    }

    /// Whether the DAC's clock has gone bad although the signal is unchanged.
    /// Measured with USB: Windows starting a stream after power-on sometimes
    /// leaves the clock chip so, without its unlock flag. Noise then, with the
    /// music faint in it, until the clock chip locks anew.
    pub fn clock_faulty(&mut self) -> Result<bool, BusError> {
        Ok(self.bus.read_register(dac::ADDRESS, dac::FLAGS)? & dac::CLOCK_FAULT != 0)
    }

    /// Always makes the clock chip lock anew: it does so only when the divider
    /// changes, and a bad lock is not repaired otherwise.
    fn set_clock(&mut self, input: DigitalInput, class: RateClass) -> Result<(), BusError> {
        use clock_chip::*;
        let (divider, other) = match (input, class) {
            (DigitalInput::Usb, RateClass::Single) => (REFERENCE, HALF_REFERENCE),
            _ => (HALF_REFERENCE, REFERENCE),
        };
        self.write_all(
            ADDRESS,
            &[
                (DEVICE_1, 0x01),
                (GLOBAL, 0x01),
                (RATIO, 0x10),
                (FUNCTION_1, other),
                (FUNCTION_1, divider),
            ],
        )
    }

    /// Until the clock chip delivers the DAC's system clock again: the DAC needs
    /// it for its I2C too. It takes some milliseconds. Goes on regardless after
    /// a while; then the DAC's writes are repeated if they fail.
    fn wait_for_lock(&mut self) {
        use clock_chip::*;
        const POLLS: u32 = 20;
        for _ in 0..POLLS {
            // the bit is sticky: the first read can tell of the relock itself
            match self.bus.read_register(ADDRESS, CONTROL) {
                Ok(control) if control & UNLOCKED == 0 => return,
                _ => sleep(1),
            }
        }
    }

    fn set_dac(&mut self, class: RateClass) -> Result<(), BusError> {
        let oversampling = match class {
            RateClass::Single => 2, // 128 times
            RateClass::Double => 0, // 64 times
            RateClass::Quad => 1,   // 32 times
        };
        self.write_all(
            dac::ADDRESS,
            &[(dac::CONTROL, dac::LOAD_ATTENUATION), (dac::OVERSAMPLING, oversampling)],
        )
    }

    fn write_all(&mut self, chip: u8, registers: &[(u8, u8)]) -> Result<(), BusError> {
        for &(register, value) in registers {
            self.bus.write_register(chip, register, value)?;
        }
        Ok(())
    }
}
