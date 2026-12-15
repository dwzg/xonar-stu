//! The serial port to the USB chip: 115200 baud if the crystal had 11.0592 MHz,
//! as the original assumes; with the 12 MHz one that is there, 125000.

use super::{CLOCK, PERIPHERAL_CLOCKS, PERIPHERAL_RESET, Register, SYSTEM};

const UNIT: u32 = 0x4005_0000;
const DATA: Register = Register::at(UNIT);
const FIFO_CONTROL: Register = Register::at(UNIT + 0x08);
const LINE_CONTROL: Register = Register::at(UNIT + 0x0C);
const FIFO_STATUS: Register = Register::at(UNIT + 0x18);
const BAUD_RATE: Register = Register::at(UNIT + 0x24);
const PIN_FUNCTION: Register = Register::at(SYSTEM + 0x3C);
const CLOCK_SOURCE: Register = Register::at(CLOCK + 0x14);
const CLOCK_DIVIDER: Register = Register::at(CLOCK + 0x18);

const UNIT_BIT: u32 = 1 << 16;
const RX_EMPTY: u32 = 1 << 14;
const TX_EMPTY: u32 = 1 << 22;

pub struct Uart(());

impl Uart {
    /// To be called once.
    pub fn new() -> Self {
        PIN_FUNCTION.modify(0x303, 0x003);
        CLOCK_SOURCE.modify(0x0300_0000, 0);
        CLOCK_DIVIDER.modify(0xF00, 0);
        PERIPHERAL_CLOCKS.modify(0, UNIT_BIT);
        PERIPHERAL_RESET.modify(0, UNIT_BIT);
        PERIPHERAL_RESET.modify(UNIT_BIT, 0);
        FIFO_CONTROL.modify(0, 6); // clear both
        LINE_CONTROL.write(3); // 8 data bits, no parity, 1 stop bit
        BAUD_RATE.write(0x3000_005E); // 11059200 / (0x5E + 2)
        Self(())
    }

    /// The next of up to 16 waiting bytes.
    pub fn read(&mut self) -> Option<u8> {
        (FIFO_STATUS.read() & RX_EMPTY == 0).then(|| DATA.read().to_le_bytes()[0])
    }

    pub fn write(&mut self, byte: u8) {
        while FIFO_STATUS.read() & TX_EMPTY == 0 {}
        DATA.write(byte.into());
    }
}
