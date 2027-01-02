//go:build !linux

package netcfg

import (
	"context"
	"errors"
	"net"
)

// Listen is only available on Linux, where the device runs. The simulated
// PLC also builds for Windows and macOS and does not need it.
func Listen(string) func(context.Context, string, string) (net.PacketConn, error) {
	return func(context.Context, string, string) (net.PacketConn, error) {
		return nil, errors.New("binding to an interface is only supported on Linux")
	}
}
