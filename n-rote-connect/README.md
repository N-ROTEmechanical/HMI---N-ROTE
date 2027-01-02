# N-ROTE Connect

Připojení zařízení s Linuxem (Raspberry Pi 5, CM4/CM5) k PLC Siemens jako **PROFINET IO Device** přes běžný Ethernet.

**Stav: fáze 2, prototyp.** Obousměrný přenos 32 bytů funguje na Linuxu proti dvěma softwarovým controllerům. Na Raspberry Pi 5, v TIA Portalu a se skutečným PLC zatím **nebyl vyzkoušen**. Co přesně bylo ověřeno a čím, je v [docs/testovani.md](docs/testovani.md).

Není to bezpečnostní zařízení ani PROFIsafe. Bezpečnostní funkce zůstávají v bezpečnostní části PLC.

| Dokument | Obsah |
|---|---|
| [docs/analyza-stacku.md](docs/analyza-stacku.md) | Porovnání stacků, licence, volba, podmínky pro komerční nasazení |
| [docs/architektura.md](docs/architektura.md) | Části systému, pravidla platnosti dat, ochrana proti opakování povelů |
| [docs/tia-portal.md](docs/tia-portal.md) | Instalace na Pi a zprovoznění v TIA Portalu |
| [docs/reterminal-zkouska.md](docs/reterminal-zkouska.md) | **Zkouška s PLC na reTerminalu přes Wi-Fi, začněte tady** |
| [docs/testovani.md](docs/testovani.md) | Výsledky měření a plán zkoušek na hardwaru |
| [docs/api.md](docs/api.md) | Lokální API, Python SDK a klient v Go |
| [docs/provoz.md](docs/provoz.md) | Nastavení, aktualizace, návrat k předchozí verzi, závady |

## Vyzkoušení bez hardwaru

Potřebujete Go 1.26 nebo novější a Python 3.9 nebo novější. Spustí se adaptér se simulovaným PLC, bez práv správce:

```sh
go run ./cmd/nrote-profinet -sim -socket /tmp/nrc.sock
python3 sdk/python/examples/demo32.py --socket /tmp/nrc.sock
```

## Složky

| Složka | Obsah |
|---|---|
| `cmd/nrote-profinet` | služba adaptéru |
| `cmd/nrote-web` | testovací stránka: průběh zprovoznění, data, povely, protokol |
| `cmd/nrote-gsdml` | generátor GSDML |
| `cmd/nrote-plcsim` | simulované PLC na skutečném Ethernetu, měří zpoždění |
| `internal/catalog` | datové moduly a identita zařízení; z nich vzniká model i GSDML |
| `internal/image` | obraz procesu a pravidla platnosti dat |
| `internal/adapter` | jediné místo, které zná PROFINET stack |
| `gsdml`, `plc`, `sdk/python`, `deploy` | soubor pro TIA Portal, SCL, Python, instalace |

## Vývoj

```sh
go vet ./... && go test -race ./...
go build -o /tmp/nrote-profinet ./cmd/nrote-profinet
NROTE_PROFINET=/tmp/nrote-profinet python3 -m unittest discover -s sdk/python
go run ./cmd/nrote-gsdml -date 20270101   # po změně modulů; datum vydání zvyšte a starý soubor smažte
deploy/build-release.sh arm64             # instalační balíček do dist/
deploy/build-kit.sh                       # jeden soubor pro zkoušku na panelu
```
