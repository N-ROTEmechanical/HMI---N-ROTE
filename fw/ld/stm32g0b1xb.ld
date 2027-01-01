/* Aplikace modulu.
 * Rozdělení flash STM32G0B1CB (128 kB, stránky 2 kB) – musí sedět s core/image.h:
 *   0x08000000  16 kB  zavaděč (mění se jen přes USB)
 *   0x08004000  52 kB  aplikace
 *   0x08011000  52 kB  odkladiště pro nový FW přes CAN (zároveň záloha)
 *   0x0801E000   2 kB  volné,  0x0801E800 2 kB diagnostika
 *   0x0801F000   4 kB  konfigurace (dvě kopie)
 * Posledních 32 B RAM je schránka mezi aplikací a zavaděčem. */
MEMORY
{
    FLASH (rx)  : ORIGIN = 0x08004000, LENGTH = 52K - 4
    RAM (rwx)   : ORIGIN = 0x20000000, LENGTH = 144K - 32
}

INCLUDE sections.ld
