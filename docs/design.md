# Design and local API

Storage Desk is for a Windows user who notices a drive filling and needs a trustworthy first lead. The reading order is current free space, change over time, largest drop, then paths and timestamps.

Capacity cards use forest green and blue lines for separate drives. Numbers are tabular. Amber marks low space, with a text label carrying the same warning. The chart scales to the observed range on each drive. A steep angle on two different charts can represent different amounts. The exact change is printed above each plot.

A wide table keeps paths next to amounts. Phones stack values under their labels. Keyboard users can traverse chart points with arrow keys and dismiss the alert dialog with Escape. Changes to button colors take 140 ms. Reduced motion removes those transitions.

## Components

| File | Role |
| --- | --- |
| windows.py | Fixed NTFS identity, notification decoding, native desktop alerts |
| tracker.py | Initial metadata walk, bounded size cache and pending changes |
| areas.py | Project and parent directory grouping with hourly summaries |
| history.py | Transactions, capacity, retention, alert policy and reporting |
| monitor.py | Scheduling, loopback HTTP routes, fixed static file list |
| web/ | Browser UI, filtering and page export |

## Read the monitor

Supply the `X-Storage-Desk: 1` header on local API requests. For example, run the following in PowerShell on the same computer.

```powershell
$headers = @{ 'X-Storage-Desk' = '1' }
Invoke-RestMethod -Headers $headers -Uri 'http://127.0.0.1:48732/api/health'
Invoke-RestMethod -Headers $headers -Uri 'http://127.0.0.1:48732/api/history?hours=6&drive=C&mode=files'
```

`GET /api/health` returns startup and last-write times with an error field. `GET /api/history` returns current capacity, a reduced series of extrema, event summaries, recent alerts and recording state. Refresh reads the database without starting a disk scan. Values are bytes or Unix seconds. A drive key shown in the API is a letter. Its volume ID stays in the database.

| History parameter | Accepted values |
| --- | --- |
| drive | all or one configured letter |
| hours | 1, 6, 24, 168, 720 |
| start, end | Optional Unix seconds, up to 30 days apart |
| mode | areas, folders, files, events |
| order | growth, freed, recent, writes |
| q | Path substring, up to 300 characters |
| skip | Row offset, 40 entries per page |

An API query filters file results. Capacity and net totals remain drive-wide. The browser can change thresholds or snooze through `POST /api/settings` and request a rate-limited test through `POST /api/test`. These expect same-origin JSON and the local request header. Origin restrictions reduce cross-site browser access. They are not authentication against other local programs.

The optional `--overview` switch adds a navigation link to an independent dashboard at loopback port 48731. It sends no monitoring data to that service. The standalone app does not need it.
