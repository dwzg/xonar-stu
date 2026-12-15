//! The selected input and gain, kept in the data flash in the original's format
//! so that they survive a change between the firmwares.

use crate::mcu::flash::Page;

const MARKER: u32 = 0x33CC_4211;
const EMPTY: u32 = 0xFFFF_FFFF;
const VALUE: u32 = 0x965A_0000;
const HIGH_GAIN: u32 = 0x100;

#[derive(Clone, Copy, PartialEq)]
pub enum Source {
    Usb = 1,
    Coax = 2,
    Toslink = 3,
    Aux = 4,
}

impl Source {
    pub fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            1 => Self::Usb,
            2 => Self::Coax,
            3 => Self::Toslink,
            4 => Self::Aux,
            _ => return None,
        })
    }

    /// In the order of the input button.
    pub fn next(self) -> Self {
        match self {
            Self::Usb => Self::Coax,
            Self::Coax => Self::Toslink,
            Self::Toslink => Self::Aux,
            Self::Aux => Self::Usb,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub struct Settings {
    pub source: Source,
    pub high_gain: bool,
}

impl Settings {
    const DEFAULT: Self = Self { source: Source::Usb, high_gain: false };

    fn encode(self) -> [u32; 3] {
        let gain = if self.high_gain { HIGH_GAIN } else { 0 };
        [MARKER, EMPTY, VALUE | gain | self.source as u32]
    }

    fn decode([marker, empty, value]: [u32; 3]) -> Option<Self> {
        if marker != MARKER || empty != EMPTY || value & 0xFFFF_0000 != VALUE {
            return None;
        }
        Some(Self {
            source: Source::from_number(value & 0xFF).unwrap_or(Self::DEFAULT.source),
            high_gain: value & 0xFF00 == HIGH_GAIN,
        })
    }
}

/// Each save goes to the next page, the valid page furthest back counts. After
/// the last one all are erased.
pub struct Store {
    last_used: Option<Page>,
}

impl Store {
    pub fn load() -> (Self, Settings) {
        let mut store = Self { last_used: None };
        let mut settings = Settings::DEFAULT;
        for page in Page::all() {
            if let Some(found) = Settings::decode(page.read()) {
                store.last_used = Some(page);
                settings = found;
            }
        }
        (store, settings)
    }

    /// Skips pages that do not take the data.
    pub fn save(&mut self, settings: Settings) {
        for _ in Page::all() {
            let page = self.last_used.and_then(Page::next).unwrap_or_else(|| {
                Page::all().for_each(Page::erase);
                Page::FIRST
            });
            self.last_used = Some(page);
            page.program(&settings.encode());
            if Settings::decode(page.read()) == Some(settings) {
                return;
            }
        }
    }
}
