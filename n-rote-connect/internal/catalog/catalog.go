// Package catalog is the single source of truth for the device identity and
// the I/O modules of N-ROTE Connect. The PROFINET device model and the GSDML
// file are both generated from it, so they cannot disagree.
package catalog

import (
	"fmt"
	"sort"

	"github.com/otfabric/go-profinet/model"
	"github.com/otfabric/go-profinet/pnio"
)

// Identity of the device.
//
// DEVELOPMENT ONLY: VendorID 0xF000 is the example range used by go-profinet.
// A product needs a VendorID that PI assigned to N-ROTE. Changing it here
// changes the device and the generated GSDML together.
const (
	VendorID      uint16 = 0xF000
	DeviceID      uint16 = 0x0C01
	VendorName           = "N-ROTE"
	ProductFamily        = "N-ROTE Connect"
	StationType          = "N-ROTE Connect"
	OrderNumber          = "NRC-PN-DEV"
	DAPIdent      uint32 = 0x00000100

	// MaxSlots is the number of slots for I/O modules (1..MaxSlots).
	MaxSlots = 16
	// MinDeviceInterval is the shortest declared cycle in units of 31.25 us
	// (64 = 2 ms). It is a declaration, not a guarantee.
	MinDeviceInterval = 64
	// MaxIOData is the largest C_SDU (data and status octets) per direction.
	MaxIOData = 1440
)

// GSDMLRelease is the SoftwareRelease in the GSDML file. It changes only with
// the file, so that an update of the software needs no new import in TIA.
const GSDMLRelease = "V0.2.0"

// Version of the software reported in I&M0.
const (
	VersionMajor = 0
	VersionMinor = 3
	VersionPatch = 2
)

// Direction is seen from the PLC, as everywhere in PROFINET and TIA Portal.
type Direction string

const (
	Input  Direction = "in"  // Raspberry Pi -> PLC (%I)
	Output Direction = "out" // PLC -> Raspberry Pi (%Q)
)

// StatusType is the name of the module that the adapter fills in itself.
const StatusType = "STATUS"

// ModuleType is one module of the hardware catalog.
type ModuleType struct {
	Name  string // stable name used in the configuration, for example "IN_32B"
	Ident uint32 // ModuleIdentNumber; never reuse a number for another layout
	Dir   Direction
	Bytes int
	Bits  bool // offered to TIA Portal as single bits
	Title string
	Info  string
}

// SubmoduleIdent returns the SubmoduleIdentNumber of the only submodule.
func (m ModuleType) SubmoduleIdent() uint32 { return m.Ident | 0x00010000 }

var types = build()

func build() []ModuleType {
	t := []ModuleType{{
		Name: StatusType, Ident: 0x3001, Dir: Input, Bytes: 8,
		Title: "Status and diagnostics", Info: "Interface version, state flags, heartbeat and error code",
	}}
	for _, n := range []int{1, 2, 4} {
		t = append(t,
			ModuleType{fmt.Sprintf("DI_%d", n*8), 0x1100 | uint32(n), Input, n, true,
				fmt.Sprintf("%d digital inputs", n*8), fmt.Sprintf("%d bits from N-ROTE Connect to the PLC", n*8)},
			ModuleType{fmt.Sprintf("DO_%d", n*8), 0x1200 | uint32(n), Output, n, true,
				fmt.Sprintf("%d digital outputs", n*8), fmt.Sprintf("%d bits from the PLC to N-ROTE Connect", n*8)})
	}
	for _, n := range []int{8, 16, 32, 64, 128} {
		t = append(t,
			ModuleType{fmt.Sprintf("IN_%dB", n), 0x2100 | uint32(n), Input, n, false,
				fmt.Sprintf("%d bytes input", n), fmt.Sprintf("%d bytes from N-ROTE Connect to the PLC", n)},
			ModuleType{fmt.Sprintf("OUT_%dB", n), 0x2200 | uint32(n), Output, n, false,
				fmt.Sprintf("%d bytes output", n), fmt.Sprintf("%d bytes from the PLC to N-ROTE Connect", n)})
	}
	sort.SliceStable(t, func(i, j int) bool { return t[i].Ident < t[j].Ident })
	return t
}

// Types returns the modules of the catalog in the order of their ident.
func Types() []ModuleType { return append([]ModuleType(nil), types...) }

// ByName finds a module type.
func ByName(name string) (ModuleType, bool) {
	for _, t := range types {
		if t.Name == name {
			return t, true
		}
	}
	return ModuleType{}, false
}

// NameOfIdent names a module ident number for messages.
func NameOfIdent(ident uint32) string {
	for _, t := range types {
		if t.Ident == ident {
			return t.Name
		}
	}
	return fmt.Sprintf("unknown module 0x%08X", ident)
}

// DefaultSlots is the configuration TIA Portal plugs when the device is
// dropped into a project, and the default of the configuration file.
func DefaultSlots() map[int]string {
	return map[int]string{1: StatusType, 2: "IN_32B", 3: "OUT_32B"}
}

// Model builds the PROFINET device model for the plugged modules.
func Model(slots map[int]string, serial string) (*model.Device, error) {
	nums := make([]int, 0, len(slots))
	for n := range slots {
		nums = append(nums, n)
	}
	sort.Ints(nums)
	m := &model.Device{
		Identity: model.Identity{
			VendorID: VendorID, DeviceID: DeviceID, VendorName: VendorName,
			TypeOfStation: StationType, Family: ProductFamily, OrderID: OrderNumber,
			SerialNumber: serial, HardwareRevision: 1, Instance: 1,
			SoftwareRevision: pnio.SoftwareRevision{Prefix: 'P', FunctionalEnhance: VersionMajor,
				BugFix: VersionMinor, InternalChange: VersionPatch},
		},
		Capabilities: model.Capabilities{MaxARs: 2, // one PLC and one engineering tool
			MinDeviceInterval: MinDeviceInterval,
			ConformanceClass:  "A", LLDP: true, Ports: 1, SupportedRTClasses: []string{"RT_CLASS_1"}},
		DAP: model.StandardDAP("N-ROTE Connect", DAPIdent, 1),
	}
	in, out := 4, 4 // status octets of the DAP submodules, rounded up
	for _, n := range nums {
		t, ok := ByName(slots[n])
		if !ok {
			return nil, fmt.Errorf("slot %d: unknown module type %q", n, slots[n])
		}
		if n < 1 || n > MaxSlots {
			return nil, fmt.Errorf("slot %d: must be 1..%d", n, MaxSlots)
		}
		sub := model.Submodule{Name: t.Title, Info: t.Info, IdentNumber: t.SubmoduleIdent(), Subslot: 1}
		if t.Dir == Input {
			sub.InputLen = uint16(t.Bytes)
			in += t.Bytes
		} else {
			sub.OutputLen = uint16(t.Bytes)
			out += t.Bytes
		}
		in, out = in+1, out+1 // IOPS in one direction, IOCS in the other
		m.Slots = append(m.Slots, model.Slot{Number: uint16(n), Module: model.Module{
			Name: t.Title, Info: t.Info, IdentNumber: t.Ident, Submodules: []model.Submodule{sub}}})
	}
	if in > MaxIOData || out > MaxIOData {
		return nil, fmt.Errorf("too much I/O data: %d B in, %d B out, at most %d B each", in, out, MaxIOData)
	}
	return m, m.Validate()
}
