# Lokální API, verze 1

Unix socket `/run/nrote-connect/profinet.sock`. Přístup má skupina `nrote-connect`. Každá zpráva je jeden řádek JSON v UTF-8, data slotů jsou hexadecimálně. Adaptér přijme 16 klientů a řádek do 64 kB.

Po připojení přijde `{"ev":"hello","version":1,"session":1,"connected":false,"run":false,"slots":{...}}`.

| Požadavek | Odpověď |
|---|---|
| `{"op":"read","id":1}` | `snapshot`: konzistentní kopie všech slotů |
| `{"op":"write","id":2,"session":3,"data":{"2":"0001..."}}` | `ok`; zapíší se všechny sloty, nebo žádný |
| `{"op":"subscribe","interval_ms":100}` | `ok`, pak `snapshot` při změně a nejméně po intervalu (0 = jen při změně) |
| `{"op":"status"}` | `status`: název, IP, MAC, PLC, cyklus, intervaly, čítače výpadků |

`id` je nepovinné a vrací se v odpovědi. Snapshoty odběru `id` nemají.

```json
{"ev":"snapshot","session":3,"connected":true,"run":true,
 "slots":{"3":{"type":"OUT_32B","dir":"out","valid":true,"data":"0001..."}}}
```

Chyba: `{"ev":"error","id":2,"code":"stale_session","message":"...","session":4}`

| Kód | Význam |
|---|---|
| `stale_session` | spojení s PLC se změnilo nebo se PLC přepnulo mezi RUN a STOP; zahoďte rozdělané povely a zapište s novým číslem `session` |
| `slot_in_use` | slot zapisuje jiná aplikace; uvolní se jejím odpojením |
| `bad_slot`, `bad_length` | slot neexistuje, není vstupní, nebo má jinou délku |
| `bad_request` | chybná zpráva |

**Zápis je zároveň známka života.** Zapisujte pravidelně, nejméně třikrát za `app_timeout_ms`, i když se data nemění. Opakování nedávejte do samostatného vlákna, jinak zamrzlou aplikaci nikdo nepozná.

## Python

```python
from nrote_connect import Client, SessionChanged

with Client() as c:
    while True:
        snap = c.read()
        if snap.slots[3].valid:
            zpracuj(snap.slots[3].data)
        try:
            c.write({2: data})
        except SessionChanged:
            zahod_rozdelane_povely()
        time.sleep(0.01)
```

Aplikace v Go uvnitř tohoto repozitáře používají `internal/ipc.Client`, vzorem je `internal/testapp`.

Úplný příklad v Pythonu je `sdk/python/examples/demo32.py`. V jednom vlákně používejte jednoho klienta. C, C++ i Node.js mohou číst socket přímo; knihovny pro ně zatím nejsou.

## Měřené časy ve `status`

`rx_interval` jsou rozestupy rámců z PLC v mikrosekundách, jak je vidí program, tedy včetně zpoždění Linuxu. Percentily jsou z posledních 8192 rámců, `max_ever_us` od navázání spojení. `frames_dropped` jsou přijaté, ale nepoužité rámce; ztrátu na síti ukáže Wireshark podle čítače cyklů.
