# CAN protokol modulů N-ROTE (kontrakt reTerminal ↔ moduly)

Minimální CANopen (CiA 301). reTerminal (služba nrote-core) je master, uzel 1.
Firmware modulů (CAN-light, CAN-button, CAN-TOUCH) i nrote-core se řídí touto tabulkou.
Podrobný slovník objektů modulů je ve firmwaru (`fw/docs/object-dictionary.md`).

## Fyzická vrstva

- CAN 2.0A (11bit ID), 500 kbit/s, zakončení 120 Ω na obou koncích (jumper TERM na posledním modulu).
- Na reTerminalu DM rozhraní `can0`, zapíná ho služba `nrote-can` (bitrate z `machine.yaml`).

## Rozsahy node-ID

| ID | Typ |
|---|---|
| 1 | reTerminal (master) |
| 10–19 | majáky (CAN-light) |
| 20–39 | LED pásky (CAN-light) |
| 40–59 | tlačítkové moduly (CAN-button) |
| 60–79 | dotykové moduly (CAN-TOUCH) |
| 80–99 | rezerva |

## Provoz

| Zpráva | COB-ID | Data | Kdo, kdy |
|---|---|---|---|
| NMT Start all | 0x000 | `01 00` | reTerminal po startu; `01 <id>` modulu, který hlásí pre-operational (moduly po boot-upu přejdou do Operational samy) |
| SYNC | 0x080 | – | reTerminal každých 100 ms (fáze animací) |
| Heartbeat reTerminalu | 0x701 | `05` | každých 250 ms |
| Heartbeat modulu | 0x700+id | stav NMT | každých 250 ms; timeout 750 ms. Boot-up (`00`) = modul se restartoval, reTerminal mu hned znovu pošle scénu / kontrolky |
| EMCY | 0x080+id | errcode u16 LE, errreg u8, 5 B výrobce | modul při chybě |
| SDO | 0x600+id / 0x580+id | expedited (≤ 4 B) | konfigurace |
| LSS | 0x7E5 / 0x7E4 | CiA 305 | přidělení node-ID novým modulům |

Ztráta heartbeatu reTerminalu (750 ms): maják a pásek přejdou na záložní animaci, tlačítkový modul shodí OUTPUT_ARM (kontrolky zhasnou).

## Světlo – RPDO1 0x200+id (maják, pásek, prstenec touch), 4 B

`[scéna u8, jas 0–255 u8, příznaky u8 (bit0 = restart animace), rezerva]`

| Scéna | Význam | Scéna | Význam |
|---|---|---|---|
| 0 | vypnuto / stojí | 7 | TSTOP |
| 1 | připraven | 8 | TOTAL STOP |
| 2 | chod | 9 | najíždění do výchozí polohy |
| 3 | dojíždí cyklus | 10 | ruční režim |
| 4 | čeká na materiál (modrá) | 11 | bez komunikace |
| 5 | neblokační chyba (žlutá) | 12 | identifikace modulu (uvádění do provozu) |
| 6 | blokační chyba (červená) | | |

Které scéně odpovídá který stav PLC, určuje `lights.state_scene` v `machine.yaml`. Vzhled scén (barva, animace)
se do modulu nahrává přes SDO 0x2100+n a ukládá do flash.

## Tlačítka – CAN-button

- **TPDO1 0x180+id**, při změně a každých 100 ms (perioda v 0x2200:04), 6 B:
  `[stav vstupů bit0–3, čítač náběžných hran IN1, IN2, IN3, IN4 (u8, rolující), drženo déle než práh bit0–3]`
  Čítače hran zajistí, že se ztracená zpráva neztratí stisk.
- **RPDO1 0x200+id**, 4 B: režim kontrolky L1..L4 — 0 vyp, 1 svítí, 2 bliká pomalu, 3 bliká rychle, 4 dýchá.
  Kontrolky svítí jen při OUTPUT_ARM (Operational + platný heartbeat uzlu 1 + přijaté RPDO).

## Dotyk – CAN-TOUCH

- **TPDO1 0x180+id**, při změně a každých 100 ms, 5 B:
  `[úhel u16 LE 0–359 (0xFFFF = bez dotyku), příznaky u8 (bit0 prstenec, bit1 střed, bit2 blokace vodou, bit3 chyba snímače), čítač kroků i8 rolující, čítač ťuknutí na střed u8]`
- **RPDO1 0x200+id**: scéna prstence, stejně jako světlo.
- Dotyk nikdy nespouští pohyb sám – jen požadavek, který vyhodnotí PLC. Není bezpečnostní funkcí.

## Konfigurace přes SDO (expedited, ≤ 4 B)

Úplná tabulka je ve firmwaru (`fw/docs/object-dictionary.md`). nrote-core zapisuje z `machine.yaml`:

| Objekt | Obsah |
|---|---|
| 0x2000:01–06 | role světla u8 (0 maják, 1 pásek, 2 prstenec), počet pixelů u16, typ u8 (0 RGB, 1 RGBW), pořadí barev u16 (nibbly, 0x0123 = RGBW, 0x1023 = GRB, 0x3012 = WRGB na drátě – výchozí pro WS2814F, ověřeno na pásku McLED), strop jasu u8, scéna při ztrátě komunikace u8 |
| 0x2000:07 | maják: počet svítících pixelů odshora u8 (0 = všechny). Scéna i animace se kreslí jen do horních N pixelů, zbytek je zhasnutý. Výchozí z machine.yaml `lit_tiers` = polovina pater |
| 0x2100+n:01–05 | scéna n (0–15): barva1 u32 0xRRGGBBWW, barva2 u32, animace u8 (0 vyp, 1 svítí, 2 dýchá, 3 bliká, 4 běžící světlo, 5 střídání polovin), perioda ms u16, parametr u8 (střída % / šířka px) |
| 0x2200:01–04 | tlačítka: odrušení ms u8, práh držení ms u16, strop lamp % u8, perioda TPDO ms u16 |
| 0x2300:01–08 | touch: práh u16, kroků/otáčku u8, zvýraznění LED u8, LED proti směru u8, LED na 12 h u8, perioda TPDO u16, min. rozestup TPDO u16, max. ťuknutí ms u16 |
| 0x2F00:00 | identifikace: u16 počet sekund blikání (0 = zrušit) |
| 0x1010:01 | uložit do flash: 0x65766173 („save“); 0x1011:01 = 0x64616F6C („load“, obnoví výchozí) |

Jas se ve scéně neposílá – jde v RPDO1 (bajt 1), strop jasu je v 0x2000:05.

## Uvádění do provozu (servisní stránka `/service`)

1. **Přidělit adresy novým modulům** – LSS fastscan najde moduly bez adresy, podle typu (product v 0x1018) jim přidělí node-ID role z `machine.yaml`, která není online, jinak první volné ID v rozsahu typu, a uloží ho: LSS 0x11 node-ID, vždy i 0x13 bit timing (tabulka 0, index aktuální rychlosti, 500k = 2), 0x17 store, switch global waiting. 0x13 je povinné kvůli FW modulů do 576d019, který bez něj uložil 1 Mbit/s.
2. **Blikat** – modul bliká 10 s (0x2F00), technik ho najde ve stroji.
3. **Přeadresovat** – vyměněný modul do jiné role: přečte se jeho identita (0x1018 přes SDO), LSS switch selective, nové node-ID, store.
4. **Nahrát konfiguraci a scény** – zápis 0x2000, 0x2100+n, 0x2200/0x2300 a uložení 0x1010.
5. Sériová čísla (tlačítko Identita) se zapíší zpět do `machine.yaml` v gitu.

## Identita a adresace

- 0x1018: vendor 0x4E524F54 („NROT“), product 1 light / 2 button / 3 touch, revize = (FW major<<16)|minor, sériové číslo = CRC32 z 96bit UID.
- Nový modul startuje bez adresy (LSS nekonfigurovaný, node-ID 0xFF) a vysílá jen LSS odpovědi.
  Adresu přidělí reTerminal přes LSS (switch selective podle identity nebo fastscan) a modul ji uloží do flash.

## EMCY kódy

| Kód | Význam |
|---|---|
| 0x8120 | CAN error passive |
| 0x8140 | návrat z bus-off |
| 0x8130 | ztráta heartbeatu reTerminalu |
| 0x3100 | podpětí |
| 0x2300 | přetížení výstupu lampy |
| 0x5000 | chyba dotykového čipu |
| 0x6100 | chyba konfigurace |
