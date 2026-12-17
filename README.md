# HMI panel – náhled UX (reTerminal 10")

Interaktivní náhled ovládání jednoúčelového stroje pro reTerminal DM 10,1" (1280 × 720).
Celý náhled je jeden soubor `index.html` (HTML + CSS + JS bez závislostí). Otevřete ho v prohlížeči.

## Obsah
- Hlavní obrazovka s animací stroje a kroky cyklu
- Servis: pneumatické válce, asynchronní motor M1, polohovací pojezd X1, otočný stůl R1
- Údržba, statistika, receptury, hlášení, nastavení (LED pásek, uživatelé a práva, datum a čas, síť, systém)
- Fyzická tlačítka START / STOP / TOTAL STOP / KVITACE, F1–F4, RFID přihlášení, motorizované kolečko

## Barevná konvence stavů
- Modrá – došel materiál / čeká se na výměnu materiálu
- Žlutá – neblokační chyba
- Červená – blokační chyba
- Zelená – připraven / v chodu

## Software reTerminalu a PLC

- `reterminal/` – služba **nrote-core** (PLC S7, CAN moduly, ESP panel, kiosk), viz [reterminal/README.md](reterminal/README.md)
- `machines/<typ>/machine.yaml` – konfigurace stroje, jediný zdroj pravdy
- `plc/generated/<typ>/` – SCL pro TIA Portal (UDT, DB NR_HMI, FB NR_HmiInterface) vygenerované z machine.yaml
- `docs/can-protocol.md` – CAN protokol modulů

Spuštění bez hardwaru: `cd reterminal && pip install -r requirements.txt && python -m nrote_core run ../machines/JS-240/machine.yaml --sim --no-panel`, pak http://localhost:8766/
