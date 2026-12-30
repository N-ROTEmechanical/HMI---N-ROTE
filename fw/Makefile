# Firmware CAN modulů N-ROTE (STM32G0B1CBT6)
#   make            -> build/nrote-light.hex, nrote-button.hex, nrote-touch.hex
#   make test       -> testy logiky na PC (gcc)
#   make flash-light / flash-button / flash-touch  (USB-C, dfu-util)
#   make swd-light ...                              (ST-Link, STM32CubeProgrammer)

TOOLCHAIN ?= arm-none-eabi-
CC      := $(TOOLCHAIN)gcc
OBJCOPY := $(TOOLCHAIN)objcopy
SIZE    := $(TOOLCHAIN)size
HOSTCC  ?= gcc
PROGRAMMER ?= STM32_Programmer_CLI

CFLAGS := -mcpu=cortex-m0plus -mthumb -std=gnu11 -Os -g3 -Wall -Wextra -Werror \
          -ffreestanding -ffunction-sections -fdata-sections \
          -Icore -Ivendor/cmsis -Ivendor/stm32g0 -DSTM32G0B1xx
LDFLAGS := -nostartfiles -Tld/stm32g0b1xb.ld -Wl,--gc-sections -Wl,--print-memory-usage --specs=nano.specs

CORE := core/startup.c core/main.c core/hw.c core/fdcan.c core/canopen.c core/config.c \
        core/crc.c core/nvm.c
LED  := core/led_engine.c core/ws2812.c core/ws2812_encode.c

SRC_light  := $(CORE) $(LED) apps/light/app_light.c
SRC_button := $(CORE) apps/button/app_button.c apps/button/button_logic.c
SRC_touch  := $(CORE) $(LED) apps/touch/app_touch.c apps/touch/touch_logic.c \
              apps/touch/i2c.c apps/touch/cy8cmbr3116.c apps/touch/cy8_config.c

APPS := light button touch
HDRS := $(wildcard core/*.h apps/*/*.h) Makefile ld/stm32g0b1xb.ld

.PHONY: all clean test diag $(addprefix flash-,$(APPS)) $(addprefix swd-,$(APPS))
.SECONDEXPANSION:
.SECONDARY:
all: $(foreach a,$(APPS),build/nrote-$(a).hex build/nrote-$(a).bin)

build/nrote-%.elf: $(HDRS) $$(SRC_$$*)
	@mkdir -p build
	$(CC) $(CFLAGS) -Iapps/$* $(SRC_$*) $(LDFLAGS) -Wl,-Map=build/nrote-$*.map -o $@
	$(SIZE) $@

# Diagnostická verze majáku: 3 s po startu zapíše stav do flash (viz core/diag.h)
build/nrote-light-diag.elf: $(HDRS) $(SRC_light) core/diag.c
	@mkdir -p build
	$(CC) $(CFLAGS) -DNR_DIAG -Iapps/light $(SRC_light) core/diag.c $(LDFLAGS) -o $@
	$(SIZE) $@

# Test pořadí barev pásku: 1..4 segmenty = 1..4. bajt pixelu, každý krok 2 s
build/nrote-light-colortest.elf: $(HDRS) $(SRC_light)
	@mkdir -p build
	$(CC) $(CFLAGS) -DNR_COLORTEST -Iapps/light $(SRC_light) $(LDFLAGS) -o $@
	$(SIZE) $@

diag: build/nrote-light-diag.bin build/nrote-light-colortest.bin

build/%.hex: build/%.elf
	$(OBJCOPY) -O ihex $< $@

build/%.bin: build/%.elf
	$(OBJCOPY) -O binary $< $@

# USB-C (zavaděč STM32 USB DFU, dfu-util)
flash-%: build/nrote-%.bin
	tools/flash-usb.sh $<

# SWD přes ST-Link (záložní cesta)
swd-%: build/nrote-%.hex
	$(PROGRAMMER) -c port=SWD -w $< -v -rst

TEST_SRC := tests/test_main.c core/canopen.c core/config.c core/crc.c core/led_engine.c \
            core/ws2812_encode.c apps/button/button_logic.c apps/touch/touch_logic.c \
            apps/touch/cy8_config.c
test: $(TEST_SRC) $(HDRS) tests/test.h
	@mkdir -p build
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -g -fsanitize=address,undefined \
	    -Icore -Iapps/button -Iapps/touch -Itests -DHOST_TEST $(TEST_SRC) -o build/test
	./build/test

clean:
	rm -rf build
