// Package demo32 is the 32 byte layout of the first prototype, version 1. It
// is the Go twin of plc/NRC_Demo32.scl and sdk/python/examples/demo32.py.
// All numbers are big-endian, as in a Siemens PLC.
package demo32

import (
	"encoding/binary"
	"math"
)

// Size is the length of both telegrams.
const Size = 32

// Version of the layout.
const Version = 1

// Results of a command in ToPi.AckResult.
const (
	ResultOK          int16 = 0
	ResultNotExecuted int16 = -1 // arrived with the connection, was not executed
	ResultUnknown     int16 = -2
)

// ToPLC is the telegram from the Raspberry Pi to the PLC (%I).
type ToPLC struct {
	Version  uint16
	Life     uint16 // counts up with every telegram
	LifeEcho uint16 // ToPi.Life as received
	CmdCode  uint16
	CmdSeq   uint16 // a change requests the execution of CmdCode
	CmdArg   int16
	Real     float32
	DInt     int32
	Bytes    [12]byte
}

// ToPi is the telegram from the PLC to the Raspberry Pi (%Q).
type ToPi struct {
	Version   uint16
	Life      uint16
	LifeEcho  uint16
	AckSeq    uint16
	AckResult int16
	State     int16
	Real      float32
	DInt      int32
	Bytes     [12]byte
}

func encode(u [6]uint16, r float32, d int32, by [12]byte) []byte {
	b := make([]byte, 0, Size)
	for _, v := range u {
		b = binary.BigEndian.AppendUint16(b, v)
	}
	b = binary.BigEndian.AppendUint32(b, math.Float32bits(r))
	b = binary.BigEndian.AppendUint32(b, uint32(d))
	return append(b, by[:]...)
}

func decode(b []byte) (u [6]uint16, r float32, d int32, by [12]byte) {
	for i := range u {
		u[i] = binary.BigEndian.Uint16(b[2*i:])
	}
	r = math.Float32frombits(binary.BigEndian.Uint32(b[12:]))
	d = int32(binary.BigEndian.Uint32(b[16:]))
	copy(by[:], b[20:])
	return
}

// Encode returns the telegram.
func (t ToPLC) Encode() []byte {
	return encode([6]uint16{t.Version, t.Life, t.LifeEcho, t.CmdCode, t.CmdSeq, uint16(t.CmdArg)}, t.Real, t.DInt, t.Bytes)
}

// Encode returns the telegram.
func (t ToPi) Encode() []byte {
	return encode([6]uint16{t.Version, t.Life, t.LifeEcho, t.AckSeq, uint16(t.AckResult), uint16(t.State)}, t.Real, t.DInt, t.Bytes)
}

// DecodeToPLC reads a telegram of Size bytes.
func DecodeToPLC(b []byte) ToPLC {
	u, r, d, by := decode(b)
	return ToPLC{u[0], u[1], u[2], u[3], u[4], int16(u[5]), r, d, by}
}

// DecodeToPi reads a telegram of Size bytes.
func DecodeToPi(b []byte) ToPi {
	u, r, d, by := decode(b)
	return ToPi{u[0], u[1], u[2], u[3], int16(u[4]), int16(u[5]), r, d, by}
}

// PLC is the logic of the function block NRC_Demo32: it echoes the values,
// executes each command once and never one that came with the connection.
type PLC struct {
	Executed []uint16 // codes of the executed commands
	armed    bool
	out      ToPi
}

// Step runs one PLC cycle.
func (p *PLC) Step(in ToPLC, valid bool) ToPi {
	o := &p.out
	o.Version = Version
	o.Life++
	if !valid || in.Version != Version {
		p.armed = false
		return *o
	}
	o.LifeEcho, o.Real, o.DInt, o.Bytes = in.Life, in.Real, in.DInt, in.Bytes
	switch {
	case !p.armed:
		p.armed = true
		o.AckSeq, o.AckResult = in.CmdSeq, ResultNotExecuted
	case in.CmdSeq != o.AckSeq:
		o.AckSeq = in.CmdSeq
		switch in.CmdCode {
		case 1, 2:
			o.State = int16(in.CmdCode)
			o.AckResult = ResultOK
			p.Executed = append(p.Executed, in.CmdCode)
		default:
			o.AckResult = ResultUnknown
		}
	}
	return *o
}
