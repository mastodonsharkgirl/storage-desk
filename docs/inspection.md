# How inspection works

The history service and inspector run on the same loopback port. Scans run one at a time. Results are dated snapshots. Manual **Refresh** reads saved results, and **Rescan** starts a new inventory. Files created, modified or removed while a scan runs can change its totals.

## Git and Codex

Worktree discovery looks in the user's Codex worktree directory, Documents, common project roots and recognized worktree directories on C and D. It also follows local Git worktree registrations on the inspected volumes. Only scan trusted project roots. Git can consult repository configuration. Missing Git, inaccessible checkouts, missing registrations and unconfirmed ancestry reduce coverage.

The manager separates primary, locked, recent, modified and unmerged work from older checkouts. A merge check compares with the primary checkout's local HEAD. It does not establish that changes were pushed to a remote. Inspect ignored files before removing a working copy. An environment or dependency directory can contain custom work even when a lockfile is present.

**Compare** looks for equal relative names and lengths of at least 64 KiB across related checkouts. The value is an upper estimate of repeated content. It does not prove identical bytes. Counts skip hard links, inaccessible files, links and Git metadata. Expanded rows show major generated folders, with at most 60 entries per checkout.

## Model inventory

The scanner recognizes weight formats, cache blobs, Ollama manifests, Hugging Face paths, LM Studio and ComfyUI directories, and standalone project files. Some binary formats are ambiguous. Small or unusual models can be missed. Local fixed C and D volumes are the default scope. It skips offline entries, reparse points and selected system and dependency paths. Access errors appear in the summary.

Files with comparable lengths are grouped and independently hashed with SHA-256, with metadata checks for changes. A local receipt size can trigger an additional hash check. Large scans have a time and byte budget. Unverified candidates receive no duplicate credit. The all-drive total counts each observed file identity once. Filtered path totals can contain hard links. An extra identical copy is counted once per independent path after a reference is chosen. Reference order is for accounting only. Workflows may depend on both paths. Every model remains protected.

## Cleanup

Known package caches and untracked build outputs require at least 24 hours without new or modified files. Python bytecode and supported test caches require an older worktree scan showing no recent activity, plus checks for untracked content at least seven days old. The cleanup scan uses the recent worktree shortlist for up to one hour. Rescan worktrees before a cleanup review for best coverage.

Incomplete, shared, tracked or protected findings stay out of the low-risk figure. A qualifying cache may still need its tool closed, internet access or a rebuild. File lengths, compressed data and physical allocation can differ. Do not sum worktree, model and cleanup figures. The same paths can appear in multiple inventories.

## Optional backup receipts

The application reads a local ledger using its own Windows account. No cloud provider credentials are required. Use a private folder on a monitored drive. Create the file `%LOCALAPPDATA%\Storage Desk\Monitor\sources.json`. An example using fictitious locations follows.

```json
{
  "ledger": "C:\\LocalReports\\receipts.csv",
  "additional": ["D:\\LocalReports\\another.csv"],
  "cache_roots": ["D:\\Projects\\Example\\web\\.next\\cache"]
}
```

The CSV header must be `original,provider,destination,bytes,sha256`. Use a full path, a provider label, a destination, an integer length and a SHA-256 value if available. Additional CSV files are optional. An existing compatible SQLite ledger can also be selected using `ledger`. See the fixed read-only column mappings in `inspector.py`. On the Backups tab click **Reload ledger** after editing the configuration. A path-only result may describe different contents. A hash match describes the recorded copy at verification time. The app does not connect to a provider to confirm that the destination is still intact.

## Daily reports and activity

The local monitor saves yesterday's summary under `Daily` at the first successful recording cycle after midnight or the next start. It retains generated reports for 30 days. The daily tab also shows the current partial day. Hour boundaries use retained detail where available. Rankings may miss older file events after detailed history reaches its cap.

The live forecast uses the median daily loss over the latest 14 rolling 24-hour windows. At least three windows need 18 hours of sample coverage each and readings spanning 23 hours. Two thirds of eligible windows must show a decline. Forecasts are linear scenarios, and large irregular transfers can change the result.

Every 30 seconds the app samples accessible [Windows process counters](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocessiocounters) and can ask [Restart Manager](https://learn.microsoft.com/en-us/windows/win32/api/restartmanager/nf-restartmanager-rmgetlist) which processes have a growing file in use. It never asks Windows to close an application. An open handle does not prove who wrote the file. A process that exits between samples can be missed. Process observations are retained for one day.

## Local files and API

The inspector keeps the latest inventory JSON files and review marks in the monitor folder until replaced or removed. The database and reports contain private paths and executable names. Other local processes able to reach the loopback service may be able to read results. Do not expose the port or publish your data folder.

Read `/api/inspect?kind=worktrees`, `/api/inspect?kind=models`, `/api/inspect?kind=cleanup`, `/api/receipts?q=example`, `/api/activity`, `/api/digest?day=0` and `/api/job` using the same local header as the [history API](design.md). Only the fixed scan categories and review decisions are accepted by the web UI. The HTTP API does not accept a path to delete or a command to run.
