# Analýza PROFINET stacků

Stav k 1. 1. 2027. Údaje jsou ze zdrojových kódů a stránek uvedených na konci. Právní výklad licencí nechte před prodejem potvrdit.

## Rozhodnutí

1. **Prototyp a vývoj: go-profinet v0.35.2 (MIT).** Jediný z posuzovaných stacků, který je hotový jako IO Device, má dostupné celé zdrojové kódy a smí se bez poplatku použít v uzavřeném produktu.
2. **Před prodejem rozhodnout znovu**, podle zkoušky se skutečným S7-1200 a podle certifikace. Hlavním kandidátem na certifikovaný produkt je **PROFINET Community Stack**, který vyžaduje členství v PI.
3. Stack je proto oddělený: zná ho jen `internal/adapter`. Aplikace, lokální API, GSDML moduly i program v PLC zůstanou při výměně stejné.

## Porovnání

| | go-profinet | P-Net (RT-Labs) | PROFINET Community Stack | OpenPNIO |
|---|---|---|---|---|
| Jazyk | Go | C | C, část C++ | C |
| Licence | MIT | GPLv3, nebo komerční | PNO Community Source Code License | MIT |
| Zdrojové kódy | veřejné, úplné | veřejné, ale **bez portů a sestavení**, nejdou přeložit | jen pro členy PI po podpisu licence | veřejné |
| Cena | 0 | od 490 €/rok a 3 000 € vstupní poplatek, licence na kusy zvlášť | zdarma pro členy | 0 |
| IO Device | ano | ano | ano | **ne**, chybí navázání spojení i cyklická data |
| Třída | funkce CC-A, MRP, volitelně SNMP | CC-A, CC-B | CC-A, CC-B | – |
| Raspberry Pi 5 | překládá se pro ARM64 | Linux ano, port je v placené verzi | ukázka pro Pi 4 s Debianem 13 | Pi 1, jen DCP |
| Certifikace | žádná, autoři shodu netvrdí | RT-Labs uvádí splněný Test Bundle 2.46 | určen jako základ certifikovaných produktů | žádná |
| Vhodnost teď | **zvoleno** | placená alternativa | cíl pro certifikaci | nepoužitelné |

OpenPNIO v zadání nebylo, narazil jsem na něj při hledání. Jeho poznámky o importu GSDML do TIA V19 jsem využil při tvorbě našeho souboru.

### P-Net

Veřejný repozitář (v2.0.0, listopad 2026) je podle vlastního popisu „pro účely vyhodnocení“ a bez vrstev pro operační systém se nedá sestavit. Starší strom z roku 2023 sestavit jde, ale autoři go-profinet upozorňují, že předchází bezpečnostním opravám z verze 1.0.2. GPLv3 by navíc u dodávaného zařízení znamenala zveřejnit kód, který tvoří s P-Netem jeden celek. Licence sice výslovně říká, že použití přes IPC je běžné užití, ale tatáž licence u komerčního produktu doporučuje koupit licenci.

### PROFINET Community Stack

Licence dovoluje úpravy i prodej bez poplatků z kusů. Zakazuje spojení s copyleft kódem, který by vynutil zveřejnění stacku. Zdrojové kódy jsem neviděl, takže kvalitu ani přenos na Pi 5 nemohu posoudit. Ukázka běží na Pi 4, Pi 5 má jiný síťový řadič, ale stejnou architekturu ARM64 a stejné rozhraní Linuxu, takže přenos pokládám za pravděpodobný.

### go-profinet: rizika

- **Mladý projekt**, verze 0.x, vydání téměř denně, v podstatě jeden správce. Proto je verze pevně daná a zdrojové kódy jsou uložené u nás ve složce `vendor`.
- **Autoři netestovali proti živému PLC.** Testují proti P-Netu, pnio-rs, profinet-py a přehrávají zaznamenanou komunikaci S7-1500 (CPU 1515-2 PN). S7-1200 v záznamech není.
- Vznikl bez přístupu k neveřejným specifikacím PI. Odchylky od normy jsou možné.
- Go má automatickou správu paměti. Cyklická část podle autorů paměť nealokuje, u nás vyšly 2 ms na PC bez výpadku, Pi 5 se musí změřit.

## Komerční nasazení

| Krok | Podmínka | Cena |
|---|---|---|
| Vendor ID | žádost na certification@profibus.com | zdarma |
| Členství v PNO | dává přístup ke Community Stacku, testovacím nástrojům a slevě na certifikát | výrobce do 30 zaměstnanců 1 500 €/rok, 31–100 zaměstnanců 3 200 €/rok |
| Zkouška v laboratoři PI | u jednoduchého zařízení asi 3 dny | podle nabídky laboratoře |
| Certifikát | platí 3 roky | člen 1 800 €, nečlen 6 000 € |

- PI označuje certifikaci za povinnou pro každý výrobek prodávaný jako PROFINET, vlastní prohlášení nestačí. Zda to platí i pro panel, který dodáváte jen jako součást vlastního stroje, doporučuji ověřit přímo u PI.
- Pro firmu do 30 zaměstnanců se členství vyplatí už prvním certifikátem: rozdíl v ceně certifikátu je 4 200 €.
- Certifikuje se výrobek i s konektorem a kabeláží podle směrnice PI. Týká se to tedy i volby desky.
- GSDML musí projít nástrojem PI GSD Checker. Náš soubor prošel jen kontrolou proti schématu V2.35.
- **Současné Vendor ID 0xF000 nesmí k zákazníkovi.** go-profinet ho používá jako ukázkové. Mění se na jednom místě, v `internal/catalog/catalog.go`.

## Licence závislostí

| Součást | Licence | V dodávce |
|---|---|---|
| go-profinet v0.35.2 | MIT | ano, text v `licenses/` |
| Go 1.26+ (běhové prostředí a standardní knihovna) | BSD-3-Clause | ano, text v `licenses/` |
| Python SDK | bez závislostí mimo standardní knihovnu | ano |
| iproute2 (příkaz `ip`) | GPL-2.0, samostatný program systému | ne, je součástí Debianu |
| profinet-py, Wireshark | GPL | ne, jen při zkouškách |

## Hardware

- **Pi 5, CM4, CM5:** tatáž binárka ARM64. Současný reTerminal DM má CM4, ne Pi 5; adaptér na tom nezávisí.
- **EDATec, Revolution Pi:** jde o stejné moduly Raspberry Pi. Ověřit je potřeba, kterým řadičem je vyveden Ethernet; USB adaptér pro PROFINET nedoporučuji.
- **PREEMPT_RT:** od jádra 6.12 je součástí hlavního Linuxu, pro Pi 5 se ale podle nalezených návodů jádro překládá ručně. Zkracuje hlavně nejdelší zpoždění, ne průměr. Nejdříve změřte běžné jádro; u 8 ms s hlídáním 24 ms nemusí být potřeba.

## Zdroje

- [PROFINET Community Stack](https://www.profinet.com/profinet-explained/community-stack), [diskuse k licenci](https://forum.profinet.com/viewtopic.php?p=1922)
- [P-Net: zdrojový kód](https://github.com/rtlabs-com/p-net), [produkt a cena](https://rt-labs.com/product/p-net/), [licenční model](https://rt-labs.com/licensing-and-pricing-model/)
- [go-profinet](https://github.com/otfabric/go-profinet), [OpenPNIO](https://github.com/DDex89/OpenPNIO)
- [Vendor ID](https://www.profibus.com/products/ident-numbers), [PROFINET FAQ](https://www.profinet.com/community/faq), [certifikace](https://profinet.com/profinet-explained/certification), [ceny a postup, PI North America](https://us.profinet.com/products/development/), [členské příspěvky PNO](https://www.profibus.de/aboutus/die-profibus-nutzerorganisation-pno/mitgliedschaft/pno-membership-application)
- [reTerminal DM s CM4](https://www.cnx-software.com/2023/06/07/reterminal-dm-a-raspberry-pi-cm4-powered-10-1-inch-hmi-controller/), [Linux 6.12](https://itsfoss.com/news/linux-kernel-6-12/), [PREEMPT_RT na Pi 5](https://forum.linuxcnc.org/9-installing-linuxcnc/54969-rpi-5-with-6-12-preempt-rt-using-posix-non-realtime?start=10)
