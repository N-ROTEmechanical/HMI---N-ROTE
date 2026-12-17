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
| NMT Start all | 0x000 | `01 00` | reTerminal po startu; `01 <id>` modulu, který hlásí pre-operational |
| SYNC | 0x080 | – | reTerminal každých 100 ms (fáze animací) |
| Heartbeat reTerminalu | 0x701 | `05` | každých 250 ms |
| Heartbeat modulu | 0x700+id | stav NMT | každých 250 ms; timeout 750 ms |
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

- **TPDO1 0x180+id**, při změně a každých 100 ms, 6 B:
  `[stav vstupů bit0–3, čítač náběžných hran IN1, IN2, IN3, IN4 (u8, rolující), drženo déle než práh bit0–3]`
  Čítače hran zajistí, že se ztracená zpráva neztratí stisk.
- **RPDO1 0x200+id**, 4 B: režim kontrolky L1..L4 — 0 vyp, 1 svítí, 2 bliká pomalu, 3 bliká rychle, 4 podle scény.
  Kontrolky svítí jen při OUTPUT_ARM (Operational + platný heartbeat uzlu 1 + přijaté RPDO).

## Dotyk – CAN-TOUCH

- **TPDO1 0x180+id**, při změně a každých 100 ms, 4 B:
  `[úhel u16 LE 0–359 (0xFFFF = bez dotyku), příznaky u8 (bit0 prstenec, bit1 střed, bit2 blokace vodou, bit3 chyba snímače), čítač kroků i8 rolující]`
- **RPDO1 0x200+id**: scéna prstence, stejně jako světlo.
- Dotyk nikdy nespouští pohyb sám – jen požadavek, který vyhodnotí PLC. Není bezpečnostní funkcí.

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
