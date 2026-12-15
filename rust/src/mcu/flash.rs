//! The part of the data flash that is free for settings.

use super::{Register, unlock};

const DATA_FLASH: u32 = 0x1_F000;
const PAGE_SIZE: u32 = 0x200;

const UNIT: u32 = 0x5000_C000;
const CONTROL: Register = Register::at(UNIT);
const ADDRESS: Register = Register::at(UNIT + 0x04);
const DATA: Register = Register::at(UNIT + 0x08);
const COMMAND: Register = Register::at(UNIT + 0x0C);
const TRIGGER: Register = Register::at(UNIT + 0x10);

/// Pages 1 to 7. Page 0 holds the bootloader's checksum of the firmware, without
/// which it does not start: there is no value of this type for it.
#[derive(Clone, Copy, PartialEq)]
pub struct Page(u32);

impl Page {
    pub const FIRST: Self = Self(1);
    const LAST: Self = Self(7);

    /// None after the last page.
    pub fn next(self) -> Option<Self> {
        (self != Self::LAST).then_some(Self(self.0 + 1))
    }

    pub fn all() -> impl Iterator<Item = Self> {
        (Self::FIRST.0..=Self::LAST.0).map(Self)
    }

    pub fn read<const N: usize>(self) -> [u32; N] {
        let mut words = [0; N];
        for (index, word) in (0..).zip(&mut words) {
            *word = self.run(0x00, index, 0);
        }
        words
    }

    pub fn erase(self) {
        self.run(0x22, 0, 0);
    }

    /// Can only clear bits. Sets them again: [`Page::erase`].
    pub fn program(self, words: &[u32]) {
        for (index, word) in (0..).zip(words) {
            self.run(0x21, index, *word);
        }
    }

    fn run(self, command: u32, index: u32, data: u32) -> u32 {
        assert!(index < PAGE_SIZE / 4);
        unlock();
        CONTROL.modify(0, 1);
        COMMAND.write(command);
        ADDRESS.write(DATA_FLASH + self.0 * PAGE_SIZE + index * 4);
        DATA.write(data);
        TRIGGER.write(1);
        while TRIGGER.read() & 1 != 0 {}
        let result = DATA.read();
        CONTROL.modify(1, 0);
        result
    }
}
