# Zprovoznění na Raspberry Pi a v TIA Portalu

Postup zatím nikdo neprošel na skutečném hardwaru. Názvy v TIA se podle verze mírně liší. Začněte na stole, s izolovanou sítí a bez stroje.

## 1. Raspberry Pi

Nejrychlejší cesta je jeden soubor s testovací stránkou, viz [reterminal-zkouska.md](reterminal-zkouska.md). Ruční postup:

Potřebujete 64bitový Raspberry Pi OS nebo Debian. K Pi se připojujte přes **Wi-Fi**, adresu kabelového portu převezme PLC.

```sh
tar xzf nrote-connect-0.3.2-arm64.tar.gz
cd nrote-connect-0.3.2-arm64
sudo ./install.sh --interface eth0
systemctl status nrote-profinet
```

Pokud má adresu portu dál spravovat systém, například když přes ni běží stávající HMI, přidejte `--keep-ip`. V TIA pak musí být zadaná přesně ta adresa, kterou port už má.

## 2. Soubor GSDML

1. **Options > Manage general station description files (GSD)**.
2. Vyberte složku `gsdml`, zaškrtněte `GSDML-V2.35-N-ROTE-Connect-20270101.xml` a dejte **Install**. Soubor nepřejmenovávejte.
3. Zařízení najdete v katalogu pod **Other field devices > PROFINET IO > I/O > N-ROTE**.

## 3. Síť a moduly

1. Přetáhněte N-ROTE Connect do síťového pohledu a spojte ho s PLC (**Assign IO controller**).
2. Zkontrolujte sloty: 1 = Status and diagnostics, 2 = 32 bytes input, 3 = 32 bytes output. Musí odpovídat `/etc/nrote-connect/profinet.json`.
3. Ve vlastnostech portu nastavte název, například `panel-1`, a adresu ve stejné podsíti jako PLC.
4. **Advanced options > Real time settings > IO cycle:** nastavte ručně Update time **8 ms** a Accepted update cycles without IO data **3**. Automatický výpočet nenechávejte, TIA může zvolit kratší cyklus. Kdyby se spojení přerušovalo, zkuste 16 ms. Hodnotu 10 ms PROFINET RT nenabízí, doby jsou 1, 2, 4, 8, 16 ms a dál po dvojnásobcích. Zařízení povoluje nejméně 2 ms.
5. Připojte PC ke stejné síti, v síťovém pohledu klepněte pravým na zařízení, **Assign device name**, vyberte podle MAC adresy a přiřaďte.

MAC adresu vypíše `cat /sys/class/net/eth0/address`.

## 4. Program

1. **External source files > Add new**, přidejte `plc/NRC_Types.scl` a `plc/NRC_Demo32.scl` a v tomto pořadí zvolte **Generate blocks from source**.
2. V tabulce tagů vytvořte tagy s datovým typem UDT na adresách, které TIA modulům přidělila. Příklad pro adresy od 68 a 64:

| Tag | Typ | Adresa |
|---|---|---|
| `NrcStatus` | `NRC_Status` | `%I68.0` |
| `NrcIn` | `NRC_Demo32_FromPi` | `%I76.0` |
| `NrcOut` | `NRC_Demo32_ToPi` | `%Q64.0` |

3. V OB1 zavolejte blok:

```pascal
"NRC_Demo32_DB"(FromPi := "NrcIn", ToPi => "NrcOut");
```

4. Vložte také OB82, OB83 a OB86, aby byla reakce PLC na výpadek zařízení určená vaším programem.
5. Nahrajte hardware i software.

## 5. Kontrola

```sh
journalctl -u nrote-profinet -f     # log, ukončí Ctrl+C
python3 /opt/nrote-connect/current/sdk/python/examples/demo32.py
```

Po instalaci se jednou odhlaste a přihlaste, aby platilo členství ve skupině `nrote-connect`. Po navázání vypisuje příklad data z PLC. Klávesa `1` a Enter pošle povel, PLC ho potvrdí a `State` se změní na 1. Ve sledovací tabulce musí být `NrcIn.ValueReal` = 21.5. Jiné číslo znamená chybnou adresu nebo pořadí bytů.

| Příznak | Příčina |
|---|---|
| Zařízení není vidět | jiný port, switch blokuje PROFINET, služba neběží |
| Jiný název zařízení | nepřiřazený název, krok 3.5 |
| Chybný modul | rozdíl sestavy; přesný popis je v logu u „PLC configuration differs“ |
| Modul hlásí chybu, zařízení je dostupné | neběží aplikace, viz `NrcStatus.ErrorCode` |
