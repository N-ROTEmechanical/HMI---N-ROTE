# NR_HMI pro JS-240 2026-001

Vygenerováno z `machine.yaml` příkazem `python -m nrote_core gen-plc`. Neupravovat ručně.

- IfVersion **2**, LayoutHash **1472740255** (16#57C83B9F), velikost DB **274 B**, číslo DB v HMI **100**

## Import do TIA Portal

1. Projektová strom → External source files → Add new external file → vybrat `NR_HmiTypes.scl`, `NR_HMI_DB.scl`, `NR_HmiInterface.scl`.
2. Na každém souboru pravým tlačítkem „Generate blocks from source“ (v pořadí typy, DB, FB).
3. DB `NR_HMI`: ve vlastnostech nastavit číslo **100** a zkontrolovat, že „Optimized block access“ je **vypnutý**.
4. CPU → Properties → Protection & Security → Connection mechanisms → zapnout **Permit access with PUT/GET communication from remote partner**.
5. V OB1 volat `"NR_HmiInterface_DB"(Hmi := "NR_HMI");` a výstupy CmdStart, CmdStop, … napojit na program stroje.
   Při `HmiOk = FALSE` vyvolat řízený STOP (dojetí cyklu). Bezpečnost řeší bezpečnostní karta, ne toto rozhraní.
6. Hodnoty `Header.IfVersion` a `Header.LayoutHash` jsou počáteční hodnoty v UDT – program je nesmí přepisovat.
   Když nesedí s HMI, nrote-core s PLC nekomunikuje a na servisní stránce ukáže proč.

## Stavy (Plc.State)

| Hodnota | Stav |
|---|---|
| 0 | init |
| 1 | stopped |
| 2 | ready |
| 3 | run |
| 4 | stopping |
| 5 | material |
| 6 | error |
| 7 | tstop |
| 8 | total_stop |
| 9 | manual |
| 10 | homing |

## Alarmy a varování

| Bit | Kód | Druh | Text |
|---|---|---|---|
| Alarm[0] | E001 | error | TOTAL STOP aktivován |
| Alarm[1] | E002 | error | TSTOP – okamžité zastavení |
| Alarm[2] | E003 | error | Ztráta komunikace s HMI |
| Alarm[10] | E201 | error | Tlak vzduchu pod 5,0 bar |
| Alarm[11] | E305 | error | Válec Y2 nedosáhl polohy B22 (2,0 s) |
| Alarm[20] | M110 | material | Došel materiál v zásobníku |
| Alarm[30] | I010 | info | Dávka dokončena |
| Warning[0] | W115 | warning | Zásobník kusů téměř prázdný |
| Warning[1] | W402 | warning | Teplota motoru M1 nad 70 °C |

## Pohony

| Prvek | ID | Typ | Název | Čidla |
|---|---|---|---|---|
| Actuator[0] | Y1 | cylinder | Upínací válec | Sensor[0] = B11 Zasunuto, Sensor[1] = B12 Vysunuto |
| Actuator[1] | Y2 | cylinder | Přidržovač kusu | Sensor[0] = B21 Nahoře, Sensor[1] = B22 Dole |
| Actuator[2] | Y3 | cylinder | Zarážka dopravníku | Sensor[0] = B31 Dole, Sensor[1] = B32 Nahoře |
| Actuator[3] | Y4 | cylinder | Vyhazovač | Sensor[0] = B41 Zasunuto, Sensor[1] = B42 Vysunuto |
| Actuator[4] | Y5 | cylinder | Chapadlo přenašeče | Sensor[0] = B55 Otevřeno, Sensor[1] = B56 Zavřeno |
| Actuator[5] | M1 | motor | Vstupní dopravník |  |
| Actuator[6] | X1 | axis | Pojezd přenašeče | Sensor[0] = B60 Home |
| Actuator[7] | R1 | rotary | Otočný stůl | Sensor[0] = B70 Reference |

## Adresy v DB (pro kontrolu s TIA, pole zkrácena na první prvek)

| Adresa | Proměnná | Typ |
|---|---|---|
| 0.0 | Header.IfVersion | Int |
| 2.0 | Header.LayoutHash | DInt |
| 6.0 | Header.PlcLife | Int |
| 8.0 | Plc.State | Int |
| 10.0 | Plc.Mode | Int |
| 12.0 | Plc.Step | Int |
| 14.0 | Plc.CmdAckSeq | Int |
| 16.0 | Plc.CmdResult | Int |
| 18.0 | Plc.RecipeAckSeq | Int |
| 20.0 | Plc.ActiveRecipe | Int |
| 22.0 | Plc.GoodParts | DInt |
| 26.0 | Plc.BadParts | DInt |
| 30.0 | Plc.CycleTime | Real |
| 34.0 | Plc.StopRequested | Bool |
| 34.1 | Plc.TotalStop | Bool |
| 34.2 | Plc.Homed | Bool |
| 36.0 | Plc.Alarm[0] | Bool |
| 44.0 | Plc.Warning[0] | Bool |
| 48.0 | Plc.Lamp[0] | USInt |
| 56.0 | Plc.Actuator[0].Status | Int |
| 58.0 | Plc.Actuator[0].Pos | Real |
| 62.0 | Plc.Actuator[0].Speed | Real |
| 66.0 | Plc.Actuator[0].Ready | Bool |
| 66.1 | Plc.Actuator[0].Error | Bool |
| 66.2 | Plc.Actuator[0].Manual | Bool |
| 68.0 | Plc.Actuator[0].Sensor[0] | Bool |
| 68.1 | Plc.Actuator[0].Sensor[1] | Bool |
| 68.2 | Plc.Actuator[0].Sensor[2] | Bool |
| 68.3 | Plc.Actuator[0].Sensor[3] | Bool |
| 68.4 | Plc.Actuator[0].Sensor[4] | Bool |
| 68.5 | Plc.Actuator[0].Sensor[5] | Bool |
| 68.6 | Plc.Actuator[0].Sensor[6] | Bool |
| 68.7 | Plc.Actuator[0].Sensor[7] | Bool |
| 168.0 | Hmi.HmiLife | Int |
| 170.0 | Hmi.CmdCode | Int |
| 172.0 | Hmi.CmdArg | DInt |
| 176.0 | Hmi.CmdSeq | Int |
| 178.0 | Hmi.UserId | DInt |
| 182.0 | Hmi.UserLevel | Int |
| 184.0 | Hmi.SpeedOverride | Int |
| 186.0 | Hmi.ManualIndex | Int |
| 188.0 | Hmi.ManualCmd | Int |
| 190.0 | Hmi.ManualSpeed | Real |
| 194.0 | Hmi.ManualTarget | Real |
| 198.0 | Hmi.RecipeNumber | Int |
| 200.0 | Hmi.RecipeSeq | Int |
| 202.0 | Hmi.RecipeParam[0] | Real |
| 266.0 | Hmi.Input[0] | Bool |
| 270.0 | Hmi.InputOk[0] | Bool |
