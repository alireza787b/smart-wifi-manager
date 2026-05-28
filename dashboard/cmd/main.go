package main

import (
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"

	"github.com/alireza787b/smart-wifi-manager/dashboard/internal/api"
	"golang.org/x/crypto/bcrypt"
)

var (
	Version   = "dev"
	BuildTime = "unknown"
)

func main() {
	listen := flag.String("listen", "127.0.0.1:9080", "Address to listen on")
	configPath := flag.String("config", "/etc/smart-wifi-manager/config.json", "Path to smart-wifi-manager config")
	statusPath := flag.String("status", "/run/smart-wifi-manager/status.json", "Path to smart-wifi-manager status JSON")
	controlDir := flag.String("control-dir", "/var/lib/smart-wifi-manager/control", "Control directory")
	logFile := flag.String("log-file", "/var/log/smart-wifi-manager/smart-wifi-manager.log", "Service log file")
	version := flag.Bool("version", false, "Print version and exit")
	hashPassword := flag.Bool("hash-password", false, "Read a password from stdin and print a bcrypt hash")
	flag.Parse()

	if *version {
		fmt.Printf("smart-wifi-manager dashboard %s (built %s)\n", Version, BuildTime)
		os.Exit(0)
	}
	if *hashPassword {
		raw, err := io.ReadAll(io.LimitReader(os.Stdin, 4096))
		if err != nil {
			log.Fatalf("read password: %v", err)
		}
		password := strings.TrimRight(string(raw), "\r\n")
		if password == "" {
			log.Fatal("empty password")
		}
		hash, err := bcrypt.GenerateFromPassword([]byte(password), bcrypt.DefaultCost)
		if err != nil {
			log.Fatalf("hash password: %v", err)
		}
		fmt.Println(string(hash))
		os.Exit(0)
	}

	server := api.NewServer(api.Options{
		ConfigPath: *configPath,
		StatusPath: *statusPath,
		ControlDir: *controlDir,
		LogPath:    *logFile,
		Version:    Version,
	})

	go func() {
		log.Printf("smart-wifi-manager dashboard %s starting on http://%s", Version, *listen)
		if err := http.ListenAndServe(*listen, server.Router()); err != nil {
			log.Fatalf("dashboard failed: %v", err)
		}
	}()

	quit := make(chan os.Signal, 1)
	signal.Notify(quit, syscall.SIGINT, syscall.SIGTERM)
	<-quit
	log.Println("Shutting down smart-wifi-manager dashboard...")
}
