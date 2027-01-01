// Package gsdml holds the released GSDML file.
package gsdml

import "embed"

// Files holds the GSDML file under the name TIA Portal requires.
//
//go:embed GSDML-*.xml
var Files embed.FS
