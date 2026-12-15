//! Commands from the computer, which the USB chip passes on from HID reports.
//!
//! Frames have 15 bytes both ways: C5, checksum, 0, command, length, data. The
//! checksum is the sum of the bytes from the third to the end of the data.

use crate::board;
use crate::mcu::clock::Time;
use crate::mcu::i2c::BusError;
use crate::mcu::uart::Uart;
use crate::mcu::watchdog;
use crate::player::Player;
use crate::settings::Source;

const VERSION: [u8; 2] =
    [number(env!("CARGO_PKG_VERSION_MAJOR")), number(env!("CARGO_PKG_VERSION_MINOR"))];

const fn number(text: &str) -> u8 {
    match u8::from_str_radix(text, 10) {
        Ok(number) => number,
        Err(_) => panic!("not a number below 256"),
    }
}

const FRAME_SIZE: usize = 15;
const HEADER_SIZE: usize = 5;
const MAX_DATA: usize = FRAME_SIZE - HEADER_SIZE;
const START: u8 = 0xC5;

enum Command {
    Select(Source),
    SetGain { high: bool },
    ShowLeds(u16),
    WriteRegister { chip: u8, register: u8, value: u8 },
    ReadRegister { chip: u8, register: u8 },
    Version,
    FlashLeds,
    TestLeds,
    Diagnostics,
    ClockRepairs,
    Hang,
    PrepareUpdate,
}

impl Command {
    fn parse(code: u8, data: &[u8]) -> Option<Self> {
        const FLASH_KEY: &[u8] = &[0x22, 0x88, 0x99, 0x44, 0x33, 0x44, 0x44, 0x77];
        const HANG_KEY: &[u8] = b"WATCHDOG";
        const UPDATE_KEY: &[u8] = b"UPDATE";
        Some(match (code, data) {
            (1, [source, ..]) => {
                Self::Select(Source::from_number(u32::from(source % 4)).unwrap_or(Source::Aux))
            }
            (2, [gain, ..]) => Self::SetGain { high: gain % 2 == 1 },
            (3, [high, low, ..]) => Self::ShowLeds(u16::from_be_bytes([*high, *low])),
            (4, &[chip, register, value, ..]) => Self::WriteRegister { chip, register, value },
            (5, &[chip, register, ..]) => Self::ReadRegister { chip, register },
            (6, _) => Self::Version,
            (7, FLASH_KEY) => Self::FlashLeds,
            (8, _) => Self::TestLeds,
            // from here on not in Asus's firmware
            (9, _) => Self::Diagnostics,
            (10, _) => Self::ClockRepairs,
            (11, HANG_KEY) => Self::Hang,
            (12, UPDATE_KEY) => Self::PrepareUpdate,
            _ => return None,
        })
    }

    fn run(self, player: &mut Player) -> Result<Reply, BusError> {
        match self {
            Self::Select(source) => player.select(source),
            Self::SetGain { high } => player.set_gain(high),
            Self::ShowLeds(leds) => player.leds.override_with(leds),
            Self::FlashLeds => player.leds.animate(&[0, 0xFFFF, 0x55, 0]),
            Self::TestLeds => {
                player.leds.animate(&[0, 0x01, 0x02, 0x04, 0x08, 0x40, 0x20, 0x10]);
            }
            Self::WriteRegister { chip, register, value } => {
                player.chips.bus().write_register(chip, register, value)?;
            }
            Self::ReadRegister { chip, register } => {
                return player.chips.bus().read_register(chip, register).map(Reply::Value);
            }
            Self::Version => return Ok(Reply::Version),
            Self::Diagnostics => return Ok(Reply::Diagnostics(diagnostics(player))),
            Self::ClockRepairs => return Ok(Reply::Clock(clock_counters(player))),
            Self::PrepareUpdate => board::prepare_update(),
            // to test the watchdog
            Self::Hang => loop {
                core::hint::spin_loop();
            },
        }
        Ok(Reply::Done)
    }
}

enum Reply {
    Done,
    Failed,
    Value(u8),
    Version,
    Diagnostics([u8; MAX_DATA]),
    Clock([u8; 6]),
}

/// Reset causes, ticks since the start, setups, changes during a setup, failed
/// I2C transfers. Low bytes first.
fn diagnostics(player: &mut Player) -> [u8; MAX_DATA] {
    let [t0, t1, t2, t3] = Time::now().ticks().to_le_bytes();
    let [s0, s1] = player.counters.setups.to_le_bytes();
    let [c0, c1] = player.counters.changes_during_setup.to_le_bytes();
    [watchdog::reset_causes(), t0, t1, t2, t3, s0, s1, c0, c1, player.chips.bus().failures]
}

/// Repairs of a bad lock of the clock chip by the watch, relocks after the
/// first stream, "rate changed" signals without a new rate. Low bytes first.
fn clock_counters(player: &Player) -> [u8; 6] {
    let counters = &player.counters;
    let [r0, r1] = counters.clock_repairs.to_le_bytes();
    let [e0, e1] = counters.early_relocks.to_le_bytes();
    let [u0, u1] = counters.unchanged_rates.to_le_bytes();
    [r0, r1, e0, e1, u0, u1]
}

impl Reply {
    fn data(&self) -> &[u8] {
        match self {
            Self::Done => &[0x5A],
            Self::Failed => &[0xFF],
            Self::Value(value) => core::slice::from_ref(value),
            Self::Version => &VERSION,
            Self::Diagnostics(data) => data,
            Self::Clock(data) => data,
        }
    }
}

type Frame = [u8; FRAME_SIZE];

fn checksum(frame: &Frame, length: usize) -> u8 {
    frame[2..HEADER_SIZE + length].iter().fold(0, |sum, byte| sum.wrapping_add(*byte))
}

/// Code and data, if the frame is undamaged.
fn decode(frame: &Frame) -> Option<(u8, &[u8])> {
    let length = usize::from(frame[4]);
    let valid = length <= MAX_DATA && checksum(frame, length) == frame[1];
    valid.then(|| (frame[3], &frame[HEADER_SIZE..HEADER_SIZE + length]))
}

fn encode(code: u8, data: &[u8]) -> Frame {
    let mut frame = [0; FRAME_SIZE];
    frame[0] = START;
    frame[3] = code;
    frame[4] = data.len() as u8;
    frame[HEADER_SIZE..HEADER_SIZE + data.len()].copy_from_slice(data);
    frame[1] = checksum(&frame, data.len());
    frame
}

pub struct Commands {
    uart: Uart,
    frame: Frame,
    received: usize,
    /// When to give up on the rest of a frame.
    deadline: Time,
}

impl Commands {
    pub fn new(uart: Uart) -> Self {
        Self { uart, frame: [0; FRAME_SIZE], received: 0, deadline: Time::now() }
    }

    /// To be called on each tick. Runs one command at most, so that many of them
    /// do not keep the main loop from its other work.
    pub fn update(&mut self, player: &mut Player) {
        if self.received > 0 && self.deadline.reached() {
            self.received = 0;
        }
        while let Some(byte) = self.uart.read() {
            if self.receive(byte) {
                self.answer(player);
                return;
            }
        }
    }

    /// True if the byte completes a frame.
    fn receive(&mut self, byte: u8) -> bool {
        /// The computer pauses for 50 ms within a frame.
        const TIMEOUT_MS: u32 = 300;
        if self.received == 0 && byte != START {
            return false;
        }
        self.frame[self.received] = byte;
        self.received += 1;
        self.deadline = Time::after(TIMEOUT_MS);
        if self.received < FRAME_SIZE {
            return false;
        }
        self.received = 0;
        true
    }

    fn answer(&mut self, player: &mut Player) {
        let reply = decode(&self.frame)
            .and_then(|(code, data)| Command::parse(code, data))
            .and_then(|command| command.run(player).ok())
            .unwrap_or(Reply::Failed);
        for byte in encode(self.frame[3], reply.data()) {
            self.uart.write(byte);
        }
    }
}
