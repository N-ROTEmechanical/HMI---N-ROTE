# Aktualizace FW modulů po CAN

Nový firmware jde do majáku, pásku, tlačítek i dotykového kolečka po CAN sběrnici, bez rozebírání stroje. Poslat ho může reTerminal, PC s převodníkem USB-CAN nebo panel Waveshare (ESP32).

**Stav:** nahrání po CAN ověřeno na skutečném majáku z panelu Waveshare (2026-12-30). Tlačítka, dotykové kolečko, výpadky napájení a hledání rychlosti jsou ověřené jen testy na PC a v emulátoru.

## Soubory

| Soubor | Obsah | Použití |
|---|---|---|
| `nrote-<typ>.bin` | zavaděč + aplikace | první nahrání a záloha **přes USB** |
| `nrote-<typ>.nfw` | jen aplikace | aktualizace **po CAN** |

Deska musí jednou dostat `.bin` přes USB, tím se do ní dostane zavaděč. Potom už stačí CAN. Uložená adresa a nastavení modulu nahráním přes USB nezmizí.

## Použití na reTerminalu

```sh
pip install python-can
fw/tools/nrote_update.py info                          # co je na sběrnici a jaký má FW
fw/tools/nrote_update.py flash nrote-light.nfw --node 10
fw/tools/nrote_update.py flash nrote-light.nfw --all   # všechny majáky a pásky, po jednom
```

`nrote-core` může běžet dál. **Stroj musí stát:** modul během nahrávání (odhad 5–10 s) nesvítí a neposílá stisky tlačítek.

## Co se stane při potížích

| Situace | Výsledek |
|---|---|
| Přerušený přenos, odpojený kabel | Aplikace je nedotčená. Bez dalšího SDO se modul po 30 s vrátí do původního FW. |
| Výpadek napájení při příjmu | Po zapnutí běží původní FW. |
| Výpadek napájení při instalaci | Po zapnutí zavaděč instalaci dokončí z odkladiště. |
| Poškozený soubor nebo FW pro jiný typ desky | Zavaděč ho odmítne, zůstane původní FW. |
| Nový FW po startu zamrzne | Po 3 restartech watchdogem zůstane zavaděč na CANu a čeká na jiný FW. Po 30 s bez SDO zkusí aplikaci znovu. |
| V modulu je uložená špatná rychlost CAN | Modul i zavaděč ji do několika sekund najdou samy podle provozu na sběrnici, aplikace ji i uloží. |
| Modul bez adresy | Po CAN aktualizovat nejde, nejdřív přidělit adresu přes LSS. |
| Cokoli jiného | USB: držet BOOT, stisknout RESET, nahrát `.bin`. Zavaděč v ROM čipu nejde smazat. |

Automatický návrat ke staré verzi, když nový FW běží, ale chová se špatně, není. Nahraje se starší `.nfw`.

## Protokol

500 kbit/s (nebo rychlost uložená v modulu), 11bitová ID. Vše jde přes SDO: požadavek `0x600+id`, odpověď `0x580+id`, vždy 8 bajtů, čísla little endian. Na každý požadavek přijde jedna odpověď a další se posílá až po ní. Doporučený timeout je 1 s, protože mazání stránky flash modul na desítky ms zdrží.

`80 <index lo> <index hi> <sub> <kód u32>` = modul požadavek odmítl.

| Objekt | Aplikace | Zavaděč |
|---|---|---|
| 1018:02 u32 | typ: 1 light, 2 button, 3 touch | stejné |
| 1018:03 u32 | verze FW | verze nainstalované aplikace, 0 = žádná |
| 1F50:01 | – | zápis obrazu `.nfw` (segmentovaný download) |
| 1F51:01 u8 | čte se 1; zápis 0 = přejít do zavaděče | čte se 0; zápis 1 = nainstalovat a spustit |
| 1F56:01 u32 | CRC běžícího FW | CRC nainstalované aplikace, 0 = žádná |
| 1F57:01 u32 | – | 0 nic, 1 přijímá, 2 připraveno, 3 vadný obraz, 4 chyba flash |
| 2001:07 u32 | číslo sestavení (git) | – |
| 2F10:01–03 | – | verze protokolu (1), max. velikost, proč stojí: 0 žádost, 1 chybí aplikace, 2 aplikace padá, 3 chyba instalace |

Zavaděč posílá heartbeat `0x700+id` se stavem `7F` každých 250 ms. RPDO, SYNC a LSS ignoruje.

### Postup pro uzel 10 (`60A` → / `58A` ←)

1. **Typ desky:** → `40 18 10 02 00 00 00 00`, ← `43 18 10 02 01 00 00 00` (1 = light). Musí souhlasit se souborem.
2. **Má zavaděč?** → `40 51 1F 01 …`, ← `4F 51 1F 01 01` = běží aplikace. Odpověď `80` = starý FW, nejdřív USB.
3. **Do zavaděče:** → `2F 51 1F 01 00 …`, ← `60 51 1F 01`. Pak každých 200 ms číst 1F51:01, dokud nevrátí 0 (nejvýš 8 s).
4. **Zahájit:** → `21 50 1F 01 <velikost u32>`, ← `60 50 1F 01`.
5. **Segmenty po 7 bajtech:** → `[řídicí bajt][7 B dat]`, ← `20` nebo `30`.
   Řídicí bajt = `toggle << 4 | (7 − počet bajtů) << 1 | poslední`. Toggle začíná 0 a po každém segmentu se přepne. Odpověď je `0x20 | toggle << 4`. Poslední segment potvrdí zavaděč, až když souhlasí velikost, typ i CRC.
6. **Instalovat:** → `2F 51 1F 01 01 …`, ← `60 51 1F 01`. Modul zkopíruje FW a restartuje se.
7. **Ověřit:** číst 1F51:01, dokud nevrátí 1 (nejvýš 10 s), počkat 2 s a znovu přečíst 1F51:01 = 1 a 1F56:01 = CRC souboru (poslední 4 bajty `.nfw`).

Při chybě v kroku 4–5 začít znovu krokem 4. Přenos navázat uprostřed nejde.

### Knihovna pro ESP32

[`client/nrote_fw_client.c`](../client/nrote_fw_client.c) dělá celý postup, je to čisté C bez závislostí. Stačí dodat `send`, `recv` a `delay_ms`:

```c
static bool tx(void *c, uint16_t id, const uint8_t *d, uint8_t len) {
    twai_message_t m = { .identifier = id, .data_length_code = len };
    memcpy(m.data, d, len);
    return twai_transmit(&m, pdMS_TO_TICKS(100)) == ESP_OK;
}
/* recv: čekat na rámec s daným ID; ostatní rámce předat zbytku aplikace */
nrfw_io_t io = { .send = tx, .recv = rx, .delay_ms = wait, .progress = bar };
nrfw_result_t r = nrfw_update(&io, 10, nfw_data, nfw_len);
```

- Volání blokuje několik sekund, patří do vlastní úlohy.
- Rámce z TWAI má číst jen jedna úloha a odpovědi `0x580+id` předávat do fronty pro `recv`. Frontu před každým `send` vyprázdnit.
- Během nahrávání neposílat stejnému modulu jiné SDO. Heartbeat, SYNC a RPDO mohou běžet dál.
- Aktualizaci smí v jednu chvíli dělat jen jeden master.

## Paměť modulu

| Adresa | Velikost | Obsah |
|---|---|---|
| 0x08000000 | 16 kB | zavaděč, mění se jen přes USB |
| 0x08004000 | 52 kB | aplikace |
| 0x08011000 | 52 kB | odkladiště nového FW, po instalaci slouží jako záloha |
| 0x0801E800 | 2 kB | diagnostika |
| 0x0801F000 | 4 kB | konfigurace ve dvou kopiích |

Zavaděč se po CAN nemění, proto se nesmí měnit `core/image.h` ani začátek `nr_config_t` (magic, size, sequence, node_id, bitrate) a CRC na jejím konci. Zbytek konfigurace měnit jde. Po změně její verze modul načte výchozí hodnoty a adresu si nechá, nastavení je potřeba poslat znovu.

## Opravy zavaděče se po CAN nenahrají

Zavaděč (prvních 16 kB) se po CAN nikdy nepřepisuje, po CAN jde jen aplikace.
Oprava v zavaděči se proto do už nahraných desek dostane jen přes USB
(`nrote-<deska>.bin`, BOOT + RESET, `tools/flash-usb.sh`). Týká se to i
ošetření chyby ECC (NMI_Handler, 2027-01-01): desky nahrané přes USB dřív
mají zavaděč bez něj. Aplikace ho dostane i po CAN, při chybě ECC v konfiguraci
nebo odkladišti ale restartuje dokola zavaděč, dokud se nenahraje přes USB.
