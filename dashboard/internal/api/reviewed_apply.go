package api

import (
	"encoding/json"
	"errors"
	"io"
	"net"
	"path/filepath"
	"time"

	"github.com/alireza787b/smart-wifi-manager/dashboard/internal/config"
)

func applyWithManager(controlDir, revision string, candidate config.Config, station *managementPeer) (map[string]any, error) {
	conn, err := net.DialTimeout("unix", filepath.Join(controlDir, "apply.sock"), time.Second)
	if err != nil {
		return nil, errors.New("Wi-Fi manager is unavailable. Check the service and review again.")
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(57 * time.Second)); err != nil {
		return nil, err
	}
	request := map[string]any{
		"revision":   revision,
		"config":     candidate,
		"station":    station,
		"expires_at": time.Now().Add(24 * time.Second).Unix(),
	}
	var result map[string]any
	if err := json.NewEncoder(conn).Encode(request); err == nil {
		if err := json.NewDecoder(io.LimitReader(conn, 4096)).Decode(&result); err == nil {
			if _, valid := result["applied"].(bool); valid {
				return result, nil
			}
		}
	}
	return map[string]any{
		"applied": false, "outcome": "unknown",
		"error": "Wi-Fi apply could not be confirmed. Refresh the connection before retrying.",
	}, nil
}
