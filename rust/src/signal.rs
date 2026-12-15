//! Sample rates as the USB chip and the S/PDIF receiver report them.

/// Clock chip and DAC need the same setup for both rates of a class.
#[derive(Clone, Copy, PartialEq)]
pub enum RateClass {
    Single, // 44.1 and 48 kHz
    Double, // 88.2 and 96 kHz
    Quad,   // 176.4 and 192 kHz
}

/// A valid digital signal. Two are equal only if the exact rates are.
#[derive(Clone, Copy, PartialEq)]
pub struct Signal {
    code: u8,
    pub class: RateClass,
}

impl Signal {
    pub fn from_usb_status(status: u8) -> Option<Self> {
        const INVALID: u8 = 0x40;
        if status & INVALID != 0 {
            return None;
        }
        let code = status >> 3 & 7;
        let class = match code {
            1 | 2 => RateClass::Single,
            4 | 5 => RateClass::Double,
            6 | 7 => RateClass::Quad,
            _ => return None,
        };
        Some(Self { code, class })
    }

    /// From the receiver's port sampling frequency register. Its upper half is 0
    /// for a finished measurement of the S/PDIF input.
    pub fn from_receiver_status(status: u8) -> Option<Self> {
        let class = match status {
            0x8 | 0x9 => RateClass::Single,
            0xB | 0xC => RateClass::Double,
            0xE | 0xF => RateClass::Quad,
            _ => return None,
        };
        Some(Self { code: status, class })
    }
}
