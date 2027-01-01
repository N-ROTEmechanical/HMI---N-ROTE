// Command nrote-profinet is the PROFINET adapter of N-ROTE Connect.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/device"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/l2/osport"
	"github.com/otfabric/go-profinet/vnet"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/adapter"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/config"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/ipc"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/netcfg"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/plcsim"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/sdnotify"
)

func main() {
	path := flag.String("config", "/etc/nrote-connect/profinet.json", "configuration file")
	check := flag.Bool("check", false, "check the configuration and exit")
	sim := flag.Bool("sim", false, "run with a simulated PLC on a virtual network: no hardware, no privileges")
	socket := flag.String("socket", "", "socket path, overrides the configuration")
	debug := flag.Bool("debug", false, "log the PROFINET stack in detail")
	version := flag.Bool("version", false, "print the version")
	flag.Parse()
	if *version {
		fmt.Printf("nrote-profinet %d.%d.%d\n", catalog.VersionMajor, catalog.VersionMinor, catalog.VersionPatch)
		return
	}
	level := slog.LevelInfo
	if *debug {
		level = slog.LevelDebug
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: level}))
	if err := run(*path, *socket, *check, *sim, log); err != nil {
		log.Error("stopped", "err", err)
		os.Exit(1)
	}
}

func run(path, socket string, check, sim bool, log *slog.Logger) error {
	cfg, err := config.Load(path)
	if sim && errors.Is(err, os.ErrNotExist) {
		cfg, err = config.Default(), nil
	}
	if err != nil {
		return err
	}
	if check {
		fmt.Println("configuration is valid")
		return nil
	}
	if socket != "" {
		cfg.Socket = socket
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var n adapter.Network
	if sim {
		cfg.StateDir = ""
		if cfg.StationName == "" {
			cfg.StationName = "nrote-sim"
		}
		if n, err = simulation(ctx, cfg); err != nil {
			return err
		}
		log.Warn("SIMULATION: the PLC is simulated, nothing is sent to the network")
	} else if n, err = ethernet(cfg, log); err != nil {
		return err
	}
	defer func() { _ = n.Port.Close() }()

	var srv atomic.Pointer[ipc.Server]
	a, err := adapter.New(cfg, n, log, func() {
		if s := srv.Load(); s != nil {
			s.Notify()
		}
	})
	if err != nil {
		return err
	}
	defer a.Close()
	s, err := ipc.Listen(cfg.Socket, a)
	if err != nil {
		return err
	}
	srv.Store(s)
	defer s.Close()

	st := a.StatusInfo()
	log.Info("running", "version", st.Version, "interface", st.Interface, "mac", st.MAC, "station", st.StationName, "ip", st.IP, "socket", cfg.Socket)
	sdnotify.Send("READY=1")
	defer sdnotify.Send("STOPPING=1")
	every, last := sdnotify.WatchdogInterval(), time.Time{}
	err = a.Run(ctx, func() {
		if every > 0 && time.Since(last) >= every {
			last = time.Now()
			sdnotify.Send("WATCHDOG=1")
		}
	})
	log.Info("shutting down")
	return err
}

func ethernet(cfg config.Config, log *slog.Logger) (adapter.Network, error) {
	if cfg.ManageIP {
		if err := netcfg.Up(cfg.Interface); err != nil {
			return adapter.Network{}, err
		}
	}
	cur, _ := netcfg.Current(cfg.Interface)
	if cfg.ManageIP && cfg.IP.Address != "" {
		want, err := netcfg.Suite(cfg.IP.Address, cfg.IP.Gateway)
		if err != nil {
			return adapter.Network{}, err
		}
		if !cur.Addr.IsValid() || cur.Addr.IsUnspecified() {
			if err := netcfg.Apply(cfg.Interface, want); err != nil {
				return adapter.Network{}, err
			}
			cur = want
		}
	}
	p, err := osport.Open(cfg.Interface, osport.Options{})
	if err != nil {
		return adapter.Network{}, fmt.Errorf("interface %s: %w", cfg.Interface, err)
	}
	n := adapter.Network{Name: cfg.Interface, Port: p, IP: cur,
		Listen: func(*l2.Mux) (device.ListenPacketFunc, error) { return netcfg.Listen(cfg.Interface), nil }}
	if cfg.ManageIP {
		var mu sync.Mutex
		applied := cur
		n.ApplyIP = func(s dcp.IPSuite) error {
			mu.Lock()
			defer mu.Unlock()
			if have, ok := netcfg.Current(cfg.Interface); ok && have.Addr == s.Addr && have.Mask == s.Mask && netcfg.Same(applied, s) {
				return nil // the PLC confirms the address at every start
			}
			err := netcfg.Apply(cfg.Interface, s)
			if err == nil {
				applied = s
			}
			log.Info("IP address changed", "ip", s.String(), "err", err)
			return err
		}
	}
	return n, nil
}

// simulation returns a port on a virtual network with a simulated PLC.
func simulation(ctx context.Context, cfg config.Config) (adapter.Network, error) {
	slots, err := cfg.SlotMap()
	if err != nil {
		return adapter.Network{}, err
	}
	net := vnet.New(1)
	dev, err := plcsim.NewNode(net, 10, "192.168.0.20")
	if err != nil {
		return adapter.Network{}, err
	}
	plc, err := plcsim.NewNode(net, 1, "192.168.0.1")
	if err != nil {
		return adapter.Network{}, err
	}
	mux := l2.NewMux(plc.Port)
	st, err := plc.Stack(mux)
	if err != nil {
		return adapter.Network{}, err
	}
	p, err := plcsim.New(plcsim.Config{Mux: mux, Listen: st.ListenPacket, Slots: slots, StationName: cfg.StationName,
		CycleMS: 8, WatchdogCycles: 6, Program: 10 * time.Millisecond})
	if err != nil {
		return adapter.Network{}, err
	}
	go p.Run(ctx)
	suite, err := netcfg.Suite("192.168.0.20/24", "")
	return adapter.Network{Name: "sim", Port: dev.Port, IP: suite, Listen: func(m *l2.Mux) (device.ListenPacketFunc, error) {
		s, err := dev.Stack(m)
		if err != nil {
			return nil, err
		}
		return s.ListenPacket, nil
	}}, err
}
