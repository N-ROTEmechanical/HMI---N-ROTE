# Architektura

```
PLC ── PROFINET RT ── nrote-profinet ── Unix socket ── aplikace (HMI terminálu, Python, později web)
                       stack │ obraz procesu
```

Adaptér je samostatný proces. Pád nebo zpomalení aplikace či webu cyklickou výměnu nezastaví, PLC jen uvidí neplatná data. Pomalý klient přeskočí mezistavy, nezdržuje ostatní.

Navazuje na stávající software terminálu takto: `nrote-core` dnes čte a zapisuje DB NR_HMI přes S7 PUT/GET. To zůstává beze změny. Ve fázi 5 dostane `nrote-core` druhý adaptér PLC, který použije lokální API místo S7. Kolečko RobStride zůstane na sběrnici CAN desky ESP, připojené přes USB.

## Moduly

Zařízení má 16 slotů, v každém může být libovolný modul. Směr je z pohledu PLC.

| Název | Data | ModuleIdent |
|---|---|---|
| `STATUS` | 8 B vstup, plní adaptér | 0x3001 |
| `DI_8`, `DI_16`, `DI_32` | 1, 2, 4 B vstup po bitech | 0x1101, 0x1102, 0x1104 |
| `DO_8`, `DO_16`, `DO_32` | 1, 2, 4 B výstup po bitech | 0x1201, 0x1202, 0x1204 |
| `IN_8B` až `IN_128B` | 8, 16, 32, 64, 128 B vstup | 0x2108 až 0x2180 |
| `OUT_8B` až `OUT_128B` | 8, 16, 32, 64, 128 B výstup | 0x2208 až 0x2280 |

Každý modul má jeden submodul v subslotu 1 s identem modulu + 0x10000. Nejvíce 1440 B v každém směru včetně stavových bytů. Čísla jsou ve formátu big-endian jako v PLC. Model zařízení i GSDML vznikají ze stejné tabulky a test hlídá, že si odpovídají.

Sestava v TIA Portalu musí odpovídat souboru `profinet.json`. Když neodpovídá, adaptér napíše konkrétní rozdíl, například „slot 2: PLC expects IN_16B, configured is IN_32B“.

### Modul STATUS, verze 1

| Byte | Typ | Význam |
|---|---|---|
| 0 | USInt | verze rozhraní, 1; 0 znamená nedostupné zařízení |
| 1 | bity | 0 všechna vstupní data čerstvá, 1 aplikace připojena, 2 zařízení vidí PLC v RUN |
| 2–3 | UInt | čítač života, +1 za 100 ms |
| 4–5 | UInt | 0 v pořádku, 1 žádná aplikace, 2 aplikace přestala zapisovat |
| 6–7 | UInt | rezerva |

## Kdy jsou data platná

| Situace | PLC dostane | Aplikace dostane |
|---|---|---|
| Aplikace nezapsala déle než `app_timeout_ms` | nuly, IOPS „bad“, STATUS 2 | – |
| Aplikace skončila | totéž ihned, STATUS 1 | – |
| Adaptér skončil, kabel odpojen | výpadek zařízení | `connected` = false, výstupy neplatné |
| PLC v STOP | – | `run` = false, výstupy neplatné |

Neplatné výstupy jsou nulové, nebo při `output_on_loss: "hold"` drží poslední hodnotu. Příznak `valid` je v obou případech false.

Hlídání aplikace (výchozích 500 ms) a hlídání PROFINET (v TIA výchozí 3 cykly) jsou provozní funkce, **ne bezpečnostní**.

## Starý povel se nezopakuje

Chrání tři nezávislé vrstvy:

1. **Relace.** Každá změna spojení s PLC a každé přepnutí PLC mezi RUN a STOP zvýší číslo relace. Zápis se starým číslem adaptér odmítne (`stale_session`) a aplikace musí rozdělané povely zahodit. Data zapsaná před navázáním spojení se do PLC nedostanou.
2. **Python SDK** si novou relaci nepřevezme potichu, `write()` vyvolá výjimku `SessionChanged`.
3. **Blok v PLC** bere povel jako změnu pořadového čísla. První telegram po výpadku číslo jen převezme a povel neprovede (`AckResult = -1`).

Trvalé signály, například držené tlačítko, posílejte jako stav, jednorázové povely vždy pořadovým číslem.

## Co v této verzi není

Webové rozhraní a REST, kanálové diagnostické alarmy, podepisované aktualizace, profil terminálu a další protokoly. Patří do fází 3 až 6.
