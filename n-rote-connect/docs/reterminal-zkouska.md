# Zkouška s PLC na reTerminalu

Panel je s PLC spojený síťovým kabelem. Vy ho ovládáte z počítače nebo mobilu přes Wi-Fi na testovací stránce.

**Stav:** instalace a vlastní Wi-Fi byly vyzkoušené ve virtuálním Linuxu se simulovaným PLC, výměna dat se simulovaným PLC i na Raspberry Pi 5. Na reTerminalu, v TIA Portalu a se skutečným PLC ještě ne. Zkoušejte na stole, bez stroje. Nejde o bezpečnostní funkci.

## Co je potřeba

- reTerminal DM (stejně poslouží Raspberry Pi 4 nebo 5) s běžným systémem; přehrávat ho nemusíte
- S7-1200 nebo S7-1500, počítač s TIA Portalem
- switch, pokud má PLC jen jeden port; počítač s TIA musí být ve stejné kabelové síti jako PLC a panel, přes Wi-Fi název zařízení přidělit nejde

## 1. Nahrání do panelu, asi 5 minut

Soubor `nrote-reterminal-test-0.3.2.run` dostaňte do panelu jedním ze dvou způsobů:

- **USB flash disk:** připojte ho k panelu, soubor zkopírujte do domovské složky a otevřete Terminál.
- **Po síti:** `scp nrote-reterminal-test-0.3.2.run UZIVATEL@ADRESA_PANELU:` a potom `ssh UZIVATEL@ADRESA_PANELU`.

V panelu spusťte:

```sh
sudo bash nrote-reterminal-test-0.3.2.run
```

Instalace na konci vypíše adresu stránky a heslo. Opište si je.

- Je-li panel už na vaší Wi-Fi, zůstane na ní.
- Není-li, vytvoří vlastní Wi-Fi **N-ROTE-panel**. Připojte se k ní vypsaným heslem a otevřete `http://10.42.0.1:8088`. Mobil může hlásit, že síť nemá internet, zůstaňte připojeni.
- Jste-li k panelu připojeni přes síťový kabel, instalace připraví Wi-Fi a zastaví se. Připojte se přes Wi-Fi a spusťte ji znovu.

Ostatní programy v panelu zůstanou. Změní se jediné: adresu kabelového portu nově určuje TIA a PLC.

> Pokud panel přes kabel už s PLC komunikuje (HMI přes S7), zadejte mu v TIA stejnou adresu, jakou má dnes.

## 2. TIA Portal, asi půl hodiny

Soubory stáhnete ze stránky v části **Soubory pro TIA Portal**. Podrobný postup s názvy nabídek je v [tia-portal.md](tia-portal.md), kroky 2 až 4:

1. Nainstalovat GSDML a přetáhnout N-ROTE Connect k PLC.
2. Nastavit název (například `panel-1`), adresu, cyklus **16 ms** a **3** povolené chybějící cykly.
3. Kabelem propojit panel, PLC a počítač, potom **Assign device name**. MAC adresu panelu ukazuje stránka.
4. Vložit oba soubory SCL, vytvořit tagy `NrcIn` a `NrcOut`, zavolat blok v OB1 (v jeho instančním DB nezapínejte Retain) a nahrát hardware i program.

## 3. Zkouška

Stránka sama odškrtává osm kroků a u prvního nesplněného napíše, co udělat. Když je všech prvních sedm zelených, data chodí oběma směry a PLC je vrací beze změny.

| Zkouška | Správně je |
|---|---|
| Ve sledovací tabulce PLC zkontrolovat `NrcIn.ValueReal` a `NrcIn.ValueDInt` | 21.5 a -123456 |
| Zapnout testovací režim, poslat jiné hodnoty | PLC ukazuje totéž, na stránce jsou zelené |
| Povel 1 a povel 2, každý 10× | „Odesláno“ a „Provedlo PLC“ se rovnají |
| Vytáhnout kabel na 10 s a vrátit | stránka hlásí výpadek a spojení se samo obnoví; `StartPulse` v PLC nepřijde |
| PLC do STOP a zpět do RUN, 5× | stránka ukáže STOP a pak znovu RUN, žádný povel se sám neprovede |
| Vypnout a zapnout panel | spojení se samo obnoví, název zůstane |
| Nechat běžet 1 hodinu | výpadky spojení 0; nejdelší interval pod polovinou hlídací doby, tedy pod 24 ms při cyklu 16 ms |
| Totéž s cyklem 8 ms a běžícím HMI na displeji | nejdelší interval pod 12 ms; jinak zůstaňte u 16 ms |

Nakonec dejte **Stáhnout protokol** a soubor pošlete zpět spolu s typem a firmwarem PLC a verzí TIA. Obsahuje stav, události, časy po minutách, nastavení sítě a log. Události a časy v něm zůstanou i po vypnutí panelu. Hesla neobsahuje.

## Když něco nejde

| Příznak | Co udělat |
|---|---|
| Stránka se neotevře | adresa musí začínat `http://` a končit `:8088`; počítač musí být na stejné Wi-Fi. Některé firemní a hostovské sítě zařízení navzájem oddělují, pak použijte vlastní Wi-Fi panelu (`--hotspot`, spusťte z klávesnice panelu) |
| „vlastní Wi-Fi nejde spustit“ nebo chybí `dnsmasq-base` | připojte panel k existující Wi-Fi a instalaci spusťte znovu |
| TIA zařízení nevidí | kabel v jiném portu panelu, počítač mimo kabelovou síť, špatně zvolená síťová karta v TIA |
| Druhý Ethernet | `sudo bash …run --interface eth1` při první instalaci |
| Zapomenuté heslo | `sudo cat /etc/nrote-connect/web.json` |

## Vrácení do původního stavu

```sh
sudo bash nrote-reterminal-test-0.3.2.run --uninstall
```

Odstraní službu, stránku, nastavení i vlastní Wi-Fi a port vrátí systému.

## Zabezpečení stránky

Stránka chce heslo, bez testovacího režimu nic nezmění a testovací režim se po 10 minutách sám vypne. Spojení je nešifrované (HTTP), proto je určená ke zkoušce ve vlastní síti, ne pro trvalý provoz u zákazníka. Z vlastní Wi-Fi panelu je dostupný jen panel, ne síť PLC za ním. Po zkoušce ji odinstalujte nebo zrušte: `sudo nmcli connection delete nrote-hotspot`.
