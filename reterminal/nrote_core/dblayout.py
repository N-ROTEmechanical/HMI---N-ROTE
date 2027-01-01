"""Rozložení datového bloku NR_HMI (S7, standardní = neoptimalizovaný přístup).

Jedna definice slouží ke třem věcem:
  * výpočet offsetů pro čtení/zápis přes PUT/GET,
  * generování SCL zdroje (UDT + DB + FB) pro TIA Portal,
  * LayoutHash – kontrolní součet rozložení, který PLC drží jako počáteční hodnotu v DB.
    Když se rozložení v HMI a v PLC liší, nrote-core odmítne s PLC komunikovat.

Pravidla neoptimalizovaného přístupu S7-1200/1500:
  Bool zabírá 1 bit, po sobě jdoucí Booly se skládají do bajtu.
  Byte/USInt/SInt/Char 1 B (zarovnání na bajt), Int/UInt/Word 2 B, DInt/UDInt/DWord/Real 4 B
  (vše vícebajtové zarovnané na sudý bajt).
  Struct, UDT a Array začínají na sudém bajtu a jejich velikost se zaokrouhluje na sudý počet bajtů.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

IF_VERSION = 2      # 2: Hmi.InputOk, NR_HmiInterface po startu a výpadku neprovede starý příkaz

SIZES = {"Bool": 0, "Byte": 1, "USInt": 1, "SInt": 1, "Char": 1,
         "Int": 2, "UInt": 2, "Word": 2, "DInt": 4, "UDInt": 4, "DWord": 4, "Real": 4}
FMT = {"Byte": ">B", "USInt": ">B", "SInt": ">b", "Char": ">B", "Int": ">h", "UInt": ">H", "Word": ">H",
       "DInt": ">i", "UDInt": ">I", "DWord": ">I", "Real": ">f"}


@dataclass
class F:
    """Pole struktury. typ = elementární typ (str), Struct (list[F]), UDT (Udt) nebo Arr."""
    name: str
    typ: object
    comment: str = ""
    init: object = None


@dataclass
class Udt:
    name: str
    fields: list


@dataclass
class Arr:
    n: int
    elem: object


@dataclass
class Leaf:
    path: str
    typ: str
    byte: int
    bit: int = 0


class Layout:
    def __init__(self, root: list):
        self.root = root
        self.leaves: list[Leaf] = []
        self.by_path: dict[str, Leaf] = {}
        self.size = self._place(root, "", 0)
        for lf in self.leaves:
            self.by_path[lf.path] = lf
        sig = ";".join(f"{lf.path}:{lf.typ}:{lf.byte}.{lf.bit}" for lf in self.leaves) + f";{self.size}"
        self.hash = zlib.crc32(sig.encode()) & 0x7FFFFFFF

    # --- výpočet offsetů ---
    def _place(self, fields, prefix, byte):
        """Umístí pole struktury od bajtu `byte` (sudý). Vrací konec (sudý)."""
        cur, bit = byte, 0
        for f in fields:
            cur, bit = self._item(f.typ, prefix + f.name, cur, bit)
        if bit:
            cur, bit = cur + 1, 0
        return cur + (cur & 1)

    def _item(self, typ, path, cur, bit):
        if isinstance(typ, str):
            if typ == "Bool":
                self.leaves.append(Leaf(path, typ, cur, bit))
                bit += 1
                if bit == 8:
                    cur, bit = cur + 1, 0
                return cur, bit
            if bit:
                cur, bit = cur + 1, 0
            sz = SIZES[typ]
            if sz > 1:
                cur += cur & 1
            self.leaves.append(Leaf(path, typ, cur, 0))
            return cur + sz, 0
        # složené typy: začátek na sudém bajtu
        if bit:
            cur, bit = cur + 1, 0
        cur += cur & 1
        if isinstance(typ, list):
            return self._place(typ, path + ".", cur), 0
        if isinstance(typ, Udt):
            return self._place(typ.fields, path + ".", cur), 0
        if isinstance(typ, Arr):
            if typ.elem == "Bool":
                for i in range(typ.n):
                    self.leaves.append(Leaf(f"{path}[{i}]", "Bool", cur + i // 8, i % 8))
                end = cur + (typ.n + 7) // 8
            elif isinstance(typ.elem, str):
                sz = SIZES[typ.elem]
                for i in range(typ.n):
                    self.leaves.append(Leaf(f"{path}[{i}]", typ.elem, cur + i * sz, 0))
                end = cur + typ.n * sz
            else:
                end = cur
                for i in range(typ.n):
                    end, _ = self._item(typ.elem, f"{path}[{i}]", end, 0)
            return end + (end & 1), 0
        raise TypeError(typ)

    # --- přístup k hodnotám ---
    def get(self, buf, path, base=0):
        lf = self.by_path[path]
        o = lf.byte - base
        if lf.typ == "Bool":
            return bool(buf[o] >> lf.bit & 1)
        return struct.unpack_from(FMT[lf.typ], buf, o)[0]

    def set(self, buf, path, value, base=0):
        lf = self.by_path[path]
        o = lf.byte - base
        if lf.typ == "Bool":
            if value:
                buf[o] |= 1 << lf.bit
            else:
                buf[o] &= ~(1 << lf.bit) & 0xFF
            return
        if lf.typ == "Real":
            value = float(value)
        else:
            value = int(value)
        struct.pack_into(FMT[lf.typ], buf, o, value)

    def range_of(self, prefix):
        """(začátek, konec) bajtů všech listů pod prefixem."""
        ls = [lf for lf in self.leaves if lf.path == prefix or lf.path.startswith(prefix + ".")]
        a = min(lf.byte for lf in ls)
        b = max(lf.byte + max(1, SIZES[lf.typ]) for lf in ls)
        return a, b + (b & 1)


def build(cfg: dict):
    """Vytvoří UDT NR_Actuator, UDT NR_HmiIf a Layout podle konfigurace stroje."""
    itf = cfg["interface"]
    nact = max(1, len(cfg["actuators"]))
    act = Udt("NR_Actuator", [
        F("Status", "Int", "0 klid, 1 pohyb, 2 výchozí poloha, 3 pracovní poloha, 4 porucha, 5 nereferováno"),
        F("Pos", "Real", "poloha (mm, °) nebo frekvence (Hz)"),
        F("Speed", "Real", "aktuální rychlost"),
        F("Ready", "Bool", "pohon připraven"),
        F("Error", "Bool", "porucha pohonu"),
        F("Manual", "Bool", "pohon je v ručním ovládání"),
        F("Sensor", Arr(itf["actuator_sensors"], "Bool"), "čidla pohonu podle machine.yaml"),
    ])
    header = [
        F("IfVersion", "Int", "verze rozhraní NR_HMI (nepřepisovat)"),
        F("LayoutHash", "DInt", "kontrolní součet rozložení (nepřepisovat)"),
        F("PlcLife", "Int", "čítač života PLC, zvyšuje NR_HmiInterface"),
    ]
    plc = [
        F("State", "Int", "stav stroje: 0 init, 1 stojí, 2 připraven, 3 chod, 4 dojíždí cyklus, 5 čeká na materiál, "
                          "6 porucha, 7 TSTOP, 8 TOTAL STOP, 9 ruční, 10 najíždění do výchozí polohy"),
        F("Mode", "Int", "0 automat, 1 ruční, 2 seřízení"),
        F("Step", "Int", "aktuální krok cyklu (index do steps v machine.yaml)"),
        F("CmdAckSeq", "Int", "poslední zpracované HMI.CmdSeq"),
        F("CmdResult", "Int", "0 přijato, <0 odmítnuto (kód důvodu)"),
        F("RecipeAckSeq", "Int", "poslední převzaté HMI.RecipeSeq"),
        F("ActiveRecipe", "Int", "číslo aktivní receptury"),
        F("GoodParts", "DInt", "dobré kusy"),
        F("BadParts", "DInt", "zmetky"),
        F("CycleTime", "Real", "doba posledního cyklu [s]"),
        F("StopRequested", "Bool", "STOP přijat, stroj dokončuje cyklus"),
        F("TotalStop", "Bool", "bezpečnostní TOTAL STOP aktivní (jen pro zobrazení)"),
        F("Homed", "Bool", "stroj je ve výchozí poloze"),
        F("Alarm", Arr(itf["alarms"], "Bool"), "poruchy podle alarms[].index v machine.yaml"),
        F("Warning", Arr(itf["warnings"], "Bool"), "varování podle warnings[].index"),
        F("Lamp", Arr(itf["lamps"], "USInt"), "požadavek PLC na kontrolku: 0 rozhodne HMI, 1 vyp, 2 svítí, 3 bliká, 4 bliká rychle, 5 dýchá"),
        F("Actuator", Arr(nact, act), "pohony v pořadí actuators v machine.yaml"),
    ]
    hmi = [
        F("HmiLife", "Int", "čítač života HMI, hlídá NR_HmiInterface"),
        F("CmdCode", "Int", "příkaz: 1 START, 2 STOP, 3 KVITACE, 4 TSTOP, 5 výchozí poloha, 6 jeden cyklus, 11–14 F1–F4, 20 receptura, 21 rychlost"),
        F("CmdArg", "DInt", "argument příkazu"),
        F("CmdSeq", "Int", "pořadové číslo příkazu – změna = nový příkaz"),
        F("UserId", "DInt", "ID přihlášeného uživatele (0 = nikdo)"),
        F("UserLevel", "Int", "0 nikdo, 1 obsluha, 2 seřizovač, 3 údržba"),
        F("SpeedOverride", "Int", "rychlost stroje v %"),
        F("ManualIndex", "Int", "index pohonu pro ruční ovládání"),
        F("ManualCmd", "Int", "0 nic, 1 jog +, 2 jog −, 3 do pracovní polohy, 4 do výchozí polohy / reference, "
                              "5 najet na ManualTarget (HMI drží příkaz, dokud pohyb trvá; bez obnovy do 0,4 s = 0)"),
        F("ManualSpeed", "Real", "rychlost ručního pohybu (Hz, mm/s, °/s)"),
        F("ManualTarget", "Real", "cílová poloha pro ManualCmd 5"),
        F("RecipeNumber", "Int", "číslo receptury k převzetí"),
        F("RecipeSeq", "Int", "změna = PLC má převzít RecipeParam"),
        F("RecipeParam", Arr(itf["recipe_params"], "Real"), "parametry receptury podle recipes.params"),
        F("Input", Arr(itf["inputs"], "Bool"), "vstupy z CAN modulů a panelu (plc_input v machine.yaml)"),
        F("InputOk", Arr(itf["inputs"], "Bool"), "TRUE = modul, ze kterého vstup je, komunikuje; FALSE = Input je vypnutý a neplatný"),
    ]
    root = [F("Header", header), F("Plc", plc), F("Hmi", hmi)]
    lay = Layout(root)
    header[0].init = IF_VERSION
    header[1].init = lay.hash
    return act, Udt("NR_HmiIf", root), lay


# ------------------------------------------------------------------ SCL generátor

def _tname(t):
    if isinstance(t, str):
        return t
    if isinstance(t, Udt):
        return f'"{t.name}"'
    if isinstance(t, Arr):
        return f"Array[0..{t.n - 1}] of {_tname(t.elem)}"
    raise TypeError(t)


def _fields(fields, ind):
    out = []
    p = " " * ind
    for f in fields:
        c = f"   // {f.comment}" if f.comment else ""
        if isinstance(f.typ, list):
            out.append(f"{p}{f.name} : Struct{c}")
            out += _fields(f.typ, ind + 3)
            out.append(f"{p}END_STRUCT;")
        else:
            init = ""
            if f.init is not None:
                init = f" := {f.init}" if f.typ != "DInt" else f" := {f.init}"
            out.append(f"{p}{f.name} : {_tname(f.typ)}{init};{c}")
    return out


def gen_scl(cfg: dict) -> dict:
    act, itf, lay = build(cfg)
    m = cfg.get("machine", {})
    head = (f"// Vygenerováno z machine.yaml stroje {m.get('type')} {m.get('serial', '')} – NEUPRAVOVAT RUČNĚ\n"
            f"// IfVersion {IF_VERSION}, LayoutHash {lay.hash} (16#{lay.hash:08X}), velikost DB {lay.size} B\n")
    udt = [head]
    for u in (act, itf):
        udt.append(f'TYPE "{u.name}"\nVERSION : 0.1\n   STRUCT')
        udt += _fields(u.fields, 6)
        udt.append("   END_STRUCT;\nEND_TYPE\n")
    db = head + ('DATA_BLOCK "NR_HMI"\n{ S7_Optimized_Access := \'FALSE\' }\nVERSION : 0.1\nNON_RETAIN\n"NR_HmiIf"\n\n'
                 'BEGIN\nEND_DATA_BLOCK\n')
    return {"NR_HmiTypes.scl": "\n".join(udt), "NR_HMI_DB.scl": db, "NR_HmiInterface.scl": head + FB_SCL,
            "layout": lay}


FB_SCL = r'''FUNCTION_BLOCK "NR_HmiInterface"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
// Rozhraní na HMI reTerminal (nrote-core). Volat v každém cyklu OB1 s DB NR_HMI.
// HmiOk = FALSE -> program stroje má vyvolat řízený STOP (dojetí cyklu) a čekat na KVITACE.
// Výstupy Cmd* jsou impulzy na jeden cyklus. Odmítnutí příkazu: po volání FB zapište
// "NR_HMI".Plc.CmdResult := <záporný kód>.
   VAR_INPUT
      LifeTimeout : Time := T#1S;
   END_VAR
   VAR_OUTPUT
      HmiOk : Bool;
      CmdStart : Bool;
      CmdStop : Bool;
      CmdAck : Bool;
      CmdTStop : Bool;
      CmdHome : Bool;
      CmdSingle : Bool;
      CmdF : Array[1..4] of Bool;
      CmdRecipe : Bool;
      CmdSpeed : Bool;
      CmdArg : DInt;
      RecipeNew : Bool;
   END_VAR
   VAR_IN_OUT
      Hmi : "NR_HmiIf";
   END_VAR
   VAR
      LastLife : Int;
      LastSeq : Int;
      LastRecipeSeq : Int;
      Armed : Bool;      // NESMÍ být Retain: po startu PLC se první příkaz jen převezme
      ArmCount : Int;
      LifeTimer : TON_TIME;
   END_VAR
   VAR_TEMP
      i : Int;
   END_VAR

BEGIN
	// čítač života PLC
	IF #Hmi.Header.PlcLife >= 30000 THEN
	    #Hmi.Header.PlcLife := 0;
	ELSE
	    #Hmi.Header.PlcLife := #Hmi.Header.PlcLife + 1;
	END_IF;

	// hlídání čítače života HMI
	#LifeTimer(IN := #Hmi.Hmi.HmiLife = #LastLife,
	           PT := #LifeTimeout);
	#HmiOk := NOT #LifeTimer.Q;

	// Po startu PLC a po výpadku HMI se pořadové číslo příkazu jen převezme a příkaz se NEPROVEDE.
	// Čeká se na dvě změny čítače života, aby byl jistě zapsaný celý blok dat z HMI.
	IF NOT #HmiOk THEN
	    #Armed := FALSE;
	    #ArmCount := 0;
	END_IF;
	IF NOT #Armed THEN
	    IF #HmiOk AND #Hmi.Hmi.HmiLife <> #LastLife THEN
	        #ArmCount := #ArmCount + 1;
	    END_IF;
	    IF #LastSeq <> #Hmi.Hmi.CmdSeq THEN
	        #LastSeq := #Hmi.Hmi.CmdSeq;
	        #Hmi.Plc.CmdResult := -2;      // zahozeno
	        #Hmi.Plc.CmdAckSeq := #LastSeq;
	    END_IF;
	    #Armed := #ArmCount >= 2;
	END_IF;
	#LastLife := #Hmi.Hmi.HmiLife;

	// impulzní výstupy
	#CmdStart := FALSE;
	#CmdStop := FALSE;
	#CmdAck := FALSE;
	#CmdTStop := FALSE;
	#CmdHome := FALSE;
	#CmdSingle := FALSE;
	#CmdRecipe := FALSE;
	#CmdSpeed := FALSE;
	#RecipeNew := FALSE;
	FOR #i := 1 TO 4 DO
	    #CmdF[#i] := FALSE;
	END_FOR;

	IF #Armed AND #Hmi.Hmi.CmdSeq <> #LastSeq THEN
	    #LastSeq := #Hmi.Hmi.CmdSeq;
	    #CmdArg := #Hmi.Hmi.CmdArg;
	    #Hmi.Plc.CmdResult := 0;
	    CASE #Hmi.Hmi.CmdCode OF
	        1: #CmdStart := TRUE;
	        2: #CmdStop := TRUE;
	        3: #CmdAck := TRUE;
	        4: #CmdTStop := TRUE;
	        5: #CmdHome := TRUE;
	        6: #CmdSingle := TRUE;
	        11..14: #CmdF[#Hmi.Hmi.CmdCode - 10] := TRUE;
	        20: #CmdRecipe := TRUE;
	        21: #CmdSpeed := TRUE;
	    ELSE
	        #Hmi.Plc.CmdResult := -1;
	    END_CASE;
	    #Hmi.Plc.CmdAckSeq := #LastSeq;
	END_IF;

	// převzetí parametrů receptury (program je zkopíruje z Hmi.Hmi.RecipeParam v cyklu s RecipeNew).
	// Po restartu PLC se platná receptura předá znovu. Číslo 0 = HMI žádnou recepturu nemá, nepřevezme se.
	IF #Armed AND #Hmi.Hmi.RecipeSeq <> #LastRecipeSeq THEN
	    #LastRecipeSeq := #Hmi.Hmi.RecipeSeq;
	    IF #Hmi.Hmi.RecipeNumber > 0 THEN
	        #RecipeNew := TRUE;
	        #Hmi.Plc.RecipeAckSeq := #LastRecipeSeq;
	    END_IF;
	END_IF;
END_FUNCTION_BLOCK
'''


def offsets_table(lay: Layout) -> str:
    rows = ["| Adresa | Proměnná | Typ |", "|---|---|---|"]
    for lf in lay.leaves:
        if "[" in lf.path and not lf.path.endswith("[0]") and ".Actuator[" not in lf.path:
            continue
        if ".Actuator[" in lf.path and not lf.path.startswith("Plc.Actuator[0]"):
            continue
        adr = f"{lf.byte}.{lf.bit}" if lf.typ == "Bool" else f"{lf.byte}.0"
        rows.append(f"| {adr} | {lf.path} | {lf.typ} |")
    return "\n".join(rows)
