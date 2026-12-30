/*
 * Minimal PIC linker script — merges all sections into a single .text
 * section so the resulting binary is fully position independent.
 *
 * Usage: gcc -nostdlib -Wl,-T,linker.ld -o output.pe $(OBJECTS)
 * Then:  objcopy -O binary -j .text output.pe output.bin
 */
ENTRY(_start)

SECTIONS
{
    .text :
    {
        *(.text*)
        *(.rdata*)
        *(.data*)
        *(.bss*)
    }

    /DISCARD/ :
    {
        *(.comment)
        *(.note*)
        *(.eh_frame*)
        *(.pdata*)
        *(.xdata*)
        *(.debug*)
    }
}
