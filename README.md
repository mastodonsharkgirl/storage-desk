# Storage Desk

[![Windows checks](https://github.com/mastodonsharkgirl/storage-desk/actions/workflows/test.yml/badge.svg)](https://github.com/mastodonsharkgirl/storage-desk/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-MIT-184e40)](LICENSE)

A local Windows monitor for the question **“What just used up my disk space?”**

Watch free space over time, jump to the largest drop, then trace the files that changed around it. Inspect development worktrees, model duplicates and cleanup candidates. A background monitor records data with the browser closed.

![Illustration with fictional sample data showing a free-space drop alongside three file changes](docs/preview.svg)

## Try it

Use a recent Windows 10 or 11 desktop, local fixed NTFS volumes and Python 3.11 or newer. Python's standard library is enough. No administrator account, cloud login, package installer or build step is required.

1. [Download the source ZIP](https://github.com/mastodonsharkgirl/storage-desk/archive/refs/heads/main.zip) and extract it somewhere you plan to keep.
2. Open that folder in PowerShell and run `python monitor.py`.
3. The [local dashboard](http://127.0.0.1:48732/) opens in your browser. Keep the terminal open while monitoring. Press Ctrl+C there to stop. An existing instance reopens its dashboard.

The first run listens for changes immediately and builds a file-size index in the background. A busy development drive can take several minutes. The graph needs two readings. Only available fixed NTFS volumes C and D are selected by default. Choose other letters with `python monitor.py --drives CE`.

### Optional startup at sign-in

In PowerShell run `.\install.ps1` from the extracted folder. The script creates **Storage Desk Monitor** shortcuts on the desktop and in your personal Windows Startup folder. Use the desktop shortcut to open it now. At later sign-ins it starts quietly with no browser window. Pass `-Drives CE` to select different volumes.

Use `.\install.ps1 -Remove` from the same folder to remove those shortcuts. This leaves the current process and history intact. Sign out to end a background instance. If local policy blocks scripts, run the interactive Python command instead. Keep the installation folder in place while using the shortcuts.

## Inspect projects, models and cleanup candidates

Open [Inspect](http://127.0.0.1:48732/inspect) in the local dashboard. Choose **Rescan** on Worktrees and AI models, then **Recheck caches** under Cleanup. A manual scan can take minutes. Refresh reads the latest saved inventory. Windows capacity and activity continue recording in the background.

| View | What you can do |
| --- | --- |
| Worktrees | Find Codex and linked Git checkouts, check branch state, see tracked build folders and expand a directory breakdown. Use Compare to group checkouts from the same repository. |
| AI models | Find local weights in common model stores and project folders. Compare independent copies by SHA-256, inspect Ollama references and see recorded backup matches. |
| Cleanup | Filter by drive and risk. The estimate excludes protected and uncertain items. The app cannot delete a project or cache. |
| Backups | Search your own local CSV or SQLite receipts. A receipt records past verification. Always check the current destination before relying on it. |
| Processes | See recent Windows write activity and sampled open-file matches. Windows I/O can include pipes and network transfers. |
| Daily & forecast | Review each day's gains and losses, plus a trend estimate once three sufficiently complete days have accumulated. |

Open a row to **Keep** or **Review later**. These private annotations are reversible. Marking a checkout Keep holds back cleanup suggestions beneath it. A filtered CSV may contain personal file names, so store it privately.

Git for Windows is optional but required to assess checkouts. Scan only trusted repositories. Scans use local Git commands and inspect files without checking out branches or installing packages. Model comparisons read file contents for hashing. The program never executes or loads a model.

Read [How inspection works](docs/inspection.md) for data sources, scope, receipt setup, privacy and limitations.

## Investigate a drop

- Choose a drive and a range from one hour to 30 days, or set local timestamps under **Custom**.
- Select **Biggest drop**. The file list includes up to 30 extra seconds because Windows may deliver changes late. The page shows the expanded time range.
- **Locations** groups projects and parent directories. **Folders** shows direct children. **Files** shows individual paths. Select a name to drill down. **Timeline** shows short batches of size changes.
- Compare **Added**, **Removed** and **Net change**. A test that creates and later removes a gigabyte can leave zero net growth. Use the largest-increases sort to see temporary activity.
- Hover over a graph or focus it and use the arrow keys. **Export page** saves the current rows to a local CSV with UTC timestamps. It contains private paths.
- Check **Recording status & limitations** for scan progress, skipped locations, event gaps and the oldest available data.

## Alerts

| Trigger | Starting value | Behavior |
| --- | ---: | --- |
| Low free space | Below 40 GB | Reminds daily if space stays low |
| Critical free space | Below 10 GB | Can interrupt the daily cooldown |
| Rapid drop | 2 GB within 15 minutes | Compares with the highest recent reading, then waits 30 minutes before repeating |

Change limits in **Alerts**, send a test notification, or pause for 1, 4 or 24 hours. Recording continues while alerts are paused. Windows can silence notifications. “Sent to Windows” means the OS accepted the request.

## How to read the numbers

Windows free space is sampled about every 30 seconds. A second stream uses [Windows directory notifications](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-readdirectorychangesexw) to observe file length changes. Changes to a path are batched for roughly ten seconds. “Last seen” is the local observation time.

**Difference from Windows** equals the observed loss of free space minus the net file growth between the same two capacity samples. It can be positive or negative. File length can differ from allocated disk space because of compression, sparse files, hard links, system reservations or recycling. Delayed or lost events, inaccessible folders, renamed directories, sleeping and restarts also affect attribution. The app cannot identify the writing process or reconstruct unseen writes.

An existing file with an unknown starting size contributes no initial growth. The initial in-memory index tracks up to 350,000 files of at least 1 MiB per drive and a bounded set of recently changed files. The walk skips reparse points and offline entries. Batches under 4 KiB may be omitted. Drive letters are paired with volume serials so replacement volumes have separate histories. All displayed GB use decimal units.

## Data and privacy

- Local HTTP only on `127.0.0.1:48732`. The app ships its own HTML, CSS and JavaScript. It includes no telemetry, upload, remote-control or cleanup commands.
- Metadata for watched volumes is stored under `%LOCALAPPDATA%\Storage Desk\Monitor`. The SQLite history contains paths, sizes and times. It is **not encrypted**. Other programs or users able to reach your local port can potentially read these paths. Use on a trusted personal PC. Never expose or tunnel the port.
- Capacity, alerts and events expire after 30 days. At regular trims the newest 150,000 event batches are retained, with larger changes allowed up to 200,000 total. Location summaries keep up to 100,000 hourly groups. Partial hours use retained detail. On a busy PC older detail will be incomplete.
- Notifications use Windows PowerShell and a per-user display name under `HKCU\Software\Classes\AppUserModelId\StorageDesk.Monitor`. The notification text contains no file paths. To clear history yourself, exit the monitor first and remove only the Monitor subfolder if you no longer need it.
- A loopback refresh can be integrated with a personal dashboard. See the [local API and design notes](docs/design.md).

## Development

Run `python -m unittest discover -s tests -v`. Node.js is optional for `node --check web/app.js`. Tests use fictional paths and temporary directories. CI runs on Windows, including a native file event test.

See [Contributing](CONTRIBUTING.md) for a short review checklist. Distributed under the [MIT license](LICENSE).
