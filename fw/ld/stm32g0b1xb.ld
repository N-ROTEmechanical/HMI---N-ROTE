/* STM32G0B1CB: 128 kB flash, 144 kB RAM.
 * Poslední 4 kB flash (2 stránky po 2 kB) = konfigurace (dvě kopie). */
MEMORY
{
    FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 124K
    CONFIG (r)  : ORIGIN = 0x0801F000, LENGTH = 4K
    RAM (rwx)   : ORIGIN = 0x20000000, LENGTH = 144K
}

_estack = ORIGIN(RAM) + LENGTH(RAM);
_config_start = ORIGIN(CONFIG);

SECTIONS
{
    .isr_vector : { KEEP(*(.isr_vector)) } > FLASH
    .text : {
        *(.text*)
        *(.rodata*)
        . = ALIGN(4);
    } > FLASH
    .ARM.exidx : { *(.ARM.exidx*) } > FLASH
    _sidata = LOADADDR(.data);
    .data : {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > RAM AT > FLASH
    .bss (NOLOAD) : {
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > RAM
    /DISCARD/ : { *(.ARM.attributes) }
}
