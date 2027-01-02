package netcfg

import (
	"context"
	"net"
	"syscall"
)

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
