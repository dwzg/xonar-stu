//! Vector table and entry point.

use core::arch::naked_asm;

use super::{Restart, clock, watchdog};
use crate::board;

type Handler = extern "C" fn();

/// Everything after the initial stack pointer, which the linker script adds.
#[unsafe(link_section = ".vectors")]
#[used]
static VECTORS: [Handler; 47] = {
    let mut vectors = [fault as Handler; 47];
    vectors[0] = reset;
    vectors[14] = clock::tick;
    vectors[16] = watchdog::interrupt;
    vectors
};

/// Clears the static variables and calls main. There are none with other initial
/// values, which the linker script checks.
#[unsafe(naked)]
#[unsafe(no_mangle)]
extern "C" fn reset() {
    naked_asm!(
        "ldr r0, =BSS_START",
        "ldr r1, =BSS_END",
        "movs r2, #0",
        "2: cmp r0, r1",
        "bhs 3f",
        "str r2, [r0]",
        "adds r0, #4",
        "b 2b",
        "3: bl {main}",
        "udf #0",
        main = sym crate::main,
    )
}

extern "C" fn fault() {
    board::fail_safe(Restart::Error)
}
