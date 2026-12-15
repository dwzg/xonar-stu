/* M058ZAN. Asus's image and the updater's checksum cover the first 16 KB. */
MEMORY
{
    FLASH : ORIGIN = 0x00000000, LENGTH = 16K
    RAM : ORIGIN = 0x20000000, LENGTH = 4K
}

ENTRY(reset)
STACK_TOP = ORIGIN(RAM) + LENGTH(RAM);

SECTIONS
{
    .vectors : { LONG(STACK_TOP) KEEP(*(.vectors)) } > FLASH
    .text : { *(.text .text.*) *(.rodata .rodata.*) } > FLASH
    .data : { *(.data .data.*) } > RAM AT > FLASH
    .bss (NOLOAD) : ALIGN(4) { BSS_START = .; *(.bss .bss.*) *(COMMON) . = ALIGN(4); BSS_END = .; } > RAM
    /* kept over restarts that do not go through the bootloader */
    .noinit (NOLOAD) : ALIGN(4) { *(.noinit) } > RAM
    /DISCARD/ : { *(.ARM.exidx .ARM.exidx.*) *(.ARM.extab*) }
}

ASSERT(SIZEOF(.vectors) == 0xC0, "vector table must have 48 entries")
ASSERT(SIZEOF(.data) == 0, "the startup code does not copy initial data")
