// Package adapter connects the PROFINET stack, the process image and the
// local API. It is the only package that knows the stack (go-profinet), so
// that the stack can be replaced without touching the applications.
package adapter

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"sync"
	"time"

	"github.com/otfabric/go-profinet"
	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/device"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/pnio"
	"github.com/otfabric/go-profinet/store"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/config"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/image"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netport"
)

// tick is how often stale data are looked for; writes are sent at once.
const tick = 5 * time.Millisecond

// Network is the connection of the adapter to the PROFINET network.
type Network struct {
	Name string
	Port l2.Port
	IP   dcp.IPSuite
	// ApplyIP changes the address of the operating system; nil refuses a
	// change by DCP.
	ApplyIP func(dcp.IPSuite) error
	// Listen opens UDP sockets; nil uses the operating system.
	Listen func(mux *l2.Mux) (device.ListenPacketFunc, error)
}

// Adapter is a running PROFINET IO device with its process image.
type Adapter struct {
	device.NopHandler
	log    *slog.Logger
	cfg    config.Config
	slots  map[int]string
	net    Network
	im     *image.Image
	mon    *netport.Port
	mux    *l2.Mux
	dev    *device.Device
	ready  chan struct{} // closed once dev is set
	notify func()
	start  time.Time

	mu         sync.Mutex // serializes sync and guards the fields below
	conn       uint64
	lastConn   time.Time
	lastLost   time.Time
	connects   uint64
	losses     uint64
	lostReason string
	mismatch   []string
	linkUp     bool
	linkDowns  uint64
}

// New starts the device. notify is called when applications should look at a
// new snapshot; it must not block.
func New(cfg config.Config, n Network, log *slog.Logger, notify func()) (*Adapter, error) {
	slots, err := cfg.SlotMap()
	if err != nil {
		return nil, err
	}
	m, err := catalog.Model(slots, serial(n.Port))
	if err != nil {
		return nil, err
	}
	im, err := image.New(slots, time.Duration(cfg.AppTimeoutMS)*time.Millisecond, cfg.OutputOnLoss == "hold")
	if err != nil {
		return nil, err
	}
	a := &Adapter{log: log, cfg: cfg, slots: slots, net: n, im: im, mon: netport.Wrap(n.Port, n.Name),
		ready: make(chan struct{}), notify: notify, start: time.Now(), linkUp: true}
	a.mux = l2.NewMux(a.mon)
	dc := device.Config{
		Model: m, Mux: a.mux, StationName: cfg.StationName, IP: n.IP, Handler: a,
		ApplyIP: a.applyIP, Authorize: a.authorize, OnOutput: a.changed,
		Logger: profinet.NewSlogLogger(log.Handler()),
	}
	if n.Listen != nil {
		if dc.ListenPacket, err = n.Listen(a.mux); err != nil {
			_ = a.mux.Close()
			return nil, err
		}
	}
	if cfg.StateDir != "" {
		if dc.Store, err = store.OpenDir(cfg.StateDir, store.DirOptions{}); err != nil {
			_ = a.mux.Close()
			return nil, fmt.Errorf("state directory: %w", err)
		}
	}
	a.dev, err = device.New(dc)
	if err != nil {
		_ = a.mux.Close()
		return nil, err
	}
	close(a.ready)
	if err := a.dev.StoreError(); err != nil {
		log.Error("stored name and address are unusable, starting with the configuration", "err", err)
	}
	// An address assigned permanently in an earlier run.
	if ip := a.dev.IP(); n.ApplyIP != nil && ip.Addr.IsValid() && !ip.Addr.IsUnspecified() && ip != n.IP {
		if err := n.ApplyIP(ip); err != nil {
			log.Error("cannot restore the IP address", "ip", ip.String(), "err", err)
		}
	}
	a.changed()
	return a, nil
}

func serial(p l2.Port) string {
	mac := p.HardwareAddr()
	return fmt.Sprintf("%x", mac[:])
}

// Run exchanges data until ctx ends (nil) or the network port fails for good.
// beat is called while the exchange works, which includes that frames leave
// as long as a PLC is connected; it feeds the watchdog.
func (a *Adapter) Run(ctx context.Context, beat func()) error {
	var tx txCheck
	t := time.NewTicker(tick)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-a.mon.Failed():
			return fmt.Errorf("network port: %w", a.mon.Err())
		case <-t.C:
		}
		a.changed()
		a.mu.Lock()
		conn := a.conn
		a.mu.Unlock()
		var sent uint64
		for _, c := range a.dev.Stats().ARs {
			sent += c.Provider.Sent
		}
		if beat != nil && tx.alive(conn, sent, time.Now()) {
			beat()
		}
	}
}

// txCheck notices that the stack stopped sending although a PLC is connected.
type txCheck struct {
	conn, sent uint64
	moved      time.Time
}

// maxTxPause is longer than the longest cycle (512 ms) and watchdog time.
const maxTxPause = 2 * time.Second

func (c *txCheck) alive(conn, sent uint64, now time.Time) bool {
	if conn == 0 || conn != c.conn || sent != c.sent {
		c.conn, c.sent, c.moved = conn, sent, now
	}
	return now.Sub(c.moved) <= maxTxPause
}

// Close ends the PLC connection and stops the device.
func (a *Adapter) Close() {
	_ = a.dev.Close()
	_ = a.mux.Close()
}

// changed brings the image and the stack into line.
func (a *Adapter) changed() {
	select {
	case <-a.ready:
	default:
		return // a callback before New returned
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	before := a.im.Snapshot()
	var conn uint64
	run := false
	for _, ar := range a.dev.ARs() {
		if ar.Type == pnio.ARTypeIOCARSingle && ar.State == device.ARStateData && ar.CycleNanos > 0 {
			conn, run = ar.ID, ar.OutputStatus.Valid() && ar.OutputStatus.Running()
		}
	}
	a.setConn(conn, run)
	a.pullOutputs()
	a.pushInputs()
	if up := a.mon.LinkUp(); up != a.linkUp {
		a.linkUp = up
		if !up {
			a.linkDowns++
		}
		a.log.Warn("Ethernet link changed", "up", up)
	}
	if !same(before, a.im.Snapshot()) {
		a.notify()
	}
}

func (a *Adapter) setConn(conn uint64, run bool) {
	if conn != a.conn {
		now := time.Now()
		if a.conn != 0 {
			a.losses++
			a.lastLost = now
		}
		if conn != 0 {
			a.connects++
			a.lastConn = now
			a.mon.Reset()
		}
		a.conn = conn
	}
	a.im.SetConnection(conn, run)
}

func (a *Adapter) pullOutputs() {
	for n, name := range a.slots {
		if t, _ := catalog.ByName(name); t.Dir == catalog.Output {
			d, iops, ok := a.dev.Output(uint16(n), 1)
			a.im.SetOutput(n, d, ok && iops == pnio.IOxSGood)
		}
	}
}

func (a *Adapter) pushInputs() {
	for _, s := range a.im.Inputs(time.Now()) {
		iops := pnio.IOxSBad
		if s.Good {
			iops = pnio.IOxSGood
		}
		if err := a.dev.SetInput(uint16(s.Slot), 1, s.Data, iops); err != nil && !errors.Is(err, profinet.ErrClosed) {
			a.log.Error("input data", "slot", s.Slot, "err", err)
		}
	}
}

// same reports whether nothing changed that a subscriber waits for: the
// connection and the output slots.
func same(a, b image.Snapshot) bool {
	if a.Session != b.Session || a.Run != b.Run {
		return false
	}
	for n, v := range a.Slots {
		w := b.Slots[n]
		if v.Dir == catalog.Output && (v.Valid != w.Valid || string(v.Data) != string(w.Data)) {
			return false
		}
	}
	return true
}

// ---- callbacks of the stack

// PrmEnd runs before the device reports that it is ready. It drops the data
// of an earlier connection, so that the first frames the PLC evaluates cannot
// carry them, whatever the order of the other callbacks.
func (a *Adapter) PrmEnd(context.Context, device.ARInfo) error {
	<-a.ready
	a.mu.Lock()
	defer a.mu.Unlock()
	a.setConn(0, false)
	a.pushInputs()
	return nil
}

// StateChanged implements device.Handler.
func (a *Adapter) StateChanged(ar device.ARInfo, from, to device.ARState) {
	if ar.Type != pnio.ARTypeIOCARSingle { // an engineering tool reading records
		return
	}
	a.log.Info("PLC connection", "controller", ar.ControllerName, "from", from.String(), "to", to.String())
	if to == device.ARStateClosed {
		reason := "released by the PLC"
		if ar.CloseReason != 0 {
			reason = ar.CloseReason.String()
		}
		a.log.Warn("PLC connection ended", "reason", reason)
		a.mu.Lock()
		a.lostReason = reason
		a.mu.Unlock()
	}
	a.changed()
}

// NameChanged implements device.Handler.
func (a *Adapter) NameChanged(name string, permanent bool) {
	a.log.Info("station name set", "name", name, "permanent", permanent)
}

// Signal implements device.Handler ("flash LED" in TIA Portal).
func (a *Adapter) Signal() { a.log.Info("identification requested (flash LED)") }

func (a *Adapter) applyIP(s dcp.IPSuite, permanent bool) error {
	a.log.Info("IP address requested", "ip", s.String(), "permanent", permanent)
	if a.net.ApplyIP == nil {
		if s.Addr == a.net.IP.Addr && s.Mask == a.net.IP.Mask {
			return nil // the PLC confirms the address the interface has
		}
		return errors.New("manage_ip is off")
	}
	return a.net.ApplyIP(s)
}

// errInUse refuses a second PLC: the data of one image have one destination.
var errInUse = errors.New("another PLC is connected")

// authorize refuses a second PLC and allows everything else. It compares the
// configuration of the PLC with the plugged modules, to name the difference
// that TIA Portal only reports as a wrong module.
func (a *Adapter) authorize(_ context.Context, r device.Request) error {
	if r.Op != device.OpConnect || r.AR.Type != pnio.ARTypeIOCARSingle {
		return nil
	}
	<-a.ready
	if r.Replaces == nil {
		for _, ar := range a.dev.ARs() {
			if ar.Type == pnio.ARTypeIOCARSingle && ar.State != device.ARStateClosed {
				a.log.Warn("second PLC refused", "plc", r.AR.ControllerName, "connected", ar.ControllerName)
				return errInUse
			}
		}
	}
	diff := Mismatch(a.slots, r.Submodules)
	a.mu.Lock()
	a.mismatch = diff
	a.mu.Unlock()
	for _, d := range diff {
		a.log.Error("PLC configuration differs", "detail", d)
	}
	return nil
}

// Mismatch compares the configured modules with those a PLC expects.
func Mismatch(slots map[int]string, want []device.SubmoduleRef) []string {
	var out []string
	seen := map[int]bool{}
	for _, w := range want {
		n := int(w.Slot)
		if n == 0 || seen[n] {
			continue
		}
		seen[n] = true
		exp := catalog.NameOfIdent(w.ModuleIdent)
		have, ok := slots[n]
		if !ok {
			have = "nothing"
		}
		if exp != have {
			out = append(out, fmt.Sprintf("slot %d: PLC expects %s, configured is %s", n, exp, have))
		}
	}
	return out
}

// ---- backend of the local API

// Snapshot returns the process image.
func (a *Adapter) Snapshot() image.Snapshot { return a.im.Snapshot() }

// Write stores input data of an application and sends them.
func (a *Adapter) Write(owner, session uint64, data map[int][]byte) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if err := a.im.Write(owner, session, data, time.Now()); err != nil {
		return err
	}
	a.pushInputs()
	return nil
}

// Release ends the ownership of an application that disconnected.
func (a *Adapter) Release(owner uint64) {
	a.im.Release(owner)
	a.mu.Lock()
	defer a.mu.Unlock()
	a.pushInputs()
}

// Status is the diagnostic information of the adapter.
type Status struct {
	Version        string            `json:"version"`
	Interface      string            `json:"interface"`
	MAC            string            `json:"mac"`
	LinkUp         bool              `json:"link_up"`
	StationName    string            `json:"station_name"`
	IP             string            `json:"ip"`
	Slots          map[string]string `json:"slots"`
	Connected      bool              `json:"connected"`
	PLCRun         bool              `json:"plc_run"`
	PLCName        string            `json:"plc_name"`
	PLCAddress     string            `json:"plc_address"`
	PLCMAC         string            `json:"plc_mac"`
	CycleUS        int64             `json:"cycle_us"`
	WatchdogUS     int64             `json:"watchdog_us"`
	RxInterval     netport.Stats     `json:"rx_interval"`
	FramesReceived uint64            `json:"frames_received"`
	FramesSent     uint64            `json:"frames_sent"`
	FramesDropped  uint64            `json:"frames_dropped"`
	Connects       uint64            `json:"connects"`
	Losses         uint64            `json:"losses"`
	LinkDowns      uint64            `json:"link_downs"`
	LastLostReason string            `json:"last_lost_reason"`
	ConnectedSince *time.Time        `json:"connected_since,omitempty"`
	LastLost       *time.Time        `json:"last_lost,omitempty"`
	Mismatch       []string          `json:"config_mismatch,omitempty"`
	UptimeS        int64             `json:"uptime_s"`
}

// Status implements ipc.Backend.
func (a *Adapter) Status() any { return a.StatusInfo() }

// StatusInfo returns the diagnostic information.
func (a *Adapter) StatusInfo() Status {
	mac := a.mon.HardwareAddr()
	sn := a.im.Snapshot()
	s := Status{
		Version:   fmt.Sprintf("%d.%d.%d", catalog.VersionMajor, catalog.VersionMinor, catalog.VersionPatch),
		Interface: a.net.Name, MAC: net.HardwareAddr(mac[:]).String(), LinkUp: a.mon.LinkUp(),
		StationName: a.dev.StationName(), IP: a.dev.IP().String(), Slots: a.cfg.Slots,
		Connected: sn.Connected, PLCRun: sn.Run, UptimeS: int64(time.Since(a.start).Seconds()),
	}
	for _, ar := range a.dev.ARs() {
		if ar.CycleNanos == 0 {
			continue
		}
		s.PLCName, s.PLCMAC = ar.ControllerName, net.HardwareAddr(ar.ControllerMAC[:]).String()
		if ar.ControllerAddr != nil {
			s.PLCAddress = ar.ControllerAddr.String()
		}
		cycle := time.Duration(ar.CycleNanos)
		s.CycleUS = cycle.Microseconds()
		out := time.Duration(ar.SendClockFactor) * time.Duration(ar.ReductionRatio) * 31250 * time.Nanosecond
		s.WatchdogUS = (time.Duration(ar.DataHoldFactor) * out).Microseconds()
		s.RxInterval = a.mon.Stats(out)
	}
	for _, c := range a.dev.Stats().ARs {
		s.FramesReceived += c.Consumer.Received
		s.FramesSent += c.Provider.Sent
		s.FramesDropped += c.Consumer.Stale + c.Consumer.Malformed + c.Consumer.WrongSource + c.Consumer.Invalid
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	s.Connects, s.Losses, s.LinkDowns, s.LastLostReason, s.Mismatch = a.connects, a.losses, a.linkDowns, a.lostReason, a.mismatch
	if a.conn != 0 {
		t := a.lastConn
		s.ConnectedSince = &t
	}
	if !a.lastLost.IsZero() {
		t := a.lastLost
		s.LastLost = &t
	}
	return s
}
