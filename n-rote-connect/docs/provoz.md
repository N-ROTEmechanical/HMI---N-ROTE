# Provoz a údržba

## Nastavení: `/etc/nrote-connect/profinet.json`

| Klíč | Význam | Výchozí |
|---|---|---|
| `interface` | port do sítě PROFINET | `eth0` |
| `station_name` | tovární název; prázdný je obvyklý, přiděluje ho TIA | prázdný |
| `manage_ip` | adresu portu smí měnit TIA a PLC | `true` |
| `ip.address`, `ip.gateway` | tovární adresa, například `192.168.0.20/24` | prázdná |
| `slots` | moduly ve slotech 1 až 16 | STATUS, IN_32B, OUT_32B |
| `app_timeout_ms` | nejdelší doba mezi zápisy aplikace, 20 až 60000 | 500 |
| `output_on_loss` | výstupy při výpadku: `zero` nebo `hold` | `zero` |

Neznámý klíč je chyba, překlep se tedy neztratí. Po změně:

```sh
/opt/nrote-connect/current/nrote-profinet -check
sudo systemctl restart nrote-profinet
```

Název a adresa přidělené z TIA natrvalo jsou v `/var/lib/nrote-connect`, se záložní kopií a kontrolním součtem. Adresa, kterou PLC přiděluje při startu, je podle PROFINET dočasná a po restartu Pi ji PLC pošle znovu. Zálohujte `/etc/nrote-connect` a `/var/lib/nrote-connect`.

## Aktualizace a návrat

```sh
sudo ./install.sh              # z rozbalené nové verze; nastavení zůstane
sudo /opt/nrote-connect/current/install.sh --rollback
sudo /opt/nrote-connect/current/install.sh --uninstall   # odstraní vše, port vrátí systému
```

Verze jsou vedle sebe v `/opt/nrote-connect/releases`. Když se nová nespustí, instalátor vrátí předchozí sám. Součty v balíčku odhalí poškození, **podpis zatím chybí**, balíček proto berte jen z vlastního repozitáře.

Při změně modulů nebo struktury dat vydejte nový GSDML s novým datem a aktualizujte Pi a projekt v TIA společně.

## Testovací stránka

Instaluje ji `install.sh --web`. Běží jako samostatná služba `nrote-web` na portu 8088, bez zvláštních práv, a používá stejné lokální API jako každá jiná aplikace. Její pád ani pomalý prohlížeč přenos s PLC nezdrží. Pozor: zapisuje do modulu 32 bytů, nenechávejte ji proto běžet současně s vlastní aplikací, která do něj zapisuje také. Vypnutí: `sudo systemctl disable --now nrote-web`. Heslo a port jsou v `/etc/nrote-connect/web.json`.

## Hlídání

- systemd službu po pádu spustí do 1 s a při zamrznutí výměny dat do 5 s ji restartuje. Pozná i stav, kdy je PLC připojené, ale rámce přestaly odcházet (do 7 s).
- `install.sh --hw-watchdog` zapne hardwarový watchdog Raspberry Pi: zamrzlý systém se restartuje asi po 14 s.
- Služba běží pod uživatelem `nrote-connect` a má jen práva na rámce Ethernetu a nastavení sítě.

## Bezpečnost sítě

PROFINET nemá ověřování: kdo je v síti, může zařízení přejmenovat nebo se připojit. Síť strojů oddělte od firemní a od internetu.

## Diagnostika

```sh
journalctl -u nrote-profinet -n 100
echo '{"op":"status"}' | timeout 1 socat - UNIX-CONNECT:/run/nrote-connect/profinet.sock
```

| Zpráva v logu | Význam |
|---|---|
| `consumer data hold timer expired` | z PLC nepřišla data po dobu hlídání: kabel, switch, STOP sítě |
| `PLC configuration differs` | moduly v TIA a v `profinet.json` se liší |
| `CM activity timeout in WaitData` | PLC se hlásí, ale cyklická data nedošla: síťová karta zahazuje značku VLAN 0, ověřte `lsmod \| grep 8021q`; nebo je zahazuje switch |
| `second PLC refused` | o zařízení žádá druhé PLC |
| `network port: ...` | síťový port zmizel, služba se spouští znovu |
| `manage_ip is off` | TIA chce jinou adresu, než má port |
