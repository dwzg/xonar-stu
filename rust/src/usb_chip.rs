//! The USB chip's status, read over I2C by hand: the chip stretches the clock,
//! and the original does not use the I2C unit for it either.

use crate::mcu::clock::wait_us;
use crate::mcu::i2c::{BusError, I2c};

const ADDRESS: u8 = 0x10;
const STATUS: u8 = 0;
const HALF_BIT_US: u32 = 5;

/// In the status: set from the chip's first stream after power-on until the
/// next power-off (measured; Asus does not document it). That stream leaves
/// the clock chip badly locked.
pub const STREAMED: u8 = 0x04;

/// Also ends the chip's "rate changed" signal.
pub fn read_status(bus: &mut I2c) -> Result<u8, BusError> {
    bus.by_hand(|| {
        let status = transfer();
        // frees the bus after an error too
        stop().and(status)
    })
}

fn transfer() -> Result<u8, BusError> {
    start()?;
    send(ADDRESS)?;
    send(STATUS)?;
    stop()?;
    start()?;
    send(ADDRESS | 1)?;
    let status = receive(true)?;
    receive(false)?;
    Ok(status)
}

/// Lets the clock go high and waits while the chip holds it low, 20 ms at most.
fn release_clock() -> Result<(), BusError> {
    const POLLS: u32 = 2000;
    const POLL_US: u32 = 10;
    I2c::SCL.set(true);
    wait_us(HALF_BIT_US);
    for _ in 0..POLLS {
        if I2c::SCL.is_high() {
            return Ok(());
        }
        wait_us(POLL_US);
    }
    Err(BusError)
}

fn start() -> Result<(), BusError> {
    I2c::SDA.set(true);
    release_clock()?;
    I2c::SDA.set(false);
    wait_us(HALF_BIT_US);
    I2c::SCL.set(false);
    Ok(())
}

fn stop() -> Result<(), BusError> {
    I2c::SDA.set(false);
    wait_us(HALF_BIT_US);
    let result = release_clock();
    I2c::SDA.set(true);
    wait_us(HALF_BIT_US);
    result
}

/// Sends a bit and returns the one on the line: the chip's, if `bit` is true.
fn exchange(bit: bool) -> Result<bool, BusError> {
    I2c::SDA.set(bit);
    wait_us(HALF_BIT_US);
    release_clock()?;
    let line = I2c::SDA.is_high();
    I2c::SCL.set(false);
    Ok(line)
}

fn send(byte: u8) -> Result<(), BusError> {
    for bit in (0..8).rev() {
        exchange(byte >> bit & 1 != 0)?;
    }
    let refused = exchange(true)?;
    if refused { Err(BusError) } else { Ok(()) }
}

fn receive(more: bool) -> Result<u8, BusError> {
    let mut byte = 0;
    for _ in 0..8 {
        byte = byte << 1 | u8::from(exchange(true)?);
    }
    exchange(!more)?;
    Ok(byte)
}
