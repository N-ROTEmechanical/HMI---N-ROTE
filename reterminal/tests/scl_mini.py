"""Malý interpret SCL: spustí skutečný zdrojový text NR_HmiInterface.scl v testech.

Umí jen to, co blok používá (IF, FOR, CASE, přiřazení, TON). Nenahrazuje překlad v TIA Portalu,
ale testy díky němu prověřují stejný text, který se do PLC importuje."""
import re
import time


class Ton:
    def __init__(self):
        self.t0, self.Q = None, False

    def __call__(self, IN, PT):
        now = time.monotonic()
        self.t0 = (self.t0 if self.t0 is not None else now) if IN else None
        self.Q = self.t0 is not None and now - self.t0 >= PT


class Fb:
    """Instance bloku nad DB (get/set podle cest Layoutu, např. Hmi.CmdSeq)."""

    def __init__(self, scl, get, set_):
        self.get, self.set = get, set_
        head, body = re.sub(r"//[^\n]*", "", scl).split("BEGIN", 1)
        self.code = compile(self._translate(body.split("END_FUNCTION_BLOCK")[0]), "NR_HmiInterface.scl", "exec")
        self.decl = re.findall(r"^\s*(\w+) : (Bool|Int|DInt|TON_TIME|Array\[1\.\.4\] of Bool)\s*;", head, re.M)
        self.cold_start()

    def cold_start(self):
        """STOP → RUN: statické proměnné (nejsou Retain) mají počáteční hodnoty."""
        self.v = {"LifeTimeout": 1.0}
        for n, t in self.decl:
            self.v[n] = Ton() if t == "TON_TIME" else {} if t.startswith("Array") else False if t == "Bool" else 0

    def scan(self):
        exec(self.code, {"v": self.v, "get": self.get, "put": self.set})

    def _expr(self, e):
        e = re.sub(r"#Hmi\.([\w.]+)", r'get("\1")', e)
        e = re.sub(r"#(\w+)\.Q", r'v["\1"].Q', e)
        e = re.sub(r"#(\w+)", r'v["\1"]', e)
        e = e.replace("<>", "!=").replace(">=", "§").replace("<=", "¤")
        e = re.sub(r"(?<![!:])=", "==", e).replace("§", ">=").replace("¤", "<=")
        for a, b in (("AND", "and"), ("OR", "or"), ("NOT", "not"), ("TRUE", "True"), ("FALSE", "False")):
            e = re.sub(rf"\b{a}\b", b, e)
        return e.strip()

    def _translate(self, body):
        toks = re.findall(r"IF\b.*?\bTHEN|ELSIF\b.*?\bTHEN|ELSE\b|END_IF;|FOR\b.*?\bDO|END_FOR;|CASE\b.*?\bOF|END_CASE;"
                          r"|\d+(?:\.\.\d+)?:(?!=)|[^\s;][^;]*;", body, re.S)
        out, ind, case = [], 0, []
        put = lambda s: out.append("    " * ind + s)  # noqa: E731
        for t in (" ".join(x.split()) for x in toks):
            if t.startswith("IF "):
                put(f"if {self._expr(t[3:-5])}:"); ind += 1; put("pass")
            elif t.startswith("ELSIF "):
                ind -= 1; put(f"elif {self._expr(t[6:-5])}:"); ind += 1; put("pass")
            elif t == "ELSE":
                ind -= 1; put("else:"); ind += 1; put("pass")
            elif t in ("END_IF;", "END_FOR;"):
                ind -= 1
            elif t.startswith("FOR "):
                n, a, b = re.match(r"FOR #(\w+) := (\d+) TO (\d+) DO", t).groups()
                put(f'for v["{n}"] in range({a}, {int(b) + 1}):'); ind += 1
            elif t.startswith("CASE "):
                case.append(self._expr(t[5:-3])); put("if False:"); ind += 1; put("pass")
            elif re.fullmatch(r"\d+(\.\.\d+)?:", t):
                a, _, b = t[:-1].partition("..")
                ind -= 1; put(f"elif {a} <= {case[-1]} <= {b or a}:"); ind += 1
            elif t == "END_CASE;":
                case.pop(); ind -= 1
            elif re.match(r"#\w+\(", t):
                n, args = re.match(r"#(\w+)\((.*)\);", t).groups()
                put(f'v["{n}"]({", ".join(f"{k.strip()}=({self._expr(x)})" for k, x in (p.split(":=") for p in args.split(",")))})')
            else:
                left, right = t[:-1].split(":=")
                m = re.fullmatch(r"#Hmi\.([\w.]+)", left.strip())
                put(f'put("{m[1]}", {self._expr(right)})' if m else f"{self._expr(left)} = {self._expr(right)}")
        assert ind == 0, "nespárované bloky SCL"
        return "\n".join(out)
