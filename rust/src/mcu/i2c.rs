//! The I2C unit, on P3.4 (data) and P3.5 (clock).

use super::clock::sleep;
use super::gpio::Pin;
use super::{PERIPHERAL_CLOCKS, Register, SYSTEM};

const UNIT: u32 = 0x4002_0000;
const CONTROL: Register = Register::at(UNIT);
const DATA: Register = Register::at(UNIT + 0x08);
const STATUS: Register = Register::at(UNIT + 0x0C);
const CLOCK_DIVIDER: Register = Register::at(UNIT + 0x10);
const PIN_FUNCTION: Register = Register::at(SYSTEM + 0x3C);
const PORT_3_MODES: Register = Register::at(0x5000_40C0);

const ENABLE: u32 = 0x40;
const START: u32 = 0x20;
const STOP: u32 = 0x10;
const DONE: u32 = 0x08;

const STARTED: u32 = 0x08;
const STARTED_AGAIN: u32 = 0x10;
const WRITE_ADDRESS_ACCEPTED: u32 = 0x18;
const BYTE_ACCEPTED: u32 = 0x28;
const READ_ADDRESS_ACCEPTED: u32 = 0x40;
const LAST_BYTE_RECEIVED: u32 = 0x58;

const ATTEMPTS: u32 = 3;

/// A chip did not answer, or the bus is stuck.
pub struct BusError;

pub struct I2c {
    /// Failed attempts at a transfer, at most 255.
    pub failures: u8,
}

impl I2c {
    pub const SDA: Pin = Pin::new(3, 4);
    pub const SCL: Pin = Pin::new(3, 5);

    /// To be called once.
    pub fn new() -> Self {
        PERIPHERAL_CLOCKS.modify(0, 1 << 8);
        PORT_3_MODES.modify(0xF00, 0xA00); // open drain
        CLOCK_DIVIDER.write(13); // 197 kHz
        let mut bus = Self { failures: 0 };
        bus.connect_unit(true);
        bus
    }

    fn connect_unit(&mut self, connected: bool) {
        PIN_FUNCTION.modify(0x3030, if connected { 0x3000 } else { 0 });
    }

    /// Gives the pins to the caller, for transfers without the unit. Repeats
    /// them if they fail.
    pub fn by_hand<T>(
        &mut self,
        transfer: impl FnMut() -> Result<T, BusError>,
    ) -> Result<T, BusError> {
        Self::SDA.set(true);
        Self::SCL.set(true);
        self.connect_unit(false);
        let result = self.retry(transfer);
        self.connect_unit(true);
        result
    }

    pub fn write_register(&mut self, chip: u8, register: u8, value: u8) -> Result<(), BusError> {
        self.transfer(|| {
            select_register(chip, register)?;
            send(value, BYTE_ACCEPTED)
        })
    }

    pub fn read_register(&mut self, chip: u8, register: u8) -> Result<u8, BusError> {
        self.transfer(|| {
            select_register(chip, register)?;
            step(START, STARTED_AGAIN)?;
            send(chip | 1, READ_ADDRESS_ACCEPTED)?;
            step(0, LAST_BYTE_RECEIVED)?;
            Ok(DATA.read().to_le_bytes()[0])
        })
    }

    /// The unit is on only during transfers, so that it does not see the others.
    fn transfer<T>(&mut self, steps: impl Fn() -> Result<T, BusError>) -> Result<T, BusError> {
        self.retry(|| {
            CONTROL.write(ENABLE);
            let result = steps();
            CONTROL.write(ENABLE | DONE | STOP);
            sleep(1);
            CONTROL.write(0);
            result
        })
    }

    fn retry<T>(
        &mut self,
        mut attempt: impl FnMut() -> Result<T, BusError>,
    ) -> Result<T, BusError> {
        for _ in 0..ATTEMPTS {
            if let Ok(value) = attempt() {
                return Ok(value);
            }
            self.failures = self.failures.saturating_add(1);
        }
        Err(BusError)
    }
}

/// Starts the next step and waits until it ends with the expected status.
fn step(control: u32, expected: u32) -> Result<(), BusError> {
    /// About 10 ms. A step takes 46 us.
    const POLLS: u32 = 10_000;
    CONTROL.write(ENABLE | DONE | control);
    for _ in 0..POLLS {
        if CONTROL.read() & DONE != 0 {
            return if STATUS.read() == expected { Ok(()) } else { Err(BusError) };
        }
    }
    Err(BusError)
}

fn send(byte: u8, expected: u32) -> Result<(), BusError> {
    DATA.write(byte.into());
    step(0, expected)
}

fn select_register(chip: u8, register: u8) -> Result<(), BusError> {
    step(START, STARTED)?;
    send(chip, WRITE_ADDRESS_ACCEPTED)?;
    send(register, BYTE_ACCEPTED)
}
