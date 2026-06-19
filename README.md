# Raid-Zilla — RAID 5 Manager for macOS

A macOS GUI application for creating, monitoring, and managing RAID 5 volumes using external drives. Built with PySide6 (Qt 6), it supports both **OpenZFS** and **SoftRAID** backends and includes a shell script for converting Apple RAID sets to RAID 10.

---

## Features

- **Drive Scanner** — Detect all external physical drives via `diskutil`
- **SMART Health Checks** — Run automated health checks with `smartmontools`
- **Create RAID 5** — Format selected drives and create a RAIDZ (RAID 5-equivalent) or SoftRAID 5 volume
- **Live Monitor** — Auto-refreshing RAID health status with rebuild/resilver progress bar
- **Mount / Eject** — Safely import/export ZFS pools or mount/unmount Apple RAID volumes
- **RAID 10 Conversion Script** — Convert an existing Apple RAID 0 array to RAID 10 (4 mirrored pairs striped together)

---

## Requirements

| Requirement | Install |
|---|---|
| macOS 12+ | — |
| Python 3.10+ | `brew install python` |
| PySide6 | `pip install PySide6` |
| smartmontools | `brew install smartmontools` |
| **RAID backend** (one of): | |
| OpenZFS (free) | [openzfsonosx.org](https://openzfsonosx.org) |
| SoftRAID (paid) | [softraid.com](https://www.softraid.com) |

---

## Installation

```bash
git clone https://github.com/rmendoza050288-coder/raid5-manager.git
cd raid5-manager
pip install PySide6
brew install smartmontools
```

---

## Usage

### Double-click launcher (macOS Finder)

```bash
chmod +x "Launch Raid-Zilla.command"
```

Then double-click `Launch Raid-Zilla.command` in Finder. It will auto-import your ZFS pool if it exists and launch the GUI.

### Terminal

```bash
python3 raid5_manager.py
```

---

## Application Tabs

| Tab | Description |
|---|---|
| 💾 Drives | Scan connected external drives, run SMART checks, select drives for RAID |
| ⚙ Create RAID 5 | Name your volume and create a RAID 5 / RAIDZ pool from selected drives |
| 📊 Monitor | Live RAID health status, rebuild/resilver progress (auto-refreshes every 10 s) |
| ⏏ Mount / Eject | Safely mount or eject ZFS pools and Apple RAID sets |

---

## Files

| File | Description |
|---|---|
| `raid5_manager.py` | Main PySide6 GUI application |
| `raid10_convert.sh` | Shell script: convert Apple RAID 0 → RAID 10 |
| `Launch Raid-Zilla.command` | macOS double-click launcher |

---

## RAID 10 Conversion Script

`raid10_convert.sh` converts an existing Apple RAID stripe (RAID 0) to RAID 10 by creating four mirrored pairs and striping across them.

**Before running**, edit the variables at the top of the script:

```bash
RAID_UUID="YOUR-RAID-UUID-HERE"   # Get this from: diskutil appleRAID list
FINAL_NAME="Raid-Zilla_V3"
MEMBER_DISKS=(disk4 disk5 disk6 disk7 disk8 disk9 disk10 disk11)
```

Run with:

```bash
sudo zsh raid10_convert.sh
```

> **Warning:** This script **permanently erases all data** on the member disks. Back up everything first.

---

## Notes

- RAID 5 requires a minimum of **3 drives**.
- The app auto-detects the installed backend (ZFS or SoftRAID) at launch.
- ZFS RAIDZ is functionally equivalent to RAID 5: one drive of fault tolerance with improved write performance.
- `smartctl` requires the drive to support SMART via SAT, SCSI, or auto-detection. Some USB/Thunderbolt bridges may not expose SMART data.

---

## License

MIT
