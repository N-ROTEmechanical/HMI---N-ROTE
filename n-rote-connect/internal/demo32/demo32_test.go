package demo32

import (
	"bytes"
	"testing"
)

func TestLayout(t *testing.T) {
	a := ToPLC{1, 2, 3, 4, 5, -6, 1.5, -7, [12]byte{1, 2, 3}}
	want := []byte{0, 1, 0, 2, 0, 3, 0, 4, 0, 5, 0xFF, 0xFA, 0x3F, 0xC0, 0, 0, 0xFF, 0xFF, 0xFF, 0xF9, 1, 2, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0}
	if b := a.Encode(); !bytes.Equal(b, want) || DecodeToPLC(b) != a {
		t.Fatalf("% x", b)
	}
	c := ToPi{1, 2, 3, 4, -5, 6, 1.5, -7, [12]byte{1, 2, 3}}
	if DecodeToPi(c.Encode()) != c {
		t.Fatal("ToPi")
	}
}

func TestCommandsRunOnce(t *testing.T) {
	var p PLC
	in := ToPLC{Version: 1, CmdCode: 1, CmdSeq: 7}
	if o := p.Step(in, true); o.AckSeq != 7 || o.AckResult != ResultNotExecuted {
		t.Fatalf("command that came with the connection: %+v", o)
	}
	in.CmdSeq = 8
	p.Step(in, true)
	p.Step(in, true)
	if len(p.Executed) != 1 {
		t.Fatalf("executed %v", p.Executed)
	}
	p.Step(ToPLC{}, false)
	in.CmdSeq = 9 // issued during the interruption
	p.Step(in, true)
	if len(p.Executed) != 1 {
		t.Fatalf("executed after the interruption: %v", p.Executed)
	}
}
