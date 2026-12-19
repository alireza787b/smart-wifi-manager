package web

import (
	"strings"
	"testing"
)

func TestDashboardIncludesExplicitProfileDialog(t *testing.T) {
	payload, err := Assets.ReadFile("index.html")
	if err != nil {
		t.Fatalf("read embedded dashboard: %v", err)
	}
	html := string(payload)

	for _, required := range []string{
		"id=\"profileDialogBackdrop\"",
		"id=\"dialogPassword\"",
		"Save and scan",
		"openProfileDialog",
		"stored - leave blank to keep",
		"profileSecretStatus",
		"password saved",
	} {
		if !strings.Contains(html, required) {
			t.Fatalf("dashboard missing %q", required)
		}
	}
}

func TestAdapterSelectionAndRouteAreSeparate(t *testing.T) {
	payload, err := Assets.ReadFile("index.html")
	if err != nil {
		t.Fatal(err)
	}
	for _, required := range []string{"<select id=\"cfgInterface\"", "Auto", "adapter.selector", "IPv4 default route", "default_ipv4", ".fallback"} {
		if !strings.Contains(string(payload), required) {
			t.Fatalf("dashboard missing %s", required)
		}
	}
}
