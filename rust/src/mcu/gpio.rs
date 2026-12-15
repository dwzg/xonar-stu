//! Pins.

use super::{Register, SYSTEM};

const PORTS: u32 = 0x5000_4000;
const PORT_SIZE: u32 = 0x40;
const DEBOUNCE_CLOCK: Register = Register::at(0x5000_4180);
const PIN_DATA: u32 = 0x5000_4200;

const MODES: u32 = 0x00;
const DEBOUNCE: u32 = 0x14;
const LEVEL_TRIGGER: u32 = 0x18;
const EDGE_ENABLE: u32 = 0x1C;
const EDGES: u32 = 0x20;

const fn port(number: u32, register: u32) -> Register {
    Register::at(PORTS + number * PORT_SIZE + register)
}

#[derive(Clone, Copy)]
pub struct Pin {
    port: u32,
    bit: u32,
}

impl Pin {
    pub const fn new(port: u32, bit: u32) -> Self {
        assert!(port < 4 && bit < 8);
        Self { port, bit }
    }

    fn data(self) -> Register {
        Register::at(PIN_DATA + self.port * 0x20 + self.bit * 4)
    }

    pub fn set(self, high: bool) {
        self.data().write(high.into());
    }

    pub fn is_high(self) -> bool {
        self.data().read() & 1 != 0
    }

    const fn mask(self) -> u32 {
        1 << self.bit
    }
}

/// Sets the modes of ports 0 to 3, two bits per pin: 0 input, 1 output, 2 open
/// drain, 3 weak pull-up. All pins get their normal function.
pub fn configure(modes: [u32; 4]) {
    for (number, modes) in (0..).zip(modes) {
        port(number, MODES).write(modes);
        if number < 3 {
            Register::at(SYSTEM + 0x30 + number * 4).modify(0xFFFF, 0);
        }
    }
}

/// Edges on port 0 since the last look. The chip latches them. Their interrupt
/// stays off, so there is no handler that could race with the main loop.
pub struct Edges(u32);

impl Edges {
    /// Pulses shorter than 256 clocks (23 us) do not count on debounced pins.
    pub fn enable(rising: &[Pin], falling: &[Pin], debounced: &[Pin]) {
        let mask = |pins: &[Pin]| pins.iter().fold(0, |mask, pin| mask | pin.mask());
        let (rising, falling) = (mask(rising), mask(falling));
        DEBOUNCE_CLOCK.modify(0x3F, 8);
        port(0, LEVEL_TRIGGER).modify(rising | falling, 0);
        port(0, DEBOUNCE).modify(0xFF, mask(debounced));
        port(0, EDGE_ENABLE).write(rising << 16 | falling);
    }

    pub fn take() -> Self {
        let edges = port(0, EDGES).read();
        port(0, EDGES).write(edges);
        Self(edges)
    }

    pub fn has(&self, pin: Pin) -> bool {
        pin.port == 0 && self.0 & pin.mask() != 0
    }
}
