//! Firmware for the controller of the Asus Xonar Essence STU, a USB DAC and
//! headphone amplifier. It sets the audio chips up for the sample rate, and
//! handles the buttons, the LEDs and commands from the computer.
//!
//! One loop does it all, once per tick of 5 ms. Pin changes are latched by the
//! chip, and after each setup the signal is read again: unlike in Asus's
//! firmware no rate change can get lost. A watchdog restarts the chip if the loop
//! hangs.

#![no_std]
#![no_main]

mod audio;
mod board;
mod button;
mod commands;
mod leds;
#[allow(unsafe_code)]
mod mcu;
mod player;
mod settings;
mod signal;
mod usb_chip;

use core::panic::PanicInfo;

use audio::AudioChips;
use button::Button;
use commands::Commands;
use mcu::Restart;
use mcu::clock::{Time, wait_for_tick};
use mcu::gpio::Edges;
use mcu::i2c::I2c;
use mcu::uart::Uart;
use mcu::watchdog;
use player::Player;
use settings::Store;

/// When the outputs are connected, as in the original. The reason is unknown;
/// probably the analog stage has to settle.
const OUTPUT_TIMES: [Time; 2] = [Time::since_start(6900), Time::since_start(7220)];

fn main() -> ! {
    mcu::start();
    board::init();
    let chips = AudioChips::new(I2c::new());
    let mut commands = Commands::new(Uart::new());
    let (mut store, settings) = Store::load();
    let mut player = Player::new(chips, settings);
    let mut input_button = Button::new(board::INPUT_BUTTON, false);
    let mut gain_button = Button::new(board::GAIN_BUTTON, true);
    let mut heartbeat = Heartbeat::new();

    loop {
        wait_for_tick();
        watchdog::feed();
        player.update(&Edges::take());
        commands.update(&mut player);

        let next_input = input_button.update();
        let next_gain = gain_button.update();
        if next_input {
            player.select_next();
        }
        if next_gain {
            player.toggle_gain();
        }
        if next_input || next_gain {
            store.save(player.settings());
        }

        for (output, time) in board::OUTPUTS.into_iter().zip(OUTPUT_TIMES) {
            if time.reached() {
                output.set(true);
            }
        }
        heartbeat.update();
    }
}

struct Heartbeat {
    high: bool,
    next: Time,
}

impl Heartbeat {
    const HALF_PERIOD_MS: u32 = 1050;

    fn new() -> Self {
        Self { high: false, next: Time::now() }
    }

    fn update(&mut self) {
        if self.next.reached() {
            board::HEARTBEAT.set(self.high);
            self.high = !self.high;
            self.next = Time::after(Self::HALF_PERIOD_MS);
        }
    }
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    board::fail_safe(Restart::Error)
}
