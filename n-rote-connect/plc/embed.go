// Package plc holds the SCL sources for TIA Portal.
package plc

import "embed"

// Files are the SCL sources.
//
//go:embed *.scl
var Files embed.FS
