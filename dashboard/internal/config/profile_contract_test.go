package config

import (
	"reflect"
	"testing"
)

func TestProfileDiffFleetMergeOutdatedWithBaselineChangesAndLocalExtra(t *testing.T) {
	local := Default()
	local.Profiles = []Profile{
		{ID: "fleet", SSID: "Fleet", Priority: 10},
		{ID: "local", SSID: "LocalEmergency", Priority: 10},
	}
	baseline := Default()
	baseline.Profiles = []Profile{{ID: "fleet", SSID: "Fleet", Priority: 100}}

	diff, err := ProfileDiff(local, baseline, "fleet-merge")
	if err != nil {
		t.Fatalf("ProfileDiff: %v", err)
	}
	if diff["drift_state"] != "outdated" {
		t.Fatalf("expected outdated, got %#v", diff["drift_state"])
	}
}

func TestMergePreservesPasswordFileWhenBaselineIsSanitized(t *testing.T) {
	local := Default()
	local.Profiles = []Profile{{ID: "field", SSID: "Field", Priority: 100, PasswordFile: "/run/secrets/field.pass"}}
	baseline := Default()
	baseline.Profiles = []Profile{{ID: "field", SSID: "Field", Priority: 110}}

	merged := Merge(local, baseline, false)

	if len(merged.Profiles) != 1 {
		t.Fatalf("expected one profile, got %d", len(merged.Profiles))
	}
	if merged.Profiles[0].PasswordFile != "/run/secrets/field.pass" {
		t.Fatalf("password file was not preserved: %#v", merged.Profiles[0].PasswordFile)
	}
}

func TestFleetMergeDryRunReportsUpdateAndPreservesLocalProfiles(t *testing.T) {
	local, baseline := Default(), Default()
	local.Profiles = []Profile{
		{ID: "shared", SSID: "Shared", Priority: 100},
		{ID: "local", SSID: "Local", Priority: 10, PasswordFile: "/run/secrets/local.pass"},
	}
	baseline.Profiles = []Profile{{ID: "shared", SSID: "Shared", Priority: 80}}
	originalLocal := append([]Profile(nil), local.Profiles...)
	originalBaseline := append([]Profile(nil), baseline.Profiles...)
	localHash := SanitizedHash(local)

	plan, err := DryRunPlan(local, baseline, "fleet-merge", true)
	if err != nil {
		t.Fatalf("DryRunPlan: %v", err)
	}
	diff := plan["diff"].(map[string]any)
	changes := diff["changes"].(map[string]any)
	if got := changes["update_from_baseline"]; !reflect.DeepEqual(got, []string{"shared"}) {
		t.Errorf("expected one existing profile update, got %#v", got)
	}
	if got := changes["preserve_local"]; !reflect.DeepEqual(got, []string{"local"}) {
		t.Errorf("expected local profile preservation, got %#v", got)
	}
	if diff["local_hash"] != localHash || !reflect.DeepEqual(local.Profiles, originalLocal) ||
		!reflect.DeepEqual(baseline.Profiles, originalBaseline) {
		t.Error("dry run changed the original profiles or reported the wrong local hash")
	}
	candidate := plan["candidate_config"].(Config)
	want := append([]Profile(nil), originalLocal...)
	want[0].Priority = 80
	if !reflect.DeepEqual(candidate.Profiles, want) {
		t.Errorf("candidate did not keep the local extra and password-file binding: %#v", candidate.Profiles)
	}
}

func TestAdapterIsLocalInBothFleetAndImportModes(t *testing.T) {
	local, other := Default(), Default()
	local.Interface, other.Interface = "mac:00:11:22:33:44:55", "wlan0"
	other.Profiles = []Profile{{ID: "field", SSID: "New"}}
	for _, mode := range []string{"fleet-merge", "fleet-strict"} {
		candidate, err := MergeForPolicyMode(local, other, mode)
		if err != nil || candidate.Interface != local.Interface || len(candidate.Profiles) != 1 {
			t.Fatalf("%s changed board preference or lost SSIDs: %#v %v", mode, candidate, err)
		}
	}
	for _, replace := range []bool{false, true} {
		if Merge(local, other, replace).Interface != local.Interface {
			t.Fatal("import changed local interface")
		}
	}
	if ApplyUpdate(local, other).Interface != other.Interface {
		t.Fatal("intentional local edit ignored")
	}
	if RedactedFleet(local).Interface != "" || SanitizedHash(local) != SanitizedHash(Default()) {
		t.Fatal("adapter leaked into portable policy")
	}
}
