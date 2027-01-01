# reTerminal – služba nrote-core

Software pro reTerminal DM (Raspberry Pi CM4) u strojů N-ROTE. Jedna služba `nrote-core` spojuje:

```
            ┌──────────── reTerminal DM ─────────────┐
 PLC S7-1200 ◄─ S7 PUT/GET, DB NR_HMI ─► nrote-core ◄─ WebSocket ─► grafika (index.html, Chromium kiosk)
                                         │     │
              CAN moduly ◄─ can0, CANopen┘     └─ USB, NRP v1 ─► Waveshare ESP32-S3 (tlačítka, kolečko)
   (maják, LED pásek, tlačítka, touch)
```

- **PLC** – jediný mozek stroje. nrote-core čte stav (oblast `Plc`) a zapisuje příkazy, uživatele, recepturu a vstupy (oblast `Hmi`) v DB `NR_HMI`. Příkazy jdou s potvrzením (CmdSeq → CmdAckSeq). Bezpečnost řeší bezpečnostní karta PLC; TOTAL STOP grafika jen zobrazuje.
- **CAN moduly** – nrote-core posílá heartbeat a SYNC, podle stavu PLC vybírá světelnou scénu pro majáky, pásky a prstenec touch a režimy kontrolek tlačítkových modulů. Stisky tlačítek převádí na příkazy do PLC nebo na bity `Hmi.Input[]`. Kontrakt: [docs/can-protocol.md](../docs/can-protocol.md).
- **Panel ESP** – START/STOP/KVITACE/TSTOP z panelu jdou rovnou do PLC (fungují i když grafika neběží). F1–F4 a kolečko obsluhuje grafika podle obrazovky. Protokol NRP v1 (`nrote_core/nrote_panel.py`, kopie z FW panelu). Pro grafiku zůstává i rozhraní dřívějšího mostu `panel_bridge.py` (`/api/events`, `/api/cmd`), který tím nahrazuje.
- **RFID čtečka** – USB čtečka se hlásí jako klávesnice. nrote-core ji čte přímo z `/dev/input` a zabere exkluzivně, takže číslo karty nikdy nenapíše do prohlížeče. Přiložení karty přihlásí uživatele (zapíše `Hmi.UserId/UserLevel` do PLC), stejná karta odhlásí. Číslo karty se porovná ve všech běžných tvarech (hex, desítkově, opačné pořadí bajtů, spodní 3 bajty u 125kHz čteček). Uživatele a karty spravuje obrazovka Uživatelé a práva (Přiřadit kartu čeká na skutečnou kartu); ukládají se do `/var/lib/nrote/users.json`.
- **Grafika** – `index.html` z kořene repozitáře. Bez nrote-core dál funguje jako samostatný náhled se simulací. Když ji servíruje nrote-core, připojí se `nrote-live.js`: stav, krok, kusy a hlášení bere z PLC a ovládání posílá do PLC.

## Konfigurace stroje

Vše o konkrétním stroji je v jednom souboru `machines/<typ>/machine.yaml` (pohony, alarmy, kroky cyklu, CAN moduly a jejich vstupy/kontrolky, mapování stavů na světelné scény, PLC). Z něj se:

- řídí nrote-core za běhu,
- generuje SCL pro TIA Portal: `python -m nrote_core gen-plc machines/JS-240/machine.yaml` → `plc/generated/JS-240/` (UDT, DB, FB `NR_HmiInterface`, README s adresami a postupem importu).

DB nese `IfVersion` a `LayoutHash`. Když rozložení DB v PLC nesedí s `machine.yaml`, nrote-core s PLC nekomunikuje a na servisní stránce řekne proč. Po změně velikostí polí v `interface`, pohonů nebo jejich čidel je proto nutné SCL znovu vygenerovat a importovat do TIA.

## Spuštění bez hardwaru (simulace)

```bash
cd reterminal
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m nrote_core run ../machines/JS-240/machine.yaml --sim --no-panel
```

- HMI: http://localhost:8766/ (celý náhled panelu) nebo http://localhost:8766/?kiosk=1 (jen displej jako na reTerminalu)
- Servis: http://localhost:8766/service – stav PLC, CAN modulů, panelu a RFID, příkazy, uvádění CAN modulů do provozu; v simulaci i TOTAL STOP, poruchy, stisky tlačítek CAN modulů a přiložení karty. Simulace má navíc jeden světelný modul bez adresy, na kterém jde vyzkoušet přidělení adresy.

- Simulátor stroje a CAN sběrnice: http://localhost:8766/sim – nahoře stav stroje a jeho ovládání (přihlášení, výchozí poloha, START/STOP/KVITACE/TSTOP, TOTAL STOP, vyvolání poruchy). Vlevo vkládání modulů za běhu: maják (počet pater), LED pásek (počet segmentů), tlačítka v krabičce Eaton, CAN-TOUCH; s adresou nebo bez ní (pak ji přidělí LSS). Vpravo moduly ve dvou skupinách, Signalizace (majáky, pásky) a Ovládání (tlačítka, touch). Každý modul jde odpojit a znovu připojit (výpadek, boot-up) nebo odebrat. U touch modulu je tabulka jeho gest z `machine.yaml` a právě rozpoznané gesto se zvýrazní.

### CAN-TOUCH – gesta

Touch modulů může být na stroji víc a každý má vlastní funkci v `machine.yaml` (`can.modules`, `type: touch`):

```yaml
- role: touch_vstup
  type: touch
  node: 61
  sectors: 4          # dělení prstence pro gesta sector_N (1 = nahoře, po směru hodin)
  hold_ms: 800        # doba podržení středu pro gesto hold
  gestures:
    tap: {plc_input: 4}        # ťuknutí na střed → impulz 300 ms do Hmi.Input[4]
    hold: {cmd: stop}          # podržení středu → příkaz STOP
    rotate_cw: {hmi: wheel}    # každý krok otočení → krok kolečka HMI
    sector_1: {plc_input: 5}
    touch: {plc_input: 7}      # prstenec drží → úroveň v Hmi.Input[7]
  led: "plc:1"        # state = podle stavu stroje, plc:N = scénu vybírá PLC v Plc.Lamp[N], číslo = pevná scéna
```

Gesta: `tap`, `hold`, `touch`, `rotate_cw`, `rotate_ccw`, `sector_1`…`sector_N`. Akce: `cmd` (start, stop, ack, tstop, home, single, f1–f4), `plc_input` (bit Hmi.Input), `hmi` (f1–f4, `wheel` = krok kolečka HMI podle směru otočení, `nav:<obrazovka>`; jen v grafice). Poslední gesto je v tagu `can.<role>.gesture`.

LED: maják a pásek používají pásek McLED ML-129-007-90 (WS2814F RGBW, 24 V). Jeden segment 10 cm = jeden pixel = jedno patro majáku.

`--sim` spustí simulované PLC (skutečný S7 server s DB NR_HMI na portu 10102, takže se prověří i rozložení DB) a simulované CAN moduly na virtuální sběrnici. Bez `--no-panel` se zkusí připojit skutečný ESP panel přes USB (na Macu funguje stejně jako dřív most).

Testy: `pip install pytest && python -m pytest -q`

## Instalace na reTerminal DM

```bash
git clone https://github.com/N-ROTEmechanical/HMI---N-ROTE.git && cd HMI---N-ROTE
sudo ./reterminal/deploy/install.sh machines/JS-240/machine.yaml
sudo reboot
```

Skript nainstaluje balíčky, zkopíruje repozitář do `/opt/nrote`, konfiguraci do `/etc/nrote/machine.yaml`, zapne služby `nrote-can` a `nrote-core` a kiosk (Chromium přes celou obrazovku, po pádu se sám znovu otevře). `--readonly` navíc zapne read-only kořenový systém (doporučeno až po odladění stroje).

- Log: `journalctl -u nrote-core -f`
- Kontrola CAN: `candump can0`
- Změna konfigurace: upravit v gitu, `sudo install -m644 machines/…/machine.yaml /etc/nrote/machine.yaml && sudo systemctl restart nrote-core`

## První uživatel

Nový terminál nemá žádné uživatele. Přiložte kartu ke čtečce, displej ukáže její číslo, a založte údržbu:

```bash
cd /opt/nrote/reterminal
sudo /opt/nrote/venv/bin/python -m nrote_core add-user /etc/nrote/machine.yaml --name 'Jméno' --card 04A37F21
sudo systemctl restart nrote-core
```

Další uživatele pak přidá údržba na obrazovce Uživatelé. Ukázkoví uživatelé z náhledu fungují jen se `--sim`.

## Výpadky a restarty

- Po startu PLC a po výpadku HMI delším než `LifeTimeout` blok `NR_HmiInterface` první příkaz jen převezme a neprovede (`CmdResult` −2). `Armed` nesmí být Retain.
- Příkaz, který čeká na odeslání déle než 0,5 s, se zahodí. Bez spojení s PLC se nezařadí vůbec. STOP a TSTOP zruší čekající příkazy.
- Vstup z CAN modulu, který neodpovídá, je v PLC vypnutý a `Hmi.InputOk[n]` je FALSE. Program stroje má `InputOk` vyhodnotit u vstupů, kde vypnutý stav není bezpečný.
- Receptura s číslem 0 se nepřevezme. Po restartu HMI se receptura načte z PLC.
- Bez přihlášení jde jen STOP, TSTOP a KVITACE. Ruční pohyby potřebují úroveň 2, správa uživatelů a nastavení CAN modulů úroveň 3. Přihlásit se jde jen kartou, prohlížeč uživatele jen odhlásí.
- Když skončí kterákoli část služby nebo se zasekne její smyčka, systemd službu restartuje (`WatchdogSec=10`). Zaseknutý systém restartuje hardwarový watchdog.
- Uživatelé se ukládají i do `users.json.bak` a při poškození se z něj obnoví.
- Návrat na verzi před poslední instalací: `sudo /opt/nrote/reterminal/deploy/rollback.sh`.
- Bez spojení se službou displej zakryje celá obrazovka s hláškou, simulace se nespustí.

## WebSocket `/ws`

Server → grafika: `{"t":"hello","config":…,"tags":…,"sim":bool}`, pak `{"t":"tags","tags":{změny}}` a `{"t":"event","event":{kind,text,source}}`.

Grafika → server:

| Zpráva | Význam |
|---|---|
| `{"t":"cmd","cmd":"start"}` | start, stop, ack, tstop, home, single, f1–f4 (`arg` volitelně) |
| `{"t":"user","user":{"id_num":…,"level":…,"name":…}}` / `null` | přihlášený uživatel → `Hmi.UserId`, `Hmi.UserLevel` |
| `{"t":"speed","value":80}` | `Hmi.SpeedOverride` |
| `{"t":"manual","index":6,"cmd":5,"speed":20,"target":150}` | ruční pohyb (1 jog +, 2 jog −, 3 pracovní, 4 výchozí/reference, 5 na cíl); platí 400 ms, grafika ho obnovuje každých 150 ms (mrtvý muž) |
| `{"t":"users","users":[…]}` | uložit uživatele a karty |
| `{"t":"rfid_assign","on":true}` | další přiložená karta se nepřihlásí, ale pošle se k přiřazení |
| `{"t":"can","action":"commission"\|"configure"\|"identify"\|"identity"\|"readdress",…}` | uvádění CAN modulů do provozu |
| `{"t":"recipe","number":3,"params":[…]}` | receptura do `Hmi.RecipeParam[]` s potvrzením |
| `{"t":"panel_hr","reg":44,"value":2}` | zápis registru ESP panelu |

Tagy: `plc.*` (StateName, Step, GoodParts, alarms, warnings, act.<ID> …), `can.<role>.*` (online, nmt, in, angle, emcy …), `panel.*`, `hmi.*`.

## Servisní obrazovka

Obrazovka Servis v grafice ukazuje polohy válců, osy X1, stolu R1 a motoru M1 z PLC (`Plc.Actuator[]`) a ruční pohyby posílá do PLC (`Hmi.Manual*`): přepnutí válce, jog (jen dokud je tlačítko držené), reference, najetí na polohu, otočení o 90°, chod motoru. Pohony se párují podle ID (`Y1`…, `M1`, `X1`, `R1`) z `machine.yaml`. Rozvržení obrazovky je zatím nakreslené pro JS-240; u jiného stroje se dnes upraví v `index.html`.

## Co zatím chybí

- Obrazovka Servis generovaná z `machine.yaml` pro libovolný stroj (dnes rozvržení JS-240).
- Nahrávání nového FW do modulů přes CAN (bootloader N-ROTE zatím není).
- Statistiky a historie alarmů v databázi na reTerminalu (grafika je zatím simuluje).
