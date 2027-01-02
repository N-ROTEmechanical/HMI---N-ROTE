package adapter

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/device"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/vnet"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/config"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/demo32"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/image"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/ipc"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netcfg"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/plcsim"
)

const devIP = "192.168.0.20"

type bench struct {
	t    *testing.T
	net  *vnet.Network
	dev  *plcsim.Node
	a    *Adapter
	srv  *ipc.Server
	path string
	plc  *plcsim.PLC
	stop context.CancelFunc
}

// newBench runs the adapter with its socket on a virtual network.
func newBench(t *testing.T, name string) *bench {
	t.Helper()
	return newBenchAt(t, name, devIP, t.TempDir())
}

func newBenchAt(t *testing.T, name, ip, state string) *bench {
	t.Helper()
	b := &bench{t: t, net: vnet.New(1), path: filepath.Join(t.TempDir(), "s")}
	t.Cleanup(func() { _ = b.net.Close() })
	b.startAdapter(name, ip, state)
	return b
}

func (b *bench) startAdapter(name, ip, state string) {
	b.t.Helper()
	n, err := plcsim.NewNode(b.net, 10, ip)
	if err != nil {
		b.t.Fatal(err)
	}
	b.dev = n
	cfg := config.Default()
	cfg.StationName, cfg.AppTimeoutMS, cfg.StateDir = name, 200, state
	var suite dcp.IPSuite
	if ip != "" {
		suite, _ = netcfg.Suite(ip+"/24", "")
	}
	nw := Network{Name: "sim", Port: n.Port, IP: suite}
	nw.Listen = func(mux *l2.Mux) (device.ListenPacketFunc, error) {
		st, err := n.Stack(mux)
		if err != nil {
			return nil, err
		}
		b.t.Cleanup(func() { _ = st.Close() })
		return st.ListenPacket, nil
	}
	nw.ApplyIP = func(s dcp.IPSuite) error { return n.SetAddr(s.Addr, s.Mask, s.Gateway) }
	b.a, err = New(cfg, nw, slog.New(slog.NewTextHandler(io.Discard, nil)), func() {
		if b.srv != nil {
			b.srv.Notify()
		}
	})
	if err != nil {
		b.t.Fatal(err)
	}
	if b.srv == nil {
		if b.srv, err = ipc.Listen(b.path, b.a); err != nil {
			b.t.Fatal(err)
		}
		b.t.Cleanup(b.srv.Close)
	}
	ctx, cancel := context.WithCancel(context.Background())
	b.stop = cancel
	a := b.a
	go func() { _ = a.Run(ctx, nil) }()
	b.t.Cleanup(func() { cancel(); a.Close() })
}

func (b *bench) startPLC(name string, assign dcp.IPSuite) *plcsim.PLC {
	b.t.Helper()
	return b.startPLCAt(1, "192.168.0.1", name, assign)
}

func (b *bench) startPLCAt(mac byte, ip, name string, assign dcp.IPSuite) *plcsim.PLC {
	b.t.Helper()
	n, err := plcsim.NewNode(b.net, mac, ip)
	if err != nil {
		b.t.Fatal(err)
	}
	mux := l2.NewMux(n.Port)
	st, err := n.Stack(mux)
	if err != nil {
		b.t.Fatal(err)
	}
	p, err := plcsim.New(plcsim.Config{Mux: mux, Listen: st.ListenPacket, StationName: name, AssignIP: assign,
		Slots: map[int]string{1: "STATUS", 2: "IN_32B", 3: "OUT_32B"}, CycleMS: 8, WatchdogCycles: 6, Program: 5 * time.Millisecond})
	if err != nil {
		b.t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	go p.Run(ctx)
	b.t.Cleanup(func() { cancel(); p.Close() })
	b.plc = p
	return p
}

func wait(t *testing.T, what string, f func() bool) {
	t.Helper()
	for end := time.Now().Add(10 * time.Second); time.Now().Before(end); time.Sleep(2 * time.Millisecond) {
		if f() {
			return
		}
	}
	t.Fatalf("timeout: %s", what)
}

// app is a client of the local API, as the Python SDK.
type app struct {
	t *testing.T
	c net.Conn
	r *bufio.Reader
}

type reply struct {
	Ev, Code  string
	Session   uint64
	Connected bool
	Run       bool
	Slots     map[string]struct {
		Valid bool
		Data  string
	}
}

func dial(t *testing.T, path string) *app {
	t.Helper()
	c, err := net.Dial("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	a := &app{t, c, bufio.NewReader(c)}
	if h := a.next(); h.Ev != "hello" {
		t.Fatalf("%+v", h)
	}
	return a
}

func (a *app) next() (r reply) {
	a.t.Helper()
	_ = a.c.SetReadDeadline(time.Now().Add(5 * time.Second))
	l, err := a.r.ReadBytes('\n')
	if err == nil {
		err = json.Unmarshal(l, &r)
	}
	if err != nil {
		a.t.Fatal(err)
	}
	return r
}

func (a *app) do(m map[string]any) reply {
	a.t.Helper()
	b, _ := json.Marshal(m)
	if _, err := a.c.Write(append(b, '\n')); err != nil {
		a.t.Fatal(err)
	}
	return a.next()
}

func (a *app) write(session uint64, t demo32.ToPLC) reply {
	a.t.Helper()
	return a.do(map[string]any{"op": "write", "session": session, "data": map[string]string{"2": hex.EncodeToString(t.Encode())}})
}

func (a *app) fromPLC() (demo32.ToPi, reply) {
	a.t.Helper()
	r := a.do(map[string]any{"op": "read"})
	b, _ := hex.DecodeString(r.Slots["3"].Data)
	return demo32.DecodeToPi(b), r
}

// connected waits for the PLC and returns the session.
func (a *app) connected() uint64 {
	a.t.Helper()
	var r reply
	wait(a.t, "PLC connection", func() bool { _, r = a.fromPLC(); return r.Connected && r.Slots["3"].Valid })
	return r.Session
}

func TestExchange32Bytes(t *testing.T) {
	b := newBench(t, "nrote-1")
	p := b.startPLC("nrote-1", dcp.IPSuite{})
	a := dial(t, b.path)
	se := a.connected()
	out := demo32.ToPLC{Version: 1, CmdSeq: 5, Real: 3.25, DInt: -123456, Bytes: [12]byte{1, 0, 255}}
	if r := a.write(se, out); r.Ev != "ok" {
		t.Fatalf("%+v", r)
	}
	var in demo32.ToPi
	wait(t, "echo from the PLC", func() bool { a.write(se, out); in, _ = a.fromPLC(); return in.DInt == out.DInt })
	if in.Real != out.Real || in.Bytes != out.Bytes || in.AckSeq != 5 || in.AckResult != demo32.ResultNotExecuted {
		t.Fatalf("%+v", in)
	}
	out.CmdCode, out.CmdSeq = 1, 6
	wait(t, "command", func() bool { a.write(se, out); in, _ = a.fromPLC(); return in.AckSeq == 6 })
	if got := p.Executed(); in.AckResult != demo32.ResultOK || len(got) != 1 || got[0] != 1 {
		t.Fatalf("%+v %v", in, got)
	}
	s := b.a.StatusInfo()
	if !s.Connected || !s.PLCRun || s.CycleUS != 8000 || s.PLCName != "plc-sim" || s.FramesReceived == 0 || s.RxInterval.Samples == 0 {
		t.Fatalf("status %+v", s)
	}
}

// The application keeps a command pending while the cable is unplugged.
func TestStartIsNotRepeatedAfterInterruption(t *testing.T) {
	b := newBench(t, "nrote-1")
	p := b.startPLC("nrote-1", dcp.IPSuite{})
	a := dial(t, b.path)
	se := a.connected()
	out := demo32.ToPLC{Version: 1, CmdSeq: 1}
	wait(t, "baseline", func() bool { a.write(se, out); in, _ := a.fromPLC(); return in.AckSeq == 1 })
	b.dev.Port.SetLinkUp(false)
	wait(t, "loss", func() bool { _, r := a.fromPLC(); return !r.Connected && !r.Slots["3"].Valid })
	out.CmdCode, out.CmdSeq = 1, 2 // pressed during the interruption
	if r := a.write(se, out); r.Code != "stale_session" {
		t.Fatalf("%+v", r)
	}
	b.dev.Port.SetLinkUp(true)
	se2 := a.connected()
	if r := a.write(se, out); r.Code != "stale_session" || r.Session != se2 {
		t.Fatalf("session %d: %+v", se2, r)
	}
	// Even an application that ignores the rule and sends the pending
	// command in the new session does not start the machine.
	wait(t, "recovery", func() bool { a.write(se2, out); in, _ := a.fromPLC(); return in.AckSeq == 2 })
	if in, _ := a.fromPLC(); in.AckResult != demo32.ResultNotExecuted || len(p.Executed()) != 0 {
		t.Fatalf("old command executed: %+v %v", in, p.Executed())
	}
	if s := b.a.StatusInfo(); s.Connects != 2 || s.Losses != 1 || s.LinkDowns != 1 {
		t.Fatalf("%+v", s)
	}
}

func TestStoppedApplicationAndPLCStop(t *testing.T) {
	b := newBench(t, "nrote-1")
	p := b.startPLC("nrote-1", dcp.IPSuite{})
	a := dial(t, b.path)
	se := a.connected()
	good := func(slot uint16) bool { _, s, ok := p.Device().Input(slot, 1); return ok && s == 0x80 }
	wait(t, "fresh data", func() bool { a.write(se, demo32.ToPLC{Version: 1}); return good(2) })
	wait(t, "stale data marked bad", func() bool { return !good(2) })
	if st, _, _ := p.Device().Input(1, 1); !good(1) || st[5] != byte(image.ErrorStale) {
		t.Fatalf("status module % x", st)
	}
	p.Device().SetRun(false)
	wait(t, "PLC stop", func() bool { _, r := a.fromPLC(); return r.Connected && !r.Run && !r.Slots["3"].Valid })
	// A command given before or during STOP is refused after the return to RUN.
	_, r := a.fromPLC()
	if w := a.write(se, demo32.ToPLC{Version: 1, CmdSeq: 1, CmdCode: 1}); w.Code != "stale_session" {
		t.Fatalf("command from before the stop: %+v", w)
	}
	if w := a.write(r.Session, demo32.ToPLC{Version: 1}); w.Ev != "ok" {
		t.Fatalf("data during the stop: %+v", w)
	}
	p.Device().SetRun(true)
	a.connected()
	if w := a.write(r.Session, demo32.ToPLC{Version: 1, CmdSeq: 1, CmdCode: 1}); w.Code != "stale_session" {
		t.Fatalf("command from the stop: %+v", w)
	}
	_ = a.c.Close()
	wait(t, "closed application", func() bool { s, _, _ := p.Device().Input(1, 1); return s[5] == byte(image.ErrorNoApp) })
}

// What TIA Portal does with a new device: find it, name it, assign an address.
func TestCommissioningAndRestart(t *testing.T) {
	state := t.TempDir()
	b := newBenchAt(t, "", "", state)
	suite, _ := netcfg.Suite(devIP+"/24", "")
	p := b.startPLC("panel-1", suite)
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	d := p.Controller().DCP()
	found, err := d.Identify(ctx, dcp.FilterAll(), dcp.IdentifyOptions{Wait: 500 * time.Millisecond})
	if err != nil || len(found) != 1 || found[0].VendorID != 0xF000 || found[0].DeviceID != 0x0C01 || found[0].NameOfStation != "" {
		t.Fatalf("%+v %v", found, err)
	}
	if err := d.SetName(ctx, b.dev.Port.HardwareAddr(), "panel-1", true); err != nil {
		t.Fatal(err)
	}
	wait(t, "connection with the assigned address", func() bool { return b.a.StatusInfo().PLCRun })
	if s := b.a.StatusInfo(); s.StationName != "panel-1" || !strings.HasPrefix(s.IP, devIP) {
		t.Fatalf("%+v", s)
	}
	b.stop()
	b.a.Close()
	_ = b.dev.Port.Close()
	b.startAdapter("", "", state)
	if n := b.a.StatusInfo().StationName; n != "panel-1" {
		t.Fatalf("name after the restart: %q", n)
	}
	wait(t, "reconnection after the restart", func() bool { return b.a.StatusInfo().PLCRun })
}

func TestSecondPLCIsRefused(t *testing.T) {
	b := newBench(t, "nrote-1")
	b.startPLC("nrote-1", dcp.IPSuite{})
	a := dial(t, b.path)
	se := a.connected()
	p2 := b.startPLCAt(2, "192.168.0.2", "nrote-1", dcp.IPSuite{})
	wait(t, "refusal", func() bool { _, err := p2.Device().State(); return err != nil })
	time.Sleep(300 * time.Millisecond)
	if _, r := a.fromPLC(); r.Session != se || !r.Run {
		t.Fatalf("first PLC disturbed: %+v", r)
	}
	if b.a.StatusInfo().Connects != 1 {
		t.Fatal("second PLC connected")
	}
}

func TestMismatch(t *testing.T) {
	refs := []device.SubmoduleRef{{Slot: 0, ModuleIdent: 0x100}, {Slot: 2, ModuleIdent: 0x2110}, {Slot: 5, ModuleIdent: 0x1101}, {Slot: 3, ModuleIdent: 0x2220}}
	got := Mismatch(map[int]string{1: "STATUS", 2: "IN_32B", 3: "OUT_32B"}, refs)
	if len(got) != 2 || got[0] != "slot 2: PLC expects IN_16B, configured is IN_32B" || got[1] != "slot 5: PLC expects DI_8, configured is nothing" {
		t.Fatalf("%q", got)
	}
}

func TestBadClientsDoNotStopTheExchange(t *testing.T) {
	b := newBench(t, "nrote-1")
	b.startPLC("nrote-1", dcp.IPSuite{})
	a := dial(t, b.path)
	a.connected()
	slow := dial(t, b.path) // subscribes and never reads
	_ = slow.do(map[string]any{"op": "subscribe", "interval_ms": 1})
	for _, l := range []string{"not json", `{"op":"fly"}`, `{"op":"write","session":1}`, `{"op":"write","data":{"x":"00"}}`, `{"op":"write","data":{"2":"zz"}}`, `{"op":"subscribe","interval_ms":-1}`} {
		if _, err := a.c.Write([]byte(l + "\n")); err != nil {
			t.Fatal(err)
		}
		if r := a.next(); r.Ev != "error" || r.Code != "bad_request" {
			t.Fatalf("%s: %+v", l, r)
		}
	}
	before := b.a.StatusInfo()
	time.Sleep(500 * time.Millisecond)
	after := b.a.StatusInfo()
	if after.Losses != 0 || after.FramesSent < before.FramesSent+40 {
		t.Fatalf("exchange disturbed: %d -> %d", before.FramesSent, after.FramesSent)
	}
	if _, err := ipc.Listen(b.path, b.a); err == nil {
		t.Fatal("second instance accepted")
	}
}
