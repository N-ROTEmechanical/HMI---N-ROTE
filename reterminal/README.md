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
- Servis: http://localhost:8766/service – stav PLC, CAN modulů a panelu, příkazy, v simulaci i TOTAL STOP, poruchy a stisky tlačítek CAN modulů.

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

## WebSocket `/ws`

Server → grafika: `{"t":"hello","config":…,"tags":…,"sim":bool}`, pak `{"t":"tags","tags":{změny}}` a `{"t":"event","event":{kind,text,source}}`.

Grafika → server:

| Zpráva | Význam |
|---|---|
| `{"t":"cmd","cmd":"start"}` | start, stop, ack, tstop, home, single, f1–f4 (`arg` volitelně) |
| `{"t":"user","user":{"id_num":…,"level":…,"name":…}}` / `null` | přihlášený uživatel → `Hmi.UserId`, `Hmi.UserLevel` |
| `{"t":"speed","value":80}` | `Hmi.SpeedOverride` |
| `{"t":"manual","index":6,"cmd":1,"speed":20}` | ruční pohyb; platí 400 ms, grafika ho musí obnovovat (mrtvý muž) |
| `{"t":"recipe","number":3,"params":[…]}` | receptura do `Hmi.RecipeParam[]` s potvrzením |
| `{"t":"panel_hr","reg":44,"value":2}` | zápis registru ESP panelu |

Tagy: `plc.*` (StateName, Step, GoodParts, alarms, warnings, act.<ID> …), `can.<role>.*` (online, nmt, in, angle, emcy …), `panel.*`, `hmi.*`.

## Co zatím chybí

- Servisní obrazovka grafiky (ruční pohyby, čidla pohonů) zatím běží na simulaci v `index.html`; data z PLC (`plc.act.*`) a příkaz `manual` jsou připravené, napojení obrazovky je další krok.
- LSS přidělování adres a nahrávání definic scén/FW modulů přes SDO – čeká na tabulku objektů z FW modulů.
- Čtečka RFID – přihlášení zatím dělá grafika (simulace karet); adaptér čtečky přibude, až bude jasný typ čtečky.
