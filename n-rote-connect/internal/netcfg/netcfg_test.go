package netcfg

import (
	"net/netip"
	"strings"
	"testing"

	"github.com/otfabric/go-profinet/dcp"
)

func TestCommands(t *testing.T) {
	text := func(s dcp.IPSuite) string {
		c, err := Commands("eth0", s)
		if err != nil {
			return "error"
		}
		var l []string
		for _, v := range c {
			l = append(l, strings.Join(v, " "))
		}
		return strings.Join(l, "; ")
	}
	const flush = "-4 addr flush dev eth0 scope global"
	a, _ := Suite("192.168.0.20/24", "192.168.0.1")
	own, _ := Suite("192.168.0.20/24", "192.168.0.20")
	far, _ := Suite("192.168.0.20/24", "10.0.0.1")
	add := flush + "; -4 addr add 192.168.0.20/24 broadcast + dev eth0"
	bad := a
	bad.Mask = netip.MustParseAddr("255.0.255.0")
	for name, c := range map[string]struct {
		s    dcp.IPSuite
		want string
	}{
		"gateway":     {a, add + "; -4 route replace default via 192.168.0.1 dev eth0 metric 1000"},
		"own gateway": {own, add}, "far gateway": {far, add},
		"none": {dcp.IPSuite{}, flush}, "bad mask": {bad, "error"},
	} {
		if got := text(c.s); got != c.want {
			t.Errorf("%s: %s", name, got)
		}
	}
}
