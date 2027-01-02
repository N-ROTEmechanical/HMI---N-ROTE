// Command nrote-plcsim is a simulated PLC on a real Ethernet port. It measures
// the exchange with an N-ROTE Connect device, for example between two
// Raspberry Pis, before a Siemens PLC is at hand.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"time"

	"github.com/otfabric/go-profinet/controller"
	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/l2/osport"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netcfg"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netport"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/plcsim"
)

func main() {
	iface := flag.String("i", "", "network interface (required)")
	name := flag.String("name", "nrote-connect", "station name of the device")
	ip := flag.String("ip", "", "address to assign to the device, such as 192.168.0.20/24; empty leaves its own")
	setName := flag.String("set-name", "", "first give this MAC address the station name")
	cycle := flag.Int("cycle", 8, "cycle in ms: 2, 4, 8, 16, ...")
	wd := flag.Int("watchdog", 3, "accepted missed cycles")
	d := flag.Duration("t", 30*time.Second, "duration of the measurement")
	flag.Parse()
	if *iface == "" {
		flag.Usage()
		os.Exit(2)
	}
	if err := run(*iface, *name, *ip, *setName, *cycle, *wd, *d); err != nil {
		log.Fatal(err)
	}
}

func run(iface, name, ip, setName string, cycle, wd int, d time.Duration) error {
	port, err := osport.Open(iface, osport.Options{})
	if err != nil {
		return err
	}
	mon := netport.Wrap(port, iface)
	mux := l2.NewMux(mon)
	defer func() { _ = mux.Close(); _ = port.Close() }()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if setName != "" {
		if err := assignName(ctx, mux, setName, name); err != nil {
			return err
		}
	}
	cfg := plcsim.Config{Mux: mux, Slots: catalog.DefaultSlots(), StationName: name, CycleMS: cycle,
		WatchdogCycles: wd, Program: time.Duration(max(cycle, 2)) * time.Millisecond}
	if ip != "" {
		if cfg.AssignIP, err = netcfg.Suite(ip, ""); err != nil {
			return err
		}
	}
	p, err := plcsim.New(cfg)
	if err != nil {
		return err
	}
	defer p.Close()
	wctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	if err := p.Device().WaitState(wctx, controller.StateRunning); err != nil {
		_, last := p.Device().State()
		return fmt.Errorf("no connection to %q: %w (last error: %v)", name, err, last)
	}
	log.Printf("connected, measuring %v at %d ms", d, cycle)
	time.Sleep(time.Second) // start-up is not part of the measurement
	mon.Reset()
	rctx, cancelRun := context.WithTimeout(ctx, d)
	defer cancelRun()
	p.Run(rctx)
	n, p50, p95, p99, mx := p.RoundTrip()
	st := p.Device().Stats()
	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"cycle_ms": cycle, "watchdog_cycles": wd, "duration_s": d.Seconds(),
		"rx_interval":   mon.Stats(time.Duration(cycle) * time.Millisecond),
		"round_trip_us": map[string]int64{"samples": int64(n), "p50": p50, "p95": p95, "p99": p99, "max": mx},
		"controller":    st,
	})
}

func assignName(ctx context.Context, mux *l2.Mux, mac, name string) error {
	c, err := controller.New(controller.Config{Mux: mux, StationName: "plc-sim-setup"})
	if err != nil {
		return err
	}
	defer func() { _ = c.Close() }()
	found, err := c.DCP().Identify(ctx, dcp.FilterAll(), dcp.IdentifyOptions{Wait: 2 * time.Second})
	if err != nil {
		return err
	}
	for _, f := range found {
		log.Printf("found %v name=%q vendor=0x%04X device=0x%04X", f.MAC, f.NameOfStation, f.VendorID, f.DeviceID)
		if f.MAC.String() == mac {
			return c.DCP().SetName(ctx, f.MAC, name, true)
		}
	}
	return fmt.Errorf("no PROFINET device with MAC address %s", mac)
}
