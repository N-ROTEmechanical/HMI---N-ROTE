# Firmware CAN modulů N-ROTE

Jeden firmware základ pro tři desky se STM32G0B1CBT6 a TCAN1042: **CAN-light** (maják nebo LED pásek), **CAN-button** (4 tlačítka a 4 kontrolky 24 V) a **CAN-TOUCH V5.5** (kapacitní kolečko a prstenec 20 LED). Moduly mluví CANopenem s reTerminalem (node 1), 500 kbit/s, adresy přiděluje reTerminal přes LSS.

Stav: **přeloženo a otestováno na PC, na deskách zatím neověřeno.** Před nasazením projít [Oživení](#oživení-na-stole).

## Struktura

```
fw/
  core/            společné jádro: takt 64 MHz, FDCAN, CANopen + LSS, flash konfigurace,
                   LED engine (scény, animace), WS2812/WS2814 přes TIM2+DMA
  core/pinout.h    všechny piny na jednom místě (z netlistu DPS)
  apps/light/      CAN-light
  apps/button/     CAN-button
  apps/touch/      CAN-TOUCH (CY8CMBR3116, vyhodnocení úhlu)
  boot/            zavaděč: příjem nového FW po CAN, instalace, spuštění aplikace
  client/          knihovna v C pro nahrání FW z jiného zařízení (ESP32)
  docs/            CAN protokol a objektový slovník, aktualizace po CAN
  tests/           testy logiky na PC
  tools/           nrote_can.py – servisní nástroj (SocketCAN), nrote_update.py – FW po CAN
  vendor/          CMSIS hlavičky (Apache 2.0, ST/ARM)
```

Bez HAL a bez RTOS, jen CMSIS registry. Velikost: light 8 kB, button 8 kB, touch 11 kB flash z 52 kB, zavaděč 5 kB z 16 kB. Poslední 4 kB flash drží konfiguraci ve dvou kopiích s CRC32.

## Sestavení

```sh
sudo apt install gcc-arm-none-eabi libnewlib-arm-none-eabi   # nebo Arm GNU Toolchain
cd fw
make          # build/nrote-<deska>.bin (USB), .hex (ST-Link), .nfw (CAN)
make test     # testy na PC
make emutest  # přeložené obrazy v emulátoru (pip install unicorn python-can)
```

GitHub Actions sestaví HEX a spustí testy u každého pushe (`.github/workflows/fw.yml`), soubory jsou ke stažení jako artefakt běhu.

## Nahrání

**Po CAN** (moduly, které už mají zavaděč): `tools/nrote_update.py flash nrote-light.nfw --node 10`. Postup, chování při výpadku a protokol jsou v [docs/can-update.md](docs/can-update.md).

**Přes USB-C (výchozí)** – vestavěný zavaděč STM32 (USB DFU), bez programátoru. Deska se z USB napájí (VBUS → SS14 → LDO 3,3 V), 24 V není potřeba. Z USB ale nejede CAN ani 5V výstup LED, ty potřebují 24 V.

```sh
brew install dfu-util       # jednou
make flash-light            # nebo: tools/flash-usb.sh light|button|touch
```

- Nový čip: stačí připojit USB-C, prázdný čip sám naskočí do zavaděče.
- Už nahraný čip: držet **BOOT**, krátce stisknout **RESET**, pustit BOOT, pak nahrát.

Z výroby má STM32G0 `nBOOT_SEL = 1`, takže pin BOOT0 (tlačítko BOOT) se ignoruje a do zavaděče jde jen prázdný čip. FW proto při prvním startu nastaví `nBOOT_SEL = 0` a jednou se sám restartuje. Ostatní option bytes nemění. BOOT je na desce tlačítko SW2 mezi PA14 a 3,3 V, v klidu drží PA14 v nule vnitřní pull-down. Sestavení s `-DNR_KEEP_BOOT_SEL` tuto změnu vypne.

**Přes SWD (záloha)** – ST-Link na J5 (VTref 3,3 V, SWDIO, SWCLK, NRST, GND): `make swd-light`.

## Chování

| | CAN-light | CAN-button | CAN-TOUCH |
|---|---|---|---|
| Vstup z reTerminalu | RPDO1 scéna, jas | RPDO1 režim 4 kontrolek | RPDO1 scéna prstence |
| Výstup | — | TPDO1 stav, čítače stisků, držení | TPDO1 úhel, příznaky, kroky, ťuknutí |
| Ztráta reTerminalu (750 ms) | scéna „bez komunikace“ | OUTPUT_ARM = 0, kontrolky zhasnou | prstenec „bez komunikace“ |
| Výchozí node-ID | žádné (LSS) | žádné (LSS) | žádné (LSS) |

Animace běží v modulu, po CAN jde jen číslo scény. Barvy, animace a periody všech 16 scén jdou změnit přes SDO a uložit. Podrobně v [docs/object-dictionary.md](docs/object-dictionary.md).

## Oživení na stole

1. Nahrát FW přes USB-C (viz výše), pak napájet 24 V s omezením proudu.
2. reTerminal: `sudo ip link set can0 up type can bitrate 500000`, zakončení 120 Ω na obou koncích.
3. `tools/nrote_can.py scan` najde modul bez adresy (vypíše sériové číslo), `assign --serial … --product 1 --node 20` mu adresu uloží.
4. `tools/nrote_can.py master` simuluje reTerminal (heartbeat, SYNC) a vypisuje TPDO. V druhém terminálu `scene 20 2` apod.
5. Ověřit podle tabulky níže.

| Co ověřit | Proč |
|---|---|
| Pořadí barev pásku WS2814F (`2000:04`, výchozí R,G,B,W) | Převzato z původního FW, na pásku neověřeno. |
| Časování LED: 0 = 0,31 µs, 1 = 0,69 µs, bit 1,31 µs, reset 315 µs | Osciloskopem na DATA za převodníkem 5 V. |
| Proud pásku při stropu jasu 160/255 a 50 px | Strop je odhad, upravit `2000:05`. |
| Kontrolky: PWM 200 Hz přes TPS4H160 | U žárovek a LED kontrolek zkontrolovat blikání a ohřev. |
| CY8CMBR3116: konfigurace se zapíše a uloží | FW si přečte konfiguraci čipu, zapne 10 senzorů, vypne FSS, zapne GUARD (CS2 = E10) a uloží s CRC. Při nesouladu CRC převezme CRC spočtené čipem. |
| SHIELD (CS15/SH) | **Vypnuté.** Kódování SPO_CFG pro stínění ověřit v Infineon EZ-Click na prototypu a doplnit do `apps/touch/cy8_config.c`. |
| Práh dotyku 60 a citlivost | Naladit podle surových čítačů `2002:05–12` s krytem 2 mm. |
| Směr a počátek LED prstence | `2300:04` a `2300:05`, D1 má být na 12 h. |

## Rozhodnutí v návrhu

- **Vlastní malý CANopen místo CANopenNode.** CANopenNode na STM32 potřebuje HAL, generovaný slovník a víc paměti, a z CiA 301 využijeme jen zlomek. Tato implementace je na drátě kompatibilní (python-canopen, CANopenNode master, běžné analyzátory) a má testy. Kdyby bylo potřeba víc (segmentované SDO, mapovatelná PDO), lze jádro vyměnit bez změny aplikací.
- **Samostatný start do Operational** po boot-upu, aby modul po restartu nečekal na NMT. Výstupy stejně odjistí až heartbeat reTerminalu.
- **Tlačítko držené při zapnutí** se nepočítá jako stisk, takže restart modulu nevyvolá START.
- **Dotyk není bezpečnostní funkce.** Posílá jen požadavky, rozhoduje PLC.

## Další kroky

- Aktualizace FW po CAN ze servisní stránky reTerminalu.
- USB servisní konzole.
- EDS soubory pro CANopen nástroje.
- Diagnostika napájení (deska nemá dělič 24 V na ADC, šlo by měřit jen VDDA a teplotu čipu).

## Piny

Viz `core/pinout.h`. Ověřeno z netlistu DPS `revize-bourns` (light, button) a `CAN-TOUCH/v55`, shoduje se s původním FW `revize-prumysl/firmware`.

| Signál | Pin | Deska |
|---|---|---|
| CAN RX / TX | PB8 / PB9 (AF3) | všechny |
| LED DATA | PA0 TIM2_CH1 | light, touch |
| Tlačítka 1–4 | PA1–PA4, aktivní v 0, pull-up 22k na DPS | button |
| Kontrolky 1–4 | PA6, PA7, PB0, PB1 TIM3_CH1–4 | button |
| OUTPUT_ARM | PC6, aktivní v 1, pull-down 10k | button |
| I2C SCL / SDA | PB6 / PB7 (AF6), pull-up 4k7 | touch |

## Diagnostika majáku přes USB (bez CAN)

`make diag` vytvoří `build/nrote-light-diag.bin` (jinak stejný FW majáku). Ten 3 s po startu
zapíše stav do flash stránky 61: počet startů a důvod resetu, zdroj hodin, počet odeslaných
LED snímků a chyb DMA, kolik času je pin PA0 v 1, stav CANopen a konfiguraci pásku.

1. Nahrát `nrote-light-diag.bin` přes USB, odpojit USB, zapnout 24 V, počkat 5 s.
2. Připojit USB, držet BOOT, stisknout RESET (deska je v zavaděči).
3. `dfu-util -a 0 -s 0x0801E800:64 -U diag.bin && tools/diag_decode.py diag.bin`
