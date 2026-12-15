//! Plays the selected input: follows its sample rate, and keeps gain and LEDs
//! up to date.

use crate::audio::{AudioChips, DigitalInput};
use crate::board;
use crate::leds::{self, Leds};
use crate::mcu::clock::{Time, sleep};
use crate::mcu::gpio::Edges;
use crate::mcu::watchdog;
use crate::settings::{Settings, Source};
use crate::signal::Signal;
use crate::usb_chip;

/// How often to look for a signal while there is none.
const SEARCH_MS: u32 = 250;
/// How often to look at the DAC's clock while USB plays. A fault counts when it
/// is seen twice in a row: the DAC reports one for a moment while the clock
/// chip locks anew.
const CLOCK_CHECK_MS: u32 = 500;
/// After repairs that did not help, the checks come up to 2^this times as
/// seldom, so that a fault that they cannot end costs little.
const MAX_BACKOFF: u8 = 6;
/// How often to read the USB chip's status until its first stream.
const STREAM_POLL_MS: u32 = 50;
/// From seeing the first stream to having the clock chip lock anew: the stream
/// and the bad lock came within the same 0.2 s, in an unknown order.
const RELOCK_DELAY_MS: u32 = 50;

/// The USB chip's first stream after power-on, which leaves the clock chip
/// badly locked (measured on Windows).
#[derive(Clone, Copy)]
enum FirstStream {
    /// Not seen yet. `idle`: a status without the stream was read, so a stream
    /// seen later is a new one.
    Awaited { next: Time, idle: bool },
    /// Seen: when to have the clock chip lock anew.
    Started { relock: Time },
    /// Over, or there before the chips were set up.
    Over,
}

pub struct Player {
    pub chips: AudioChips,
    pub leds: Leds,
    settings: Settings,
    /// The signal the chips are set up for. None: they are muted.
    playing: Option<Signal>,
    /// The chips may be audible, since the last attempt to mute them failed.
    mute_due: bool,
    /// When to look at the signal without being told that it changed.
    next_check: Option<Time>,
    /// When to look at the DAC's clock. None: not now.
    clock_check: Option<Time>,
    /// The last look found a clock fault.
    clock_suspect: bool,
    /// Repairs of the clock since it was last found good.
    repairs_in_row: u8,
    first_stream: FirstStream,
    pub counters: Counters,
}

/// For diagnostics.
#[derive(Default)]
pub struct Counters {
    pub setups: u16,
    /// Signal changes while the chips were set up for the last one. Asus's
    /// firmware misses these.
    pub changes_during_setup: u16,
    /// Bad locks of the clock chip that were repaired.
    pub clock_repairs: u16,
    /// Times the clock chip was made to lock anew after the first stream.
    pub early_relocks: u16,
    /// "Rate changed" signals from the USB chip without a change of the rate.
    pub unchanged_rates: u16,
}

impl Player {
    pub fn new(chips: AudioChips, settings: Settings) -> Self {
        let mut player = Self {
            chips,
            leds: Leds::new(),
            settings,
            playing: None,
            mute_due: false,
            next_check: None,
            clock_check: None,
            clock_suspect: false,
            repairs_in_row: 0,
            first_stream: FirstStream::Awaited { next: Time::now(), idle: false },
            counters: Counters::default(),
        };
        player.set_gain(settings.high_gain);
        player.select(settings.source);
        player
    }

    pub fn settings(&self) -> Settings {
        self.settings
    }

    pub fn set_gain(&mut self, high: bool) {
        self.settings.high_gain = high;
        board::HIGH_GAIN.set(high);
        self.update_leds();
    }

    pub fn toggle_gain(&mut self) {
        self.set_gain(!self.settings.high_gain);
    }

    pub fn select_next(&mut self) {
        self.select(self.settings.source.next());
    }

    /// Switches to a source, or sets it up again if it is the present one.
    pub fn select(&mut self, source: Source) {
        self.settings.source = source;
        self.next_check = None;
        self.update_leds();
        match digital_input(source) {
            Some(input) => {
                self.stop(input);
                board::AUX_RELAY.set(false);
                // if this fails there is no signal, and the search goes on
                let _ = self.chips.select(input);
                self.check_signal(input);
            }
            None => {
                const SWITCH_MS: u32 = 760;
                board::AUX_RELAY.set(false);
                sleep(SWITCH_MS);
                board::AUX_RELAY.set(true);
            }
        }
    }

    /// To be called on each tick.
    pub fn update(&mut self, edges: &Edges) {
        self.update_leds();
        let Some(input) = digital_input(self.settings.source) else { return };
        let changed = match input {
            // ASIO raises the pin when it starts, along with a new rate
            DigitalInput::Usb => {
                edges.has(board::USB_RATE_CHANGED) || edges.has(board::BIT_PERFECT)
            }
            DigitalInput::Coax | DigitalInput::Toslink => edges.has(board::SPDIF_CHANGED),
        };
        if changed || self.next_check.is_some_and(Time::reached) {
            let setups = self.counters.setups;
            self.check_signal(input);
            if edges.has(board::USB_RATE_CHANGED) && self.counters.setups == setups {
                let count = &mut self.counters.unchanged_rates;
                *count = count.saturating_add(1);
            }
        } else if input == DigitalInput::Usb {
            // the edge was missed, or the chip did not answer
            if board::USB_RATE_CHANGED.is_high() && self.next_check.is_none() {
                self.next_check = Some(Time::after(SEARCH_MS));
            }
        } else if self.playing.is_some()
            && (edges.has(board::SPDIF_ERROR) || board::SPDIF_ERROR.is_high())
        {
            self.stop(input);
            self.next_check = Some(Time::after(SEARCH_MS));
        }
        // measured with USB only
        if input == DigitalInput::Usb && self.clock_check.is_some_and(Time::reached) {
            self.check_clock(input);
        }
        if input == DigitalInput::Usb {
            self.follow_first_stream(input);
        }
    }

    /// Reads the USB chip's status until its first stream, and then has the
    /// clock chip lock anew. The clock watch would notice the bad lock too, but
    /// only after a second of noise.
    fn follow_first_stream(&mut self, input: DigitalInput) {
        match self.first_stream {
            // only once there is a signal: before, the search reads the status
            FirstStream::Awaited { next, idle } if next.reached() && self.playing.is_some() => {
                let retry = Time::after(STREAM_POLL_MS);
                self.first_stream = match self.chips.usb_status() {
                    Ok(status) if status & usb_chip::STREAMED == 0 => {
                        FirstStream::Awaited { next: retry, idle: true }
                    }
                    Ok(_) if idle => FirstStream::Started { relock: Time::after(RELOCK_DELAY_MS) },
                    Ok(_) => FirstStream::Over,
                    Err(_) => FirstStream::Awaited { next: retry, idle },
                };
            }
            FirstStream::Started { relock } if relock.reached() => {
                self.first_stream = FirstStream::Over;
                let count = &mut self.counters.early_relocks;
                *count = count.saturating_add(1);
                self.stop(input);
                self.check_signal(input);
            }
            _ => {}
        }
    }

    /// Mutes. If that fails, the next check tries it again.
    fn stop(&mut self, input: DigitalInput) {
        self.mute_due = self.chips.mute(input).is_err();
        self.playing = None;
        self.clock_check = None;
    }

    /// Sets the chips up again if the clock chip's lock has gone bad, which
    /// nothing else would notice: the signal is unchanged.
    fn check_clock(&mut self, input: DigitalInput) {
        self.clock_check = Some(Time::after(CLOCK_CHECK_MS));
        match self.chips.clock_faulty() {
            Ok(false) => {
                self.clock_suspect = false;
                self.repairs_in_row = 0;
            }
            Ok(true) if !self.clock_suspect => self.clock_suspect = true,
            Ok(true) => {
                self.repairs_in_row = self.repairs_in_row.saturating_add(1);
                let count = &mut self.counters.clock_repairs;
                *count = count.saturating_add(1);
                self.stop(input);
                self.check_signal(input);
            }
            Err(_) => {} // the next check tries again
        }
    }

    /// Sets the chips up for the present signal. Looks again after each setup,
    /// since the signal may have changed meanwhile.
    fn check_signal(&mut self, input: DigitalInput) {
        /// A limit only for a signal that never settles.
        const SETUPS: u32 = 10;
        self.next_check = None;
        for round in 0..SETUPS {
            watchdog::feed(); // ten setups can take longer than it waits
            // these are covered by the next line, or were caused by the setup
            Edges::take();
            let signal = self.chips.signal(input);
            if signal.is_some() && signal == self.playing {
                return;
            }
            if round > 0 {
                let count = &mut self.counters.changes_during_setup;
                *count = count.saturating_add(1);
            }
            if self.playing.is_some() || self.mute_due {
                self.stop(input);
            }
            let Some(signal) = signal else { break };
            if self.mute_due {
                break;
            }
            self.counters.setups = self.counters.setups.saturating_add(1);
            if self.chips.play(input, signal.class).is_err() {
                self.stop(input);
                break;
            }
            self.playing = Some(signal);
            // the setup has made the clock chip lock anew
            self.clock_suspect = false;
            let wait = CLOCK_CHECK_MS << self.repairs_in_row.min(MAX_BACKOFF);
            self.clock_check = Some(Time::after(wait));
        }
        self.next_check = Some(Time::after(SEARCH_MS));
    }

    fn update_leds(&mut self) {
        let Settings { source, high_gain } = self.settings;
        let gain = if high_gain { leds::HIGH_GAIN } else { leds::LOW_GAIN };
        let told = source == Source::Usb && board::BIT_PERFECT.is_high();
        let bit_perfect = if told { leds::BIT_PERFECT } else { 0 };
        self.leds.show(leds::input(source as u32 - 1) | gain | bit_perfect);
    }
}

fn digital_input(source: Source) -> Option<DigitalInput> {
    match source {
        Source::Usb => Some(DigitalInput::Usb),
        Source::Coax => Some(DigitalInput::Coax),
        Source::Toslink => Some(DigitalInput::Toslink),
        Source::Aux => None,
    }
}
