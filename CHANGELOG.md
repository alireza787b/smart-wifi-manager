# Changelog

## 2.4.2

- Fleet merge previews now report changes to existing profiles, including
  priority edits, before the operator confirms the plan.

## 2.4.1

- The dashboard shows a dash for disconnected Wi-Fi and **Unknown** for a
  missing signal reading. A measured 0% remains visible.

## 2.4.0

- **Preferred adapter** adds a node-local Wi-Fi choice with Auto and detected adapters. A preferred adapter follows its hardware identity if Linux renames it. The manager can use an available backup when the preferred adapter is missing or cannot connect.
- Live Status shows the managed adapter and IPv4 default route separately. Fleet profiles share saved networks while each aircraft keeps its own adapter preference.
- Browser saves reject stale settings. The installer selects the dashboard release that matches the manager checkout and can build it locally if the matching asset is unavailable.
