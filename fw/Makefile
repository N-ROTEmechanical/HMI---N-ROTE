# Firmware CAN modulů N-ROTE (STM32G0B1CBT6)
#   make            -> build/nrote-<deska>.bin  zavaděč + aplikace, nahrání přes USB
#                      build/nrote-<deska>.hex  totéž pro ST-Link
#                      build/nrote-<deska>.nfw  jen aplikace, aktualizace po CAN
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
LDBASE := -nostartfiles -Lld -Wl,--gc-sections -Wl,--print-memory-usage --specs=nano.specs
LDFLAGS := $(LDBASE) -Tld/stm32g0b1xb.ld

CORE := core/startup.c core/main.c core/hw.c core/fdcan.c core/rate_scan.c core/canopen.c core/config.c \
        core/crc.c core/nvm.c core/flash.c
BOOT := core/startup.c core/hw.c core/fdcan.c core/rate_scan.c core/config.c core/crc.c core/nvm.c core/flash.c \
        boot/boot_main.c boot/boot_proto.c boot/image.c
LED  := core/fx.c core/led_engine.c core/ws2812.c core/ws2812_encode.c

SRC_light  := $(CORE) $(LED) apps/light/app_light.c
SRC_button := $(CORE) apps/button/app_button.c apps/button/button_logic.c
SRC_touch  := $(CORE) $(LED) apps/touch/app_touch.c apps/touch/touch_logic.c \
              apps/touch/i2c.c apps/touch/cy8cmbr3116.c apps/touch/cy8_config.c

APPS := light button touch
PRODUCT_light := 1
PRODUCT_button := 2
PRODUCT_touch := 3
HDRS := $(wildcard core/*.h apps/*/*.h boot/*.h ld/*.ld) Makefile
PYTHON ?= python3
GITREV := $(shell git rev-parse --short=8 HEAD 2>/dev/null || echo 0)
# změní se jen s novým commitem, aby se do obrazu dostalo správné číslo sestavení
$(shell mkdir -p build; [ "$$(cat build/.gitrev 2>/dev/null)" = "$(GITREV)" ] || echo $(GITREV) > build/.gitrev)

.PHONY: all clean test emutest diag $(addprefix flash-,$(APPS)) $(addprefix swd-,$(APPS))
.SECONDEXPANSION:
.SECONDARY:
all: $(foreach a,$(APPS),build/nrote-$(a).hex build/nrote-$(a).bin build/nrote-$(a).nfw)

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

# Zavaděč, zvlášť pro každý typ desky (odmítne FW pro jinou desku)
build/boot-%.elf: $(HDRS) $(BOOT)
	@mkdir -p build
	$(CC) $(CFLAGS) -Iboot -DNR_PRODUCT=$(PRODUCT_$*) $(BOOT) $(LDBASE) -Tld/boot.ld -Wl,-Map=build/boot-$*.map -o $@
	$(SIZE) $@

build/%.raw: build/%.elf
	$(OBJCOPY) -O binary $< $@

# nrote-light, nrote-light-diag, nrote-light-colortest -> deska je druhé slovo
build/nrote-%.nfw build/nrote-%.bin &: build/nrote-%.raw build/boot-$$(firstword $$(subst -, ,$$*)).raw build/.gitrev tools/fw_image.py
	$(PYTHON) tools/fw_image.py seal $< --boot build/boot-$(firstword $(subst -, ,$*)).raw \
	    --product $(PRODUCT_$(firstword $(subst -, ,$*))) --build $(GITREV) \
	    --nfw build/nrote-$*.nfw --full build/nrote-$*.bin

build/%.hex: build/%.bin
	$(OBJCOPY) -I binary -O ihex --change-addresses 0x08000000 $< $@

# USB-C (zavaděč STM32 USB DFU, dfu-util)
flash-%: build/nrote-%.bin
	tools/flash-usb.sh $<

# SWD přes ST-Link (záložní cesta)
swd-%: build/nrote-%.hex
	$(PROGRAMMER) -c port=SWD -w $< -v -rst

TEST_SRC := tests/test_main.c core/canopen.c core/config.c core/crc.c core/led_engine.c core/fx.c \
            core/ws2812_encode.c apps/button/button_logic.c apps/touch/touch_logic.c \
            apps/touch/cy8_config.c tests/test_boot.c core/rate_scan.c boot/boot_proto.c boot/image.c client/nrote_fw_client.c
test: $(TEST_SRC) $(HDRS) tests/test.h
	@mkdir -p build
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -g -fsanitize=address,undefined \
	    -Icore -Iboot -Iclient -Iapps/button -Iapps/touch -Itests -DHOST_TEST $(TEST_SRC) -o build/test
	./build/test

# Skutečné přeložené obrazy v emulátoru Cortex-M0+ (pip install unicorn python-can)
emutest: all
	$(PYTHON) tests/emu_test.py

clean:
	rm -rf build
