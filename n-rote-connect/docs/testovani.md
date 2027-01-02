# Testování

## Co je ověřeno (1. 1. 2027)

Vše běželo na **virtuálním PC x86-64 se 4 jádry**, běžným jádrem 6.18 a virtuálním Ethernetem (veth). Služba neběžela jako root. Žádný výsledek neplatí pro Raspberry Pi ani pro Siemens.

| Zkouška | Protistrana | Výsledek |
|---|---|---|
| Nalezení, přidělení názvu a IP, 32 B oběma směry | naše simulované PLC, **stejná knihovna** | prošlo |
| Načtení našeho GSDML, navázání, příjem 40 B a odesílání 32 B po 8 ms, 8 s | profinet-py 0.6.8, **nezávislý kód** | prošlo, 0 chybějících |
| Čtení I&M0 | profinet-py | prošlo |
| 2 421 rámců dekódovaných ve Wiresharku (tshark) | nezávislý dekodér | bez chyb a varování |
| GSDML proti schématu V2.35 | validátor v go-profinet | bez nálezu |
| Výpadek kabelu, pád služby, STOP PLC, zastavená aplikace, druhé PLC | simulované PLC | prošlo |
| Povel stisknutý během výpadku | simulované PLC | neprovedl se |
| Binárka ARM64 a Python SDK | emulace QEMU | prošlo |

Při zkoušce výpadku se našla chyba: po vypnutí síťového rozhraní se zařízení už neozvalo. Je opravená a má test.

### Testovací sada pro panel, verze 0.3.1

Virtuální Ubuntu 24.04 (x86-64, plně emulovaný procesor), skutečný systemd a NetworkManager, simulovaná Wi-Fi karta (`mac80211_hwsim`), simulované PLC na druhém síťovém portu.

| Zkouška | Výsledek |
|---|---|
| Instalace jedním souborem, aktualizace, návrat k předchozí verzi, odinstalace | prošlo |
| Spuštění přes SSH po kabelu, který má převzít PROFINET | připraví Wi-Fi a zastaví se |
| Vlastní Wi-Fi: přihlášení druhé karty vypsaným heslem, přidělení adresy | prošlo |
| Restart systému: Wi-Fi, stránka, služba i název zařízení | obnoví se samo |
| Přidělení názvu a adresy, 12 s výměny po 16 ms, povel ze stránky | 0 výpadků, povel proveden jednou |
| PROFINET RPC (UDP 34964) | naslouchá jen na kabelovém portu |
| Přechod z vlastní Wi-Fi do sítě PLC a zpět | systém ho nepovolí, s vypnutou ochranou by prošel |
| Záznam událostí po restartu panelu | zůstane |
| Povel z doby, kdy bylo PLC ve STOP, po přepnutí do RUN | odmítnut (simulované PLC) |
| Binárky pro 64bitový i 32bitový systém | spustí se v emulaci |

Zkouška odhalila, že síťová karta s hardwarovým filtrem VLAN zahodí všechna cyklická data, protože PROFINET používá značku s VLAN 0. Název a adresa přitom přiřadit jdou, spojení ale nevznikne. Instalace proto zavádí modul jádra `8021q`, který VLAN 0 povolí.

Starší systém s `dhcpcd` místo NetworkManageru a skutečná Wi-Fi reTerminalu vyzkoušené nejsou.

### Raspberry Pi 5, 2. 1. 2027

Pi 5 Rev 1.1, Raspberry Pi OS 13 (trixie) 64bit, jádro 6.18.65, sada 0.3.1 s opraveným výběrem balíčku. PLC bylo simulované uvnitř Pi na virtuálním Ethernetu: kabelový port, TIA a skutečné PLC ověřené nejsou. Každé měření 20 s, hlídání 3 cykly, bez výpadku.

| Cyklus | Nejdelší interval v klidu |
|---|---|
| 16 ms | 16,8 ms |
| 8 ms | 8,9 ms |
| 4 ms | 4,9 ms |
| 2 ms | 2,5 ms |

Po výpadku linky na 5 s se spojení obnovilo za 0,5 s, po pádu služby za 0,3 s. Po restartu Pi naběhlo vše samo.

Zkouška odhalila, že sada 0.3.1 na 64bitovém systému nainstalovala 32bitovou verzi, kterou ochrana služby ukončila. Od 0.3.2 rozhoduje druh systému a v CI je na to test.

### Raspberry Pi 5 při zátěži, sada 0.3.2

Stejné Pi i zapojení. Procesor vytěžovalo 8 smyček, kopírování paměti a zápis na SSD. Interval v ms, hlídání 3 cykly, vždy bez výpadku spojení.

Hodinové měření, služba s prioritou reálného času (`SCHED_FIFO` 40, simulátor 50):

| Cyklus | Medián / P95 / P99 | Nejdelší | Mez (polovina hlídací doby) | Oběh medián / P99 / max |
|---|---|---|---|---|
| 16 ms | 16,08 / 16,27 / 16,80 | 17,06 | 24 | 32,0 / 32,8 / 48,9 |
| 8 ms | 8,06 / 8,22 / 8,80 | 9,06 | 12 | 16,0 / 16,9 / 32,5 |

V obou bylo provedeno 7 180 povelů ze 7 180 a nevynechal se žádný cyklus. Nejvyšší teplota byla 67,5 °C, bez omezení výkonu. Služba zabrala asi 2 % celého Pi a 14,5 MB paměti, testovací stránka 0,6 % a 13 MB.

Proč má služba přednost, ukázalo měření po 2 minutách:

| Služba | Simulátor | 16 ms P99 / max | 8 ms P99 / max |
|---|---|---|---|
| `Nice=-10` (do 0.3.1) | bez přednosti | 18,74 / 33,88 | 10,73 / 16,02 |
| `Nice=-10` (do 0.3.1) | `SCHED_FIFO` 50 | 18,02 / 23,06 | 9,04 / 13,38 |
| `SCHED_FIFO` 40 (od 0.3.2) | `SCHED_FIFO` 50 | 16,60 / 17,04 | 8,90 / 9,01 |

Při téže zátěži se linka 10× na 1 s přerušila a služba byla 10× násilně ukončena. Spojení se obnovilo ve všech 20 případech. Aktualizace z 0.3.1 na 0.3.2 prošla. Měřila ručně spuštěná kopie adaptéru se stejnou prioritou, jakou má služba.

Neměřeno: kabelový port, skutečné PLC, TIA Portal, 4 a 2 ms při zátěži, 168 hodin.

### Časy na virtuálním PC

Hlídání 3 cykly jako v TIA, 8 až 10 s na měření, Python aplikace s periodou 2 ms. Hodnoty jsou v milisekundách.

| Cyklus | Interval medián / P95 / P99 / max | Oběh PLC–aplikace–PLC medián / P95 / P99 / max | Výpadky |
|---|---|---|---|
| 16 | 16,05 / 16,32 / 16,38 / 16,40 | 32,1 / 32,5 / 32,6 / 33,0 | 0 |
| 8 | 7,94 / 8,34 / 8,37 / 8,98 | 16,1 / 16,6 / 16,8 / 17,0 | 0 |
| 8, CPU vytíženo 8 procesy | 8,14 / 10,82 / 11,43 / 18,91 | 15,9 / 18,3 / 23,9 / 24,8 | 0 |
| 4 | 4,21 / 4,27 / 4,30 / 4,37 | 7,6 / 11,5 / 11,6 / 11,6 | 0 |
| 2 | 2,14 / 2,19 / 2,20 / 2,31 | 4,3 / 7,5 / 7,5 / 7,6 | 0 |

Interval je na straně simulovaného PLC. Při vytížení byl nejdelší interval 18,9 ms z povolených 24 ms, rezerva je tedy malá. Obnovení po návratu linky trvalo 0,4 až 0,6 s, po pádu a novém spuštění služby 0,2 s. Služba zabírala 17 MB RAM.

Opakování na vlastním stroji, například mezi dvěma Raspberry Pi:

```sh
sudo nrote-plcsim -i eth0 -name panel-1 -ip 192.168.0.20/24 -cycle 8 -t 60s
```

## Co jde ověřit bez TIA Portalu

Skutečné PLC připojené do stejné sítě jde bez TIA jen přečíst, PROFINET v něm bez TIA nastavit nejde. `nrote-scan` vypíše zařízení na kabelu a přečte objednací číslo, sériové číslo a firmware. Do zařízení nic nezapisuje. S `-read` dostane port na dobu čtení dočasnou adresu v síti PLC.

```sh
sudo nrote-scan -i eth0 -read
```

Ověřeno proti vlastnímu zařízení na virtuálním kabelu, se skutečným S7-1200 zatím ne. Kabelový port, kabel a switch prověří `nrote-plcsim` na druhém počítači. Používá stejnou knihovnu jako zařízení, proto nenahrazuje zkoušku se Siemens PLC. Přeloží se i pro Windows (potřebuje Npcap) a macOS, tam ale zatím nebyl spuštěn.

## Plán zkoušek na hardwaru

První zkoušku se stránkou přes Wi-Fi popisuje [reterminal-zkouska.md](reterminal-zkouska.md). Zde je úplný plán.

Ke každé zkoušce zapište typ a firmware PLC, verzi TIA, desku, jádro (`uname -a`) a verzi adaptéru.

### A. Zprovoznění, asi půl dne

| # | Zkouška | Splněno, když |
|---|---|---|
| A1 | Import GSDML do TIA | bez chyby |
| A2 | Nalezení, název, IP | zařízení odpovídá, po restartu Pi název zůstane |
| A3 | Spojení se S7-1200 | bez chyby na PLC |
| A4 | 32 B oběma směry | `ValueReal` = 21.5, všechny byty `Data` 0 až 11 |
| A5 | Povel 1 a 2 | právě jeden impuls na stisk |
| A6 | Záměna modulu ve slotu 2 | PLC hlásí chybný modul, log popíše rozdíl |

### B. Poruchy, každou opakujte 10×

Před každou zkouškou nechte v aplikaci rozdělaný povel 1. `StartPulse` nikdy nesmí přijít po obnovení.

| # | Zkouška | Splněno, když |
|---|---|---|
| B1 | Odpojení kabelu na 1 s, 10 s, 5 min | PLC i aplikace poznají výpadek, spojení se obnoví samo |
| B2 | Restart Pi; vypnutí napájení | totéž |
| B3 | Restart PLC; přepnutí STOP/RUN | výstupy neplatné, pak obnova |
| B4 | `systemctl kill -s KILL nrote-profinet` | služba se spustí sama, obnova |
| B5 | Ukončení aplikace | `IfVersion` = 0, `ErrorCode` = 1 |
| B6 | Zastavení aplikace (`kill -STOP`) | `ErrorCode` = 2 do 0,5 s |

### C. Časy, každý cyklus nejméně 1 h

Začněte na 8 ms, potom 4 a 2 ms, v klidu a při zátěži (`stress-ng --cpu 4`, `iperf3`, běžící HMI v prohlížeči). Zaznamenejte `status` z API a záznam z Wiresharku přes TAP nebo zrcadlený port switche. Cyklus je použitelný, když nedojde k výpadku a nejdelší interval je pod polovinou hlídací doby. Pokud nevyjde, přejděte na delší cyklus nebo zkuste jádro PREEMPT_RT, vždy s novým měřením.

Wireshark: `pn_io` pro cyklická data, `pn_dcp` pro názvy a adresy, `_ws.expert` pro chyby.

### D. Zátěž 168 h

Zvolený cyklus, běžící HMI, každou minutu uložit `status`. Splněno bez výpadku spojení, bez restartu služby a bez růstu paměti.

### E. Před prodejem

GSD Checker a PROFINET Test Bundle od PI, zkouška zatížení sítě (v GSDML je deklarovaná třída I, zatím nepodložená), certifikace v laboratoři PI.
