package api

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/alireza787b/smart-wifi-manager/dashboard/internal/config"
	"golang.org/x/crypto/bcrypt"
)

func serveLocal(server *Server, rec *httptest.ResponseRecorder, req *http.Request) {
	req.RemoteAddr = "127.0.0.1:12345"
	server.Router().ServeHTTP(rec, req)
}

func withProfileWorker(options Options) *Server {
	server := NewServer(options)
	server.apply = func(_, _ string, candidate config.Config, _ *managementPeer) (map[string]any, error) {
		return map[string]any{"applied": true}, config.Save(options.ConfigPath, candidate)
	}
	return server
}

func TestMetaIncludesConfiguredPaths(t *testing.T) {
	t.Parallel()

	server := NewServer(Options{
		ConfigPath: "/etc/smart-wifi-manager/config.json",
		StatusPath: "/run/smart-wifi-manager/status.json",
		ControlDir: "/var/lib/smart-wifi-manager/control",
		LogPath:    "/var/log/smart-wifi-manager/smart-wifi-manager.log",
		Version:    "test-version",
	})

	req := httptest.NewRequest(http.MethodGet, "/api/meta", nil)
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}

	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("unmarshal meta payload: %v", err)
	}

	if payload["version"] != "test-version" {
		t.Fatalf("unexpected version: %#v", payload["version"])
	}
	if payload["config_path"] != "/etc/smart-wifi-manager/config.json" {
		t.Fatalf("unexpected config_path: %#v", payload["config_path"])
	}
	if payload["status_path"] != "/run/smart-wifi-manager/status.json" {
		t.Fatalf("unexpected status_path: %#v", payload["status_path"])
	}
}

func TestProfileSummaryUsesRedactedContract(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	statusPath := filepath.Join(dir, "status.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"field","ssid":"DemoField","priority":100,"password":"supersecret"}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	if err := os.WriteFile(statusPath, []byte(`{"current_connection":{"ssid":"DemoField"},"warnings":[]}`), 0o600); err != nil {
		t.Fatalf("write status: %v", err)
	}

	server := NewServer(Options{ConfigPath: configPath, StatusPath: statusPath})
	req := httptest.NewRequest(http.MethodGet, "/api/v1/profiles/summary", nil)
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("unmarshal summary: %v", err)
	}
	if payload["schema"] != "mds.sidecar_profile.v1" {
		t.Fatalf("unexpected schema: %#v", payload["schema"])
	}
	if payload["secret_status"] != "stored" {
		t.Fatalf("unexpected secret_status: %#v", payload["secret_status"])
	}
	if bytes.Contains(rec.Body.Bytes(), []byte("supersecret")) {
		t.Fatalf("summary leaked inline password: %s", rec.Body.String())
	}
}

func TestProfileImportDryRunThenApply(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	controlDir := filepath.Join(dir, "control")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := withProfileWorker(Options{ConfigPath: configPath, ControlDir: controlDir})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)

	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var plan map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &plan); err != nil {
		t.Fatalf("unmarshal plan: %v", err)
	}
	dryRunID, _ := plan["dry_run_id"].(string)
	token, _ := plan["confirmation_token"].(string)
	if dryRunID == "" || token == "" {
		t.Fatalf("missing dry-run id/token: %#v", plan)
	}

	applyBody, _ := json.Marshal(map[string]any{
		"dry_run_id": dryRunID,
		"confirmation": map[string]any{
			"token":              token,
			"acknowledged_risks": true,
			"operator":           "test",
		},
	})
	req = httptest.NewRequest(http.MethodPost, "/api/v1/profiles/apply", bytes.NewReader(applyBody))
	rec = httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	updated, err := os.ReadFile(configPath)
	if err != nil {
		t.Fatalf("read updated config: %v", err)
	}
	if !bytes.Contains(updated, []byte("Fleet")) || !bytes.Contains(updated, []byte("LocalEmergency")) {
		t.Fatalf("fleet-merge did not preserve expected profiles: %s", string(updated))
	}
	if _, err := os.Stat(filepath.Join(dir, "audit", "profile-control.jsonl")); err != nil {
		t.Fatalf("expected audit log: %v", err)
	}
}

func TestProfileApplyAcceptsConfirmationTokenAlias(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	controlDir := filepath.Join(dir, "control")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := withProfileWorker(Options{ConfigPath: configPath, ControlDir: controlDir})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)

	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var plan map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &plan); err != nil {
		t.Fatalf("unmarshal plan: %v", err)
	}

	applyBody, _ := json.Marshal(map[string]any{
		"dry_run_id": plan["dry_run_id"],
		"confirmation": map[string]any{
			"confirmation_token": plan["confirmation_token"],
			"acknowledged_risks": true,
			"operator":           "test",
		},
	})
	req = httptest.NewRequest(http.MethodPost, "/api/v1/profiles/apply", bytes.NewReader(applyBody))
	rec = httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileReviewBindsPrivateEditToCurrentFile(t *testing.T) {
	t.Parallel()

	path := filepath.Join(t.TempDir(), "config.json")
	initial := []byte(`{"profiles":[{"id":"field","ssid":"Field","password":"initial-key"}]}`)
	if err := os.WriteFile(path, initial, 0o600); err != nil {
		t.Fatal(err)
	}
	server := withProfileWorker(Options{ConfigPath: path})
	review := func(password string) map[string]string {
		t.Helper()
		body := fmt.Sprintf(`{"dry_run":true,"mode":"fleet-merge","baseline":{"profiles":[{"id":"field","ssid":"Field","password":%q}]}}`, password)
		rec := httptest.NewRecorder()
		serveLocal(server, rec, httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewBufferString(body)))
		if rec.Code != http.StatusOK || bytes.Contains(rec.Body.Bytes(), []byte(password)) {
			t.Fatalf("unexpected review status %d or private credential in response", rec.Code)
		}
		var plan struct {
			ID    string `json:"dry_run_id"`
			Token string `json:"confirmation_token"`
		}
		if err := json.Unmarshal(rec.Body.Bytes(), &plan); err != nil {
			t.Fatal(err)
		}
		return map[string]string{"id": plan.ID, "token": plan.Token}
	}
	apply := func(plan map[string]string, expected int) {
		t.Helper()
		body := fmt.Sprintf(`{"dry_run_id":%q,"confirmation":{"token":%q,"acknowledged_risks":true}}`, plan["id"], plan["token"])
		rec := httptest.NewRecorder()
		serveLocal(server, rec, httptest.NewRequest(http.MethodPost, "/api/v1/profiles/apply", bytes.NewBufferString(body)))
		if rec.Code != expected {
			t.Fatalf("expected %d, got %d: %s", expected, rec.Code, rec.Body.String())
		}
	}
	first := review("first-new-key")
	second := review("other-new-key")
	if first["id"] == second["id"] {
		t.Fatal("password-only edits share a review ID")
	}
	apply(first, http.StatusOK)
	apply(first, http.StatusNotFound)
	apply(second, http.StatusConflict)
	result, err := os.ReadFile(path)
	if err != nil || !bytes.Contains(result, []byte("first-new-key")) || bytes.Contains(result, []byte("other-new-key")) {
		t.Fatalf("saved file differs from the accepted review: %v", err)
	}
}

func TestProfileImportRejectsRemoteWithoutToken(t *testing.T) {
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileImportAllowsRemoteWithToken(t *testing.T) {
	t.Setenv(dashboardTokenEnv, "token-123")
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	req.Header.Set("Authorization", "Bearer token-123")
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileImportAllowsExplicitOpenLabMode(t *testing.T) {
	t.Setenv(dashboardOpenMutationsEnv, "true")
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected explicit open lab mode to allow remote mutation, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileImportOpenLabModeDoesNotBypassToken(t *testing.T) {
	t.Setenv(dashboardOpenMutationsEnv, "true")
	t.Setenv(dashboardTokenEnv, "token-123")
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"fleet-merge","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected token to override open lab mode, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestRemoteDashboardRequiresBasicAuthWhenConfigured(t *testing.T) {
	hash, err := bcrypt.GenerateFromPassword([]byte("field-pass"), bcrypt.MinCost)
	if err != nil {
		t.Fatalf("hash password: %v", err)
	}
	t.Setenv(dashboardAuthUserEnv, "operator")
	t.Setenv(dashboardAuthPasswordEnv, string(hash))
	server := NewServer(Options{})
	req := httptest.NewRequest(http.MethodGet, "/api/meta", nil)
	req.RemoteAddr = "10.0.0.2:12345"
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401, got %d: %s", rec.Code, rec.Body.String())
	}
	if rec.Header().Get("WWW-Authenticate") == "" {
		t.Fatalf("expected basic auth challenge")
	}
}

func TestDashboardAuthTakesPrecedenceOverOpenLabMode(t *testing.T) {
	hash, err := bcrypt.GenerateFromPassword([]byte("field-pass"), bcrypt.MinCost)
	if err != nil {
		t.Fatalf("hash password: %v", err)
	}
	t.Setenv(dashboardAuthUserEnv, "operator")
	t.Setenv(dashboardAuthPasswordEnv, string(hash))
	t.Setenv(dashboardOpenMutationsEnv, "true")
	server := NewServer(Options{})
	req := httptest.NewRequest(http.MethodGet, "/api/meta", nil)
	req.RemoteAddr = "10.0.0.2:12345"
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected dashboard auth to remain required, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestRemoteDashboardBasicAuthAllowsReadAndMutation(t *testing.T) {
	hash, err := bcrypt.GenerateFromPassword([]byte("field-pass"), bcrypt.MinCost)
	if err != nil {
		t.Fatalf("hash password: %v", err)
	}
	t.Setenv(dashboardAuthUserEnv, "operator")
	t.Setenv(dashboardAuthPasswordEnv, string(hash))
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})

	req := httptest.NewRequest(http.MethodGet, "/api/meta", nil)
	req.RemoteAddr = "10.0.0.2:12345"
	req.SetBasicAuth("operator", "field-pass")
	rec := httptest.NewRecorder()
	server.Router().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected authenticated read 200, got %d: %s", rec.Code, rec.Body.String())
	}

	body := []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":20}]}`)
	req = httptest.NewRequest(http.MethodPut, "/api/config", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set(dashboardCSRFHeader, "1")
	req.SetBasicAuth("operator", "field-pass")
	rec = httptest.NewRecorder()
	server.Router().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected authenticated mutation 200, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestRemoteDashboardBasicAuthMutationRequiresCSRFHeader(t *testing.T) {
	hash, err := bcrypt.GenerateFromPassword([]byte("field-pass"), bcrypt.MinCost)
	if err != nil {
		t.Fatalf("hash password: %v", err)
	}
	t.Setenv(dashboardAuthUserEnv, "operator")
	t.Setenv(dashboardAuthPasswordEnv, string(hash))
	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":20}]}`)
	req := httptest.NewRequest(http.MethodPut, "/api/config", bytes.NewReader(body))
	req.RemoteAddr = "10.0.0.2:12345"
	req.Header.Set("Content-Type", "application/json")
	req.SetBasicAuth("operator", "field-pass")
	rec := httptest.NewRecorder()

	server.Router().ServeHTTP(rec, req)

	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected missing CSRF header to be forbidden, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileApplyRejectsStrictWithoutAdvancedAck(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"fleet-strict","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected dry-run 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var plan map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &plan); err != nil {
		t.Fatalf("unmarshal plan: %v", err)
	}
	applyBody, _ := json.Marshal(map[string]any{
		"dry_run_id": plan["dry_run_id"],
		"confirmation": map[string]any{
			"token":              plan["confirmation_token"],
			"acknowledged_risks": true,
			"operator":           "test",
		},
	})
	req = httptest.NewRequest(http.MethodPost, "/api/v1/profiles/apply", bytes.NewReader(applyBody))
	rec = httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 without advanced ack, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestProfileApplyRejectsObserveNoMutationPlan(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	configPath := filepath.Join(dir, "config.json")
	if err := os.WriteFile(configPath, []byte(`{"version":1,"mode":"manage","profiles":[{"id":"local","ssid":"LocalEmergency","priority":10}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	server := NewServer(Options{ConfigPath: configPath, ControlDir: filepath.Join(dir, "control")})
	body := []byte(`{"mode":"observe","dry_run":true,"baseline":{"version":1,"mode":"manage","profiles":[{"id":"fleet","ssid":"Fleet","priority":100}]}}`)
	req := httptest.NewRequest(http.MethodPost, "/api/v1/profiles/import", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected dry-run 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var plan map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &plan); err != nil {
		t.Fatalf("unmarshal plan: %v", err)
	}
	applyBody, _ := json.Marshal(map[string]any{
		"dry_run_id": plan["dry_run_id"],
		"confirmation": map[string]any{
			"token":              plan["confirmation_token"],
			"acknowledged_risks": true,
			"operator":           "test",
		},
	})
	req = httptest.NewRequest(http.MethodPost, "/api/v1/profiles/apply", bytes.NewReader(applyBody))
	rec = httptest.NewRecorder()
	serveLocal(server, rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for observe apply, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestLogsRedactSecretArguments(t *testing.T) {
	t.Parallel()

	dir := t.TempDir()
	logPath := filepath.Join(dir, "smart-wifi.log")
	if err := os.WriteFile(logPath, []byte("Executing command: nmcli dev wifi connect FieldNet password 'secret-value' 802-11-wireless-security.psk another-secret\n"), 0o600); err != nil {
		t.Fatalf("write log: %v", err)
	}
	server := NewServer(Options{LogPath: logPath})
	req := httptest.NewRequest(http.MethodGet, "/api/logs", nil)
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if bytes.Contains(rec.Body.Bytes(), []byte("secret-value")) || bytes.Contains(rec.Body.Bytes(), []byte("another-secret")) {
		t.Fatalf("logs leaked secret values: %s", rec.Body.String())
	}
	if !bytes.Contains(rec.Body.Bytes(), []byte("REDACTED")) {
		t.Fatalf("expected redaction marker in log response: %s", rec.Body.String())
	}
}

func TestStatusFallsBackWhenStatusFileMissing(t *testing.T) {
	t.Parallel()

	server := NewServer(Options{
		StatusPath: filepath.Join(t.TempDir(), "missing-status.json"),
		Version:    "test-version",
	})

	req := httptest.NewRequest(http.MethodGet, "/api/status", nil)
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}

	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("unmarshal status payload: %v", err)
	}

	warnings, ok := payload["warnings"].([]any)
	if !ok || len(warnings) == 0 {
		t.Fatalf("expected warnings in fallback payload, got %#v", payload["warnings"])
	}
}

func TestStatusPassesThroughFilePayload(t *testing.T) {
	t.Parallel()

	statusPath := filepath.Join(t.TempDir(), "status.json")
	if err := os.WriteFile(statusPath, []byte(`{"hostname":"node-01","warnings":[]}`), 0o600); err != nil {
		t.Fatalf("write status file: %v", err)
	}

	server := NewServer(Options{StatusPath: statusPath})
	req := httptest.NewRequest(http.MethodGet, "/api/status", nil)
	rec := httptest.NewRecorder()
	serveLocal(server, rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
	if got := rec.Body.String(); got != "{\"hostname\":\"node-01\",\"warnings\":[]}" {
		t.Fatalf("unexpected status payload: %q", got)
	}
}

func TestAdapterLocalEditAndPortableImport(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	local := config.Default()
	local.Interface = "mac:00:11:22:33:44:55"
	if err := config.Save(path, local); err != nil {
		t.Fatal(err)
	}
	server := withProfileWorker(Options{ConfigPath: path})
	_, initial, err := config.LoadSnapshot(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ method, url, body, want string }{
		{http.MethodPut, "/api/config", `{"profiles":[{"ssid":"Field"}]}`, local.Interface},
		{http.MethodPost, "/api/config/import?mode=replace", `{"interface":"wlan0","profiles":[{"id":"shared","ssid":"Shared"}]}`, local.Interface},
		{http.MethodPost, "/api/config/import?mode=merge", `{"interface":"","profiles":[{"id":"shared","ssid":"Shared"}]}`, local.Interface},
		{http.MethodPut, "/api/config", `{"interface":"","profiles":[{"id":"shared","ssid":"Shared"}]}`, ""},
	} {
		rec := httptest.NewRecorder()
		serveLocal(server, rec, httptest.NewRequest(tc.method, tc.url, bytes.NewBufferString(tc.body)))
		got, err := config.Load(path)
		if rec.Code != 200 || err != nil || got.Interface != tc.want || len(got.Profiles) != 1 {
			t.Fatalf("unexpected %s result %d %#v %v", tc.url, rec.Code, got, err)
		}
	}
	local.Interface = ""
	if err := config.Save(path, local); err != nil {
		t.Fatal(err)
	}
	_, now, err := config.LoadSnapshot(path)
	if err != nil || now == initial {
		t.Fatal("changing only adapter must change the local file revision")
	}
}

func TestLocalConfigConditionalWriteKeepsTheNewerAdapter(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(`{"mode":"manage","profiles":[{"id":"field","ssid":"Field","password":"private-test-key"}]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	server := NewServer(Options{ConfigPath: path})
	get := httptest.NewRecorder()
	serveLocal(server, get, httptest.NewRequest(http.MethodGet, "/api/config", nil))
	_, rawRevision, err := config.LoadSnapshot(path)
	if err != nil {
		t.Fatal(err)
	}
	tag := get.Header().Get("ETag")
	if tag == "" || tag == `"`+rawRevision+`"` {
		t.Fatalf("expected an opaque local edit tag, got %q", tag)
	}
	put := func(body, match string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPut, "/api/config", bytes.NewBufferString(body))
		req.Header.Set("If-Match", match)
		rec := httptest.NewRecorder()
		serveLocal(server, rec, req)
		return rec
	}
	fresh := put(`{"mode":"manage","interface":"mac:02:12:34:56:78:90","profiles":[{"id":"field","ssid":"Field"}]}`, tag)
	if fresh.Code != http.StatusOK || fresh.Header().Get("ETag") == "" || fresh.Header().Get("ETag") == tag {
		t.Fatalf("fresh conditional write failed: %d %s", fresh.Code, fresh.Body.String())
	}
	stale := put(`{"mode":"manage","interface":"","profiles":[]}`, tag)
	if stale.Code != http.StatusPreconditionFailed {
		t.Fatalf("stale config was not refused: %d %s", stale.Code, stale.Body.String())
	}
	cfg, err := config.Load(path)
	if err != nil || cfg.Interface != "mac:02:12:34:56:78:90" || len(cfg.Profiles) != 1 || cfg.Profiles[0].Password != "private-test-key" {
		t.Fatalf("stale edit changed the saved config: %v", err)
	}
}
