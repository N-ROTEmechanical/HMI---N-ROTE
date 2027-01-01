# CAN protokol modulů N-ROTE (FW 0.1)

CANopen CiA 301 v minimálním rozsahu + LSS (CiA 305). Klasický CAN 2.0A, **500 kbit/s**, 11bitová ID. Shodné s kontraktem služby `nrote-core` na reTerminalu (node 1).

## Rámce

| COB-ID | Směr | Obsah |
|---|---|---|
| `0x000` | reTerminal → vše | NMT `[cs, node]`: 01 start, 02 stop, 80 pre-op, 81 reset uzlu, 82 reset komunikace |
| `0x080` | reTerminal → vše | SYNC, 0 B, každých 100 ms. Drží animace všech modulů ve fázi. |
| `0x080+id` | modul | EMCY, 8 B: `[kód u16 LE, error register, 5 B výrobce]` |
| `0x180+id` | modul | TPDO1 (viz typy níže) |
| `0x200+id` | reTerminal → modul | RPDO1 (viz typy níže) |
| `0x580+id` / `0x600+id` | | SDO odpověď / požadavek (jen expedited, ≤ 4 B) |
| `0x700+id` | modul | heartbeat 250 ms, po startu boot-up `[00]` |
| `0x701` | reTerminal | heartbeat mastera, moduly hlídají timeout 750 ms |
| `0x7E5` / `0x7E4` | | LSS master → modul / modul → master |

Modul po boot-upu sám přejde do Operational (samostatný start). Výstupy ale odjistí až s platným heartbeatem reTerminalu. NMT start od reTerminalu je neškodný a doporučený.

Komunikace je „OK“, jen když platí současně: Operational, heartbeat `0x701` mladší než 750 ms a modul není v bus-off. Při ztrátě:

- maják, pásek a prstenec touch přehrají scénu `lost_scene` (výchozí 11, fialové stoupající světlo),
- tlačítkový modul shodí `OUTPUT_ARM`, kontrolky zhasnou a znovu se rozsvítí až po novém RPDO1,
- modul pošle EMCY `0x8130`, po návratu EMCY `0x0000`.

## Adresy (node-ID)

| Rozsah | Typ |
|---|---|
| 1 | reTerminal (master) |
| 10–19 | majáky |
| 20–39 | LED pásky |
| 40–59 | tlačítkové moduly |
| 60–79 | touch moduly |

Nový modul nemá adresu (0xFF), mlčí a odpovídá jen na LSS. Identita LSS = objekt 0x1018:

| | Hodnota |
|---|---|
| vendor | `0x4E524F54` („NROT“) |
| product | 1 light, 2 button, 3 touch |
| revision | `(FW major << 16) \| minor`, nyní `0x00000001` |
| serial | CRC32 z 96bitového UID čipu |

Podporované LSS příkazy: switch global (0x04), switch selective (0x40–0x43 → 0x44), configure node-ID (0x11), configure bit timing (0x13, tabulka CiA: 0 = 1M, 2 = 500k, 3 = 250k, 4 = 125k), activate bit timing (0x15), store (0x17), inquire vendor/product/revision/serial/node-ID (0x5A–0x5E), fastscan (0x51 → 0x4F, jen moduly bez adresy). Nové node-ID platí po switch global → waiting (reset komunikace).

## Typy modulů

### CAN-light (maják i pásek) a prstenec CAN-TOUCH

RPDO1, 4 B: `[scéna, jas 0–255, příznaky, rezerva]`, příznak bit0 = restart animace. Stejná scéna poslaná znovu animaci nerestartuje. Změna scény začne na nejbližším SYNC, takže všechny moduly blikají ve fázi.

| Scéna | Význam | Výchozí vzhled |
|---|---|---|
| 0 | vypnuto | — |
| 1 | připraven | zelená dýchá 3 s |
| 2 | chod | zelená svítí |
| 3 | dojíždí cyklus | zelená bliká 1 s, 50 % |
| 4 | došel materiál | modrá dýchá 2 s |
| 5 | varování | žlutá svítí |
| 6 | porucha | červená bliká 0,8 s |
| 7 | TSTOP | červená svítí |
| 8 | nouzový stop | červená bliká rychle 0,3 s |
| 9 | výchozí poloha | bílé běžící světlo 3 px |
| 10 | ruční režim | bílá svítí |
| 11 | bez komunikace | fialové světlo s dozvukem stoupá po 9 patrech (1,2 s), pozadí slabě fialové. Běží přes celý maják bez ohledu na 2000:07 a i na prázdném modulu bez adresy. |
| 12 | identifikace | bílá bliká rychle (4 Hz) |
| 13–15 | volné | tyrkysová, bílá RGB, červeno-modré střídání |

### CAN-button

- TPDO1, 6 B, při změně a každých 100 ms: `[stav IN1–4 bit0–3, čítač stisků IN1, IN2, IN3, IN4, držení bit0–3]`. Čítače rolují 0–255, stisk = nová náběžná hrana po odrušení 20 ms. Tlačítko držené už při zapnutí se nepočítá jako stisk ani jako držení.
- RPDO1, 4 B: režim kontrolky L1–L4: 0 vyp, 1 svítí, 2 bliká 1 Hz, 3 bliká 4 Hz, 4 dýchá.
- Místní reakce (2200:05–08 pro IN1–4, ukládá se): 0 kontrolku řídí RPDO1, 1 tlačítko (kontrolka svítí po dobu stisku, jinak RPDO1), 2 vypínač (stisk přepne, zapnuto = kontrolka svítí, vypnuto = RPDO1). Reaguje přímo v modulu.
- TPDO2 (0x280+id), 2 B, při změně a každých 100 ms: `[stav vypínačů bit0–3, které vstupy jsou vypínače bit0–3]`.
- RPDO2 (0x300+id), 2 B: `[maska bit0–3, hodnoty bit0–3]` nastaví vypínače v masce (ostatní režimy ignoruje).
- Po zapnutí jsou vypínače vypnuté. Výpadek komunikace (2200:09): 0 = vypnout a stisky ignorovat do obnovení (výchozí), 1 = držet stav a přepínat dál. Místní kontrolky (stisk, vypínač) svítí i bez komunikace, kontrolky z RPDO1 zhasnou.
- TPS4H160 nemá zapojené diagnostické výstupy ST, proto FW přetížení kontrolky nehlásí.

### CAN-TOUCH

- TPDO1, 5 B, při změně (nejvýš 25×/s) a každých 100 ms: `[úhel u16 LE 0–359 nebo 0xFFFF, příznaky, kroky i8, ťuknutí u8]`.
- Příznaky: bit0 prst na segmentech, bit1 prst na středu, bit2 blokace vodou / GUARD (čeká na 0,5 s klidu), bit3 chyba snímače.
- Kroky: kumulativní čítač, výchozí 24 kroků na otáčku. První dotyk je výchozí poloha, kroky se nepřičítají.
- Ťuknutí: krátký dotyk středu (≤ 400 ms) bez otáčení. Po otáčení se ťuknutí potlačí do uvolnění.

## Objektový slovník (SDO)

Hodnoty se mění v RAM a platí hned. Trvale se uloží zápisem `0x65766173` („save“) do 0x1010:01. `0x64616F6C` („load“) do 0x1011:01 obnoví výchozí hodnoty (adresa a rychlost zůstanou).

| Index:sub | Typ | Přístup | Význam |
|---|---|---|---|
| 1000:00 | u32 | ro | device type (0) |
| 1001:00 | u8 | ro | error register |
| 1010:01 | u32 | rw | uložit konfiguraci |
| 1011:01 | u32 | rw | výchozí konfigurace |
| 1016:01 | u32 | rw | heartbeat konzument `(node << 16) \| ms`, výchozí `0x000102EE`; uzel 1–127, timeout 200–10000 ms (vypnout nejde) |
| 1017:00 | u16 | rw | heartbeat producent ms (250), 50–10000 |
| 1018:01–04 | u32 | ro | identita (viz výše) |
| 1F51:01 | u8 | rw | 1 = běží aplikace; zápis 0 = přejít do zavaděče (viz [can-update.md](can-update.md)) |
| 1F56:01 | u32 | ro | CRC běžícího FW |
| 2000:01 | u8 | rw | role: 0 maják, 1 pásek, 2 prstenec |
| 2000:02 | u16 | rw | počet pixelů 1–150 |
| 2000:03 | u8 | rw | typ: 0 RGB, 1 RGBW |
| 2000:04 | u16 | rw | pořadí barev na drátě, 4 nibbly od nejvyššího, 0=R 1=G 2=B 3=W (`0x3012` WRGB = WS2814F výchozí, `0x0123` RGBW, `0x1023` GRB) |
| 2000:05 | u8 | rw | strop jasu 0–255 (proud pásku) |
| 2000:06 | u8 | rw | scéna při ztrátě komunikace |
| 2000:07 | u8 | rw | maják: počet svítících pixelů odshora, 0 = všechny (výchozí). Scéna i animace se kreslí jen do horních N pixelů (nejvyšší index = horní patro), zbytek zhasnutý. Pásek a prstenec ho ignorují. |
| 2001:01–07 | | ro | diagnostika: provoz s, TEC, REC, počet bus-off, přetečení RX fronty, verze FW, číslo sestavení |
| 2002:xx | | ro | živý stav aplikace (light: scéna, jas; button: vstupy, režimy lamp, ARM; touch: úhel, příznaky, stav čipu, chyby I2C, surové čítače segmentů 5–12) |
| 2100+n:01 | u32 | rw | scéna n (0–31): barva 1 `0xRRGGBBWW` |
| 2100+n:02 | u32 | rw | scéna n: barva 2 (pozadí / druhá barva) |
| 2100+n:03 | u8 | rw | animace: 0 vyp, 1 svítí, 2 dýchá, 3 bliká, 4 běžící světlo, 5 střídání polovin, 6 stoupající vlna opakovaná po param px, 7 přehlídka (bez komunikace), 10 efekt z editoru (popis v :10–:15) |
| 2100+n:04 | u16 | rw | perioda ms (50–60000) |
| 2100+n:05 | u8 | rw | parametr: střída % u blikání, šířka px u běžícího světla, opakování u vlny |
| 2100+n:06 | u8 | wo | 1 = vrátit scénu n (i popis efektu) na výchozí, v RAM |
| 2100+n:10–15 | u32 | rw | popis efektu z editoru, 24 B little endian ve 6 slovech (`fx_t` v core/fx.h: typ, směr, šířka, plynulost %, jas %, podklad %, počet barev, rezerva, perioda ms, uses, barva[3]). Zápis :15 převezme celý popis najednou a nastaví :03 = 10. Výpočet `fx_render` je společný s panelem. |
| 2400:01 | u8 | rw | editor: náhled scény 0–31 přes vše kromě identifikace, 0xFF = konec |
| 2400:02 | u16 | rw | limit náhledu v s od posledního zápisu :01 (výchozí 120, 0 = bez limitu) |
| 2400:03 | u8 | wo | 1 = zahodit neuložené změny (načíst z flash, adresa a rychlost zůstanou) |
| 2400:04 | u8 | ro | 1 = neuložené změny konfigurace |
| 2400:05 | u32 | rw | maska scén 0–31 střídaných bez komunikace (0 = platí 2000:06) |
| 2400:06 | u16 | rw | doba jednoho efektu při střídání ms (500–60000, výchozí 6000), prolnutí 1,5 s |

Scény: 0 vyp, 1–10 stavy stroje, 11 bez komunikace, 12 identifikace, 13–31 volné pro vlastní efekty (13–15 jen ukázky). Zápisy SDO mění jen RAM; do flash se zapisuje až 1010:01 "save" (náhled flash neopotřebovává).
| 2200:01–04 | | rw | button: odrušení ms, práh držení ms, strop jasu lamp %, perioda TPDO ms |
| 2200:05–08 | u8 | rw | button: režim IN1–4: 0 dálkově, 1 tlačítko, 2 vypínač |
| 2200:09 | u8 | rw | button: vypínače při výpadku komunikace 0 vypnout (výchozí), 1 držet |
| 2210:01 | u8 | rw | button: stav vypínačů bit0–3 (jen RAM) |
| 2300:01–08 | | rw | touch: práh dotyku, kroků na otáčku, zvýraznění LED pod prstem, LED proti směru hodin, index LED na 12 h, perioda TPDO, min. rozestup TPDO, max. délka ťuknutí |
| 2F00:00 | u16 | wo | identifikace: modul N sekund bliká scénou 12 (tlačítka blikají kontrolkami) |

## EMCY kódy

| Kód | Význam |
|---|---|
| 0x0000 | chyba odezněla |
| 0x5000 | chyba dotykového čipu (bajt 3: 1 konfigurace, 2 čtení) |
| 0x8120 | CAN error passive |
| 0x8130 | ztráta heartbeatu reTerminalu |
| 0x8140 | návrat z bus-off |
