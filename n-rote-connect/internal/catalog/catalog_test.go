package catalog

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/otfabric/go-profinet/gsdml"
)

// The GSDML file must validate against the V2.35 schema and describe exactly
// the modules the device implements.
func TestGSDMLMatchesModel(t *testing.T) {
	b, err := GSDML()
	if err != nil {
		t.Fatal(err)
	}
	rep, err := gsdml.CheckBytes(b)
	if err != nil {
		t.Fatal(err)
	}
	for _, i := range rep.Issues {
		t.Errorf("gsdml: %+v", i)
	}
	doc, err := gsdml.ParseBytes(b)
	if err != nil {
		t.Fatal(err)
	}
	got, err := gsdml.ToModel(doc, "")
	if err != nil {
		t.Fatal(err)
	}
	want, err := Model(DefaultSlots(), "0")
	if err != nil {
		t.Fatal(err)
	}
	if got.Identity.VendorID != VendorID || got.Identity.DeviceID != DeviceID || got.DAP.IdentNumber != DAPIdent {
		t.Errorf("identity differs: %+v", got.Identity)
	}
	if len(got.Slots) != len(want.Slots) {
		t.Fatalf("plugged slots %d, want %d", len(got.Slots), len(want.Slots))
	}
	for i := range got.Slots {
		if got.Slots[i].Number != want.Slots[i].Number || got.Slots[i].Module.IdentNumber != want.Slots[i].Module.IdentNumber {
			t.Errorf("default slot %d differs", want.Slots[i].Number)
		}
	}
	seen := map[uint32]bool{}
	for _, m := range got.ModuleTypes() {
		seen[m.IdentNumber] = true
		var ty ModuleType
		for _, c := range Types() {
			if c.Ident == m.IdentNumber {
				ty = c
			}
		}
		s := m.Submodules[0]
		in, out := 0, ty.Bytes
		if ty.Dir == Input {
			in, out = ty.Bytes, 0
		}
		if s.IdentNumber != ty.SubmoduleIdent() || int(s.InputLen) != in || int(s.OutputLen) != out {
			t.Errorf("%s: GSDML has ident %X, %d/%d bytes", ty.Name, s.IdentNumber, s.InputLen, s.OutputLen)
		}
	}
	if len(seen) != len(Types()) {
		t.Errorf("GSDML has %d module types, catalog %d", len(seen), len(Types()))
	}
}

// The committed file must be what the generator writes.
func TestCommittedGSDMLIsCurrent(t *testing.T) {
	files, _ := filepath.Glob("../../gsdml/GSDML-*.xml")
	if len(files) != 1 {
		t.Fatalf("want exactly one GSDML file, have %v", files)
	}
	have, err := os.ReadFile(files[0])
	if err != nil {
		t.Fatal(err)
	}
	want, _ := GSDML()
	if string(have) != string(want) {
		t.Errorf("%s is outdated: run go run ./cmd/nrote-gsdml", files[0])
	}
}

func TestModelRejects(t *testing.T) {
	many := map[int]string{}
	for i := 1; i <= 12; i++ {
		many[i] = "IN_128B"
	}
	for name, s := range map[string]map[int]string{
		"unknown type": {1: "NOPE"}, "slot 0": {0: "DI_8"}, "slot 17": {17: "DI_8"}, "too much data": many,
	} {
		if _, err := Model(s, "0"); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
}
