// Command nrote-scan lists the PROFINET stations on an Ethernet port and reads
// their order number, serial number and firmware (I&M0). It writes nothing to
// a station: no name, no address, no program.
//
// A station only answers the second part when this computer has an address in
// its network. With -read the port gets a temporary one, which is removed.
package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"strings"
	"time"

	"github.com/otfabric/go-profinet/controller"
	"github.com/otfabric/go-profinet/dcp"
	"github.com/otfabric/go-profinet/l2"
	"github.com/otfabric/go-profinet/l2/osport"
	"github.com/otfabric/go-profinet/pnio"
	"github.com/otfabric/go-profinet/rpc"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/netcfg"
)

type station struct {
	dcp.Identity
	OrderID  string `json:"order_id,omitempty"`
	Serial   string `json:"serial,omitempty"`
	Hardware uint16 `json:"hardware,omitempty"`
	Firmware string `json:"firmware,omitempty"`
	Error    string `json:"read_error,omitempty"`
}

func main() {
	iface := flag.String("i", "eth0", "network interface")
	read := flag.Bool("read", false, "also read order number and firmware; needs root")
	wait := flag.Duration("wait", 3*time.Second, "how long to collect answers")
	flag.Parse()
	if err := run(*iface, *read, *wait); err != nil {
		log.Fatal(err)
	}
}

func run(iface string, read bool, wait time.Duration) error {
	port, err := osport.Open(iface, osport.Options{})
	if err != nil {
		return err
	}
	mux := l2.NewMux(port)
	defer func() { _ = mux.Close(); _ = port.Close() }()
	c, err := dcp.NewClient(mux, dcp.ClientOptions{})
	if err != nil {
		return err
	}
	defer func() { _ = c.Close() }()
	ctx := context.Background()
	found, err := c.Identify(ctx, dcp.FilterAll(), dcp.IdentifyOptions{Wait: wait})
	if err != nil {
		return err
	}
	out := make([]station, len(found))
	for i, f := range found {
		out[i].Identity = f
		if read {
			if err := out[i].readIM0(ctx, iface, found); err != nil {
				out[i].Error = err.Error()
			}
		}
	}
	e := json.NewEncoder(os.Stdout)
	e.SetIndent("", "  ")
	return e.Encode(out)
}

func (s *station) readIM0(ctx context.Context, iface string, all []dcp.Identity) error {
	dst := s.IP.Addr
	if !dst.Is4() || dst.IsUnspecified() {
		return errors.New("the station has no IP address")
	}
	src, err := freeAddr(s.IP, all)
	if err != nil {
		return err
	}
	// Single-address routes, so that the rest of the network stays as it is.
	if err := ip("addr", "add", src.String()+"/32", "dev", iface); err != nil {
		return err
	}
	defer func() { _ = ip("addr", "del", src.String()+"/32", "dev", iface) }()
	if err := ip("route", "add", dst.String()+"/32", "dev", iface, "src", src.String()); err != nil {
		return err
	}
	defer func() { _ = ip("route", "del", dst.String()+"/32", "dev", iface) }()

	conn, err := netcfg.Listen(iface)(ctx, "udp4", src.String()+":0")
	if err != nil {
		return err
	}
	cl := rpc.NewClient(conn, true, rpc.ClientOptions{})
	defer func() { _ = cl.Close() }()
	instance := uint16(1)
	if s.HasInstance {
		instance = s.Instance
	}
	r, err := controller.NewRecordClientWith(cl, &net.UDPAddr{IP: dst.AsSlice(), Port: 34964},
		pnio.ObjectUUID(instance, s.DeviceID, s.VendorID),
		controller.RecordClientOptions{Allowed: &controller.Allowlist{Operations: []controller.Operation{controller.OpReadImplicit}}})
	if err != nil {
		return err
	}
	// The access point is slot 0 of a device and slot 1 of a Siemens CPU.
	var errs []error
	for _, slot := range []uint16{0, 1} {
		rctx, cancel := context.WithTimeout(ctx, 5*time.Second)
		m, err := r.ReadIM0(rctx, rpc.UUID{}, slot, 1)
		cancel()
		if err != nil {
			errs = append(errs, fmt.Errorf("slot %d: %w", slot, err))
			continue
		}
		s.OrderID, s.Serial = strings.TrimSpace(m.OrderID), strings.TrimSpace(m.SerialNumber)
		s.Hardware, s.Firmware = m.HardwareRevision, fmt.Sprint(m.SoftwareRevision)
		return nil
	}
	return errors.Join(errs...)
}

// freeAddr picks an address of the subnet that no station uses, from the top.
func freeAddr(s dcp.IPSuite, all []dcp.Identity) (netip.Addr, error) {
	a, m := s.Addr.As4(), s.Mask.As4()
	mask := binary.BigEndian.Uint32(m[:])
	first := binary.BigEndian.Uint32(a[:]) & mask
	used := map[netip.Addr]bool{s.Gateway: true}
	for _, d := range all {
		used[d.IP.Addr] = true
	}
	for n := (first | ^mask) - 1; n > first; n-- {
		var b [4]byte
		binary.BigEndian.PutUint32(b[:], n)
		if c := netip.AddrFrom4(b); !used[c] {
			return c, nil
		}
	}
	return netip.Addr{}, fmt.Errorf("no free address in %v", s)
}

func ip(args ...string) error {
	out, err := exec.Command("ip", args...).CombinedOutput()
	if err != nil {
		return fmt.Errorf("ip %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(string(out)))
	}
	return nil
}
