# Example: build hello.c with morpheus
#
# Usage:
#   make              — build with metamorphic transforms
#   make disasm       — show disassembly
#   make compare      — build twice and diff the disassembly
#   make clean        — remove build artifacts
#   make METAMORPHIC=0 — build without transforms

CC      = gcc
CFLAGS  = -O2 -Wall -ffunction-sections -fdata-sections

METAMORPHIC       ?= 1
METAMORPHIC_SEED  ?=
METAMORPHIC_LEVEL ?= 1

ifeq ($(METAMORPHIC),1)
  SEED_FLAG = $(if $(METAMORPHIC_SEED),--seed $(METAMORPHIC_SEED),)

hello.o: hello.c
	$(CC) $(CFLAGS) -S -o hello.s hello.c
	morpheus hello.s hello.m.s --level $(METAMORPHIC_LEVEL) $(SEED_FLAG)
	$(CC) -c -o hello.o hello.m.s
	@rm -f hello.s hello.m.s
else
hello.o: hello.c
	$(CC) $(CFLAGS) -c -o hello.o hello.c
endif

hello: hello.o
	$(CC) -o hello hello.o

disasm: hello
	objdump -d hello | head -80

compare: hello.c
	@echo "=== Build 1 ==="
	$(CC) $(CFLAGS) -S -o hello.s hello.c
	morpheus hello.s hello.1.s --level $(METAMORPHIC_LEVEL)
	$(CC) -c -o hello.1.o hello.1.s
	$(CC) -o hello.1 hello.1.o
	objdump -d hello.1 > build1.disasm
	@echo "=== Build 2 ==="
	$(CC) $(CFLAGS) -S -o hello.s hello.c
	morpheus hello.s hello.2.s --level $(METAMORPHIC_LEVEL)
	$(CC) -c -o hello.2.o hello.2.s
	$(CC) -o hello.2 hello.2.o
	objdump -d hello.2 > build2.disasm
	@echo "=== Differences ==="
	diff build1.disasm build2.disasm || true
	@rm -f hello.s hello.1.s hello.2.s hello.1.o hello.2.o hello.1 hello.2

clean:
	rm -f hello hello.o hello.s hello.m.s *.disasm

.PHONY: clean disasm compare
