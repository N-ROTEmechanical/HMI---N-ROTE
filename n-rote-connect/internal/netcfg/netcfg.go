// Package netcfg reads and changes the IPv4 address of the PROFINET port with
// the ip command (iproute2). It needs CAP_NET_ADMIN and nothing else.
package netcfg

import (
	"context"
	"fmt"
	"math/bits"
	"net"
	"net/netip"
	"os/exec"
	"strings"
	"syscall"
	"time"

	"github.com/otfabric/go-profinet/dcp"
)

// Suite converts a CIDR address and a gateway ("" for none).
func Suite(cidr, gateway string) (dcp.IPSuite, error) {
	p, err := netip.ParsePrefix(cidr)
	if err != nil {
		return dcp.IPSuite{}, err
	}
	s := dcp.IPSuite{Addr: p.Addr(), Gateway: netip.IPv4Unspecified()}
	s.Mask, _ = netip.AddrFromSlice(net.CIDRMask(p.Bits(), 32))
	if gateway != "" {
		if s.Gateway, err = netip.ParseAddr(gateway); err != nil {
			return dcp.IPSuite{}, err
		}
	}
	return s, nil
}

// Current returns the first IPv4 address of the interface.
func Current(iface string) (dcp.IPSuite, bool) {
	none := dcp.IPSuite{Addr: netip.IPv4Unspecified(), Mask: netip.IPv4Unspecified(), Gateway: netip.IPv4Unspecified()}
	ifi, err := net.InterfaceByName(iface)
	if err != nil {
		return none, false
	}
	addrs, _ := ifi.Addrs()
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil {
			ones, _ := n.Mask.Size()
			s, err := Suite(fmt.Sprintf("%s/%d", n.IP.To4(), ones), "")
			return s, err == nil
		}
	}
	return none, false
}

// Up sets the interface up, which nobody else does for a port that is not
// managed by NetworkManager.
func Up(iface string) error { return run("link", "set", "dev", iface, "up") }

// prefixLen returns the prefix length of a contiguous mask.
func prefixLen(mask netip.Addr) (int, error) {
	if !mask.Is4() {
		return 0, fmt.Errorf("subnet mask %v is no IPv4 mask", mask)
	}
	b := mask.As4()
	v := uint32(b[0])<<24 | uint32(b[1])<<16 | uint32(b[2])<<8 | uint32(b[3])
	n := bits.LeadingZeros32(^v)
	if bits.OnesCount32(v) != n {
		return 0, fmt.Errorf("subnet mask %v is not contiguous", mask)
	}
	return n, nil
}

// Commands returns the ip commands that give the interface the suite.
// An unset address (0.0.0.0) removes the IPv4 addresses.
func Commands(iface string, s dcp.IPSuite) ([][]string, error) {
	flush := []string{"-4", "addr", "flush", "dev", iface, "scope", "global"}
	if !s.Addr.IsValid() || s.Addr.IsUnspecified() {
		return [][]string{flush}, nil
	}
	n, err := prefixLen(s.Mask)
	if err != nil {
		return nil, err
	}
	if n == 0 || !s.Addr.Is4() || s.Addr.IsMulticast() || s.Addr.IsLoopback() {
		return nil, fmt.Errorf("address %v/%d cannot be used", s.Addr, n)
	}
	cmds := [][]string{flush, {"-4", "addr", "add", fmt.Sprintf("%v/%d", s.Addr, n), "broadcast", "+", "dev", iface}}
	// PLCs send their own or the device's address when there is no router.
	// The high metric keeps the default route of another interface.
	if s.Gateway.IsValid() && !s.Gateway.IsUnspecified() && s.Gateway != s.Addr &&
		netip.PrefixFrom(s.Addr, n).Masked().Contains(s.Gateway) {
		cmds = append(cmds, []string{"-4", "route", "replace", "default", "via", s.Gateway.String(), "dev", iface, "metric", "1000"})
	}
	return cmds, nil
}

// Same reports whether both suites configure the interface alike. A gateway
// equal to the address means that there is none.
func Same(a, b dcp.IPSuite) bool {
	gw := func(s dcp.IPSuite) netip.Addr {
		if !s.Gateway.IsValid() || s.Gateway.IsUnspecified() || s.Gateway == s.Addr {
			return netip.IPv4Unspecified()
		}
		return s.Gateway
	}
	return a.Addr == b.Addr && a.Mask == b.Mask && gw(a) == gw(b)
}

// Listen opens UDP sockets that only see the interface, so that PROFINET
// cannot be reached through Wi-Fi. It needs CAP_NET_RAW.
func Listen(iface string) func(context.Context, string, string) (net.PacketConn, error) {
	lc := net.ListenConfig{Control: func(_, _ string, c syscall.RawConn) error {
		var err error
		if e := c.Control(func(fd uintptr) { err = syscall.BindToDevice(int(fd), iface) }); e != nil {
			return e
		}
		return err
	}}
	return lc.ListenPacket
}

// Apply gives the interface the suite. When the new address is refused, the
// previous one returns.
func Apply(iface string, s dcp.IPSuite) error {
	cmds, err := Commands(iface, s)
	if err != nil {
		return err
	}
	old, had := Current(iface)
	for i, c := range cmds {
		if err := run(c...); err != nil {
			if back, e := Commands(iface, old); i == 1 && had && e == nil {
				_ = run(back[1]...)
			}
			return err
		}
	}
	return nil
}

func run(args ...string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "ip", args...).CombinedOutput()
	if err != nil {
		return fmt.Errorf("ip %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(string(out)))
	}
	return nil
}
