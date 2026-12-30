/*
 * Minimal example for morpheus demonstration.
 *
 * This is a simple program that prints "Hello, World!" using write(2).
 * Compile with morpheus to see structurally different assembly each time:
 *
 *   make              # builds with morpheus (random seed)
 *   make disasm       # shows the disassembly
 *   make compare      # builds twice and diffs the disassembly
 */
#include <unistd.h>

static const char msg[] = "Hello, World!\n";

int main(void)
{
    int status = 42;
    int result = 0;

    write(STDOUT_FILENO, msg, sizeof(msg) - 1);

    /* Some arithmetic to give morpheus instructions to transform */
    for (int i = 0; i < 10; i++) {
        status = status ^ (i * 7);
        result = result + status;
        if (result > 1000)
            result = result - 500;
    }

    return result & 0xFF;
}
