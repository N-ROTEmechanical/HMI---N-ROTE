// Command nrote-gsdml writes the GSDML file of N-ROTE Connect.
package main

import (
	"flag"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"time"

	"github.com/otfabric/go-profinet/gsdml"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
)

func main() {
	dir := flag.String("o", "gsdml", "output directory")
	date := flag.String("date", time.Now().Format("20060102"), "release date in the file name, YYYYMMDD")
	flag.Parse()
	d, err := time.Parse("20060102", *date)
	if err != nil {
		log.Fatal(err)
	}
	b, err := catalog.GSDML()
	if err != nil {
		log.Fatal(err)
	}
	rep, err := gsdml.CheckBytes(b)
	if err != nil {
		log.Fatal(err)
	}
	for _, i := range rep.Issues {
		log.Printf("%+v", i)
	}
	p := filepath.Join(*dir, catalog.GSDMLFileName(d))
	if err := os.WriteFile(p, b, 0o644); err != nil {
		log.Fatal(err)
	}
	fmt.Println(p)
}
