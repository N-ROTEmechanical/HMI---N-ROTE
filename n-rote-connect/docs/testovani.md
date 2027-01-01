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

Začněte na 16 ms, potom 8, 4 a 2 ms, v klidu a při zátěži (`stress-ng --cpu 4`, `iperf3`, běžící HMI v prohlížeči). Zaznamenejte `status` z API a záznam z Wiresharku přes TAP nebo zrcadlený port switche. Cyklus je použitelný, když nedojde k výpadku a nejdelší interval je pod polovinou hlídací doby. Pokud nevyjde, zkuste v unitě `CPUSchedulingPolicy=fifo` a potom jádro PREEMPT_RT, vždy s novým měřením.

Wireshark: `pn_io` pro cyklická data, `pn_dcp` pro názvy a adresy, `_ws.expert` pro chyby.

### D. Zátěž 168 h

Zvolený cyklus, běžící HMI, každou minutu uložit `status`. Splněno bez výpadku spojení, bez restartu služby a bez růstu paměti.

### E. Před prodejem

GSD Checker a PROFINET Test Bundle od PI, zkouška zatížení sítě (v GSDML je deklarovaná třída I, zatím nepodložená), certifikace v laboratoři PI.
