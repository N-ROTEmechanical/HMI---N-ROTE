// Package plcsim is a simulated PLC for tests without hardware: an IO
// controller that runs the logic of the demo function block. It uses the same
// PROFINET library as the device, so it proves the adapter, not the
// compatibility with a Siemens PLC.
package plcsim

import (
	"context"
	"net/netip"
	"slices"
	"sync"
	"time"

	"github.com/otfabric/go-profinet/controller"
	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/ethernet"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/netstack"
	"github.com/otfabric/go-profinet/pnio"
	"github.com/otfabric/go-profinet/vnet"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/demo32"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netport"
)

// Config configures the simulated PLC.
type Config struct {
	Mux         *l2.Mux
	Listen      controller.ListenPacketFunc // nil: the operating system
	Slots       map[int]string
	StationName string
	// AssignIP is given to the device as a PLC does; zero leaves its address.
	AssignIP dcp.IPSuite
	// CycleMS is the cyclic interval: 1, 2, 4, 8, ... ms.
	CycleMS int
	// WatchdogCycles is the accepted number of missed cycles, in TIA
	// Portal 3 by default.
	WatchdogCycles int
	// Program is the cycle time of the user program.
	Program time.Duration
}

// PLC is a running simulated PLC.
type PLC struct {
	c    *controller.Controller
	d    *controller.Device
	cfg  Config
	mu   sync.Mutex
	fb   demo32.PLC
	sent map[uint16]time.Time
	rtt  []time.Duration
	last uint16
}

// New starts the PLC in RUN.
func New(cfg Config) (*PLC, error) {
	m, err := catalog.Model(cfg.Slots, "")
	if err != nil {
		return nil, err
	}
	c, err := controller.New(controller.Config{Mux: cfg.Mux, ListenPacket: cfg.Listen, StationName: "plc-sim"})
	if err != nil {
		return nil, err
	}
	p := &PLC{c: c, cfg: cfg, sent: map[uint16]time.Time{}}
	dc := controller.DeviceConfig{StationName: cfg.StationName, Model: m,
		SendClockFactor: 32, ReductionRatio: uint16(cfg.CycleMS),
		DataHoldFactor: uint16(cfg.WatchdogCycles), WatchdogFactor: uint16(cfg.WatchdogCycles),
		ReconnectMax: time.Second}
	if cfg.AssignIP.Addr.IsValid() {
		dc.IP, dc.AssignIP = cfg.AssignIP, true
	}
	if p.d, err = c.AddDevice(dc); err != nil {
		_ = c.Close()
		return nil, err
	}
	return p, nil
}

// Close stops the PLC.
func (p *PLC) Close() { _ = p.c.Close() }

// Device is the connection, for tests.
func (p *PLC) Device() *controller.Device { return p.d }

// Controller is the IO controller, for tests.
func (p *PLC) Controller() *controller.Controller { return p.c }

// Executed returns the commands the PLC executed.
func (p *PLC) Executed() []uint16 {
	p.mu.Lock()
	defer p.mu.Unlock()
	return slices.Clone(p.fb.Executed)
}

// Run executes the user program until ctx ends.
func (p *PLC) Run(ctx context.Context) {
	t := time.NewTicker(p.cfg.Program)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			p.step()
		}
	}
}

func (p *PLC) step() {
	var in demo32.ToPLC
	valid := false
	for n, name := range p.cfg.Slots {
		if name == "IN_32B" {
			if b, iops, ok := p.d.Input(uint16(n), 1); ok && len(b) == demo32.Size {
				in, valid = demo32.DecodeToPLC(b), iops == pnio.IOxSGood
			}
		}
	}
	now := time.Now()
	p.mu.Lock()
	out := p.fb.Step(in, valid)
	if valid && in.LifeEcho != p.last {
		if t, ok := p.sent[in.LifeEcho]; ok {
			p.rtt = append(p.rtt, now.Sub(t))
		}
		p.last = in.LifeEcho
	}
	p.sent[out.Life] = now
	delete(p.sent, out.Life-1000)
	p.mu.Unlock()
	for n, name := range p.cfg.Slots {
		t, _ := catalog.ByName(name)
		if t.Dir != catalog.Output {
			continue
		}
		b := make([]byte, t.Bytes)
		if name == "OUT_32B" {
			b = out.Encode()
		}
		_ = p.d.SetOutput(uint16(n), 1, b, pnio.IOxSGood)
	}
}

// RoundTrip returns the count and the 50th, 95th and 99th percentile and the
// maximum in microseconds of the time from a value in the user program of the
// PLC to the Python or Go application and back to the user program.
func (p *PLC) RoundTrip() (n int, p50, p95, p99, maximum int64) {
	p.mu.Lock()
	d := slices.Clone(p.rtt)
	p.mu.Unlock()
	slices.Sort(d)
	return len(d), netport.Percentile(d, 50), netport.Percentile(d, 95), netport.Percentile(d, 99), netport.Percentile(d, 100)
}

// Node is an endpoint of a virtual network with its own IP stack.
type Node struct {
	Port  *vnet.Endpoint
	Addr  string
	stack *netstack.Stack
}

// NewNode adds an endpoint; the last octet numbers it.
func NewNode(n *vnet.Network, last byte, ip string) (*Node, error) {
	ep, err := n.NewEndpoint(vnet.EndpointConfig{MAC: ethernet.MAC{0x02, 0, 0, 0, 0, last}})
	return &Node{Port: ep, Addr: ip}, err
}

// Stack starts the IP stack on the mux of the node.
func (n *Node) Stack(mux *l2.Mux) (*netstack.Stack, error) {
	cfg := netstack.Config{}
	if n.Addr != "" {
		cfg.Addr, cfg.Mask = netip.MustParseAddr(n.Addr), netip.MustParseAddr("255.255.255.0")
	}
	var err error
	n.stack, err = netstack.New(mux, cfg)
	return n.stack, err
}

// SetAddr changes the address of the node, as ApplyIP does on a real port.
func (n *Node) SetAddr(addr, mask, gw netip.Addr) error { return n.stack.SetAddr(addr, mask, gw) }
