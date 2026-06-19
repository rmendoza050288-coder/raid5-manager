#!/usr/bin/env python3
"""
Raid-Zilla — RAID 5 Manager for macOS
======================================
GUI for RAID 5 creation and management using your 8 x 10TB drives.

Requirements:
  pip install PySide6
  brew install smartmontools

RAID 5 backend (install one):
  • OpenZFS  (free)  — https://openzfsonosx.org       zpool raidz
  • SoftRAID (paid)  — https://www.softraid.com        softraid create -level 5
"""

import sys
import re
import subprocess
import os
import shutil

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTableWidget, QTableWidgetItem, QHeaderView, QPushButton, QLabel,
    QProgressBar, QTabWidget, QLineEdit, QGroupBox, QTextEdit,
    QMessageBox, QFrame, QAbstractItemView, QCheckBox, QSizePolicy,
)
from PySide6.QtCore import Qt, QThread, Signal, Slot, QTimer
from PySide6.QtGui import QColor, QFont, QPalette


# ── Tool paths (auto-located) ──────────────────────────────────────────────────
SMARTCTL     = shutil.which("smartctl") or "/opt/homebrew/bin/smartctl"
SOFTRAID_CLI = shutil.which("softraid") or "/usr/local/bin/softraid"
ZPOOL        = shutil.which("zpool")    or "/usr/local/bin/zpool"

COLORS = {
    "green":  "#2ecc71",
    "red":    "#e74c3c",
    "orange": "#f39c12",
    "gray":   "#95a5a6",
    "blue":   "#3498db",
}


def detect_backend() -> str | None:
    """Return 'softraid', 'zfs', or None based on what is installed."""
    if shutil.which("softraid") or os.path.exists(SOFTRAID_CLI):
        return "softraid"
    if shutil.which("zpool") or os.path.exists(ZPOOL):
        return "zfs"
    return None


# ══════════════════════════════════════════════════════════════════════════════
#  Background Workers
# ══════════════════════════════════════════════════════════════════════════════

class DiskScanWorker(QThread):
    """Enumerates all external physical disks and their details."""
    result_ready = Signal(list)   # list[dict]
    error_signal = Signal(str)

    def run(self):
        try:
            r = subprocess.run(
                ["diskutil", "list"],
                capture_output=True, text=True, timeout=30,
            )
            disks = []
            for m in re.finditer(r"^(/dev/disk\d+) \(external, physical\)", r.stdout, re.M):
                path = m.group(1)
                disk_id = path.replace("/dev/", "")
                info_r = subprocess.run(
                    ["diskutil", "info", path],
                    capture_output=True, text=True, timeout=10,
                )
                info = info_r.stdout
                disks.append({
                    "id":       disk_id,
                    "path":     path,
                    "model":    self._g(info, r"Device / Media Name:\s+(.+)"),
                    "size":     self._g(info, r"Disk Size:\s+(.+?) \("),
                    "protocol": self._g(info, r"Protocol:\s+(.+)"),
                    "smart":    "—",
                    "smart_ok": None,
                })
            self.result_ready.emit(disks)
        except Exception as exc:
            self.error_signal.emit(str(exc))

    @staticmethod
    def _g(text: str, pattern: str) -> str:
        m = re.search(pattern, text)
        return m.group(1).strip() if m else "—"


class SmartWorker(QThread):
    """Runs SMART health checks on a list of disk IDs."""
    result_ready = Signal(str, object, str)  # disk_id, bool|None, label
    all_done     = Signal()

    def __init__(self, disk_ids: list[str]):
        super().__init__()
        self.disk_ids = disk_ids

    def run(self):
        if not os.path.exists(SMARTCTL) and not shutil.which("smartctl"):
            for did in self.disk_ids:
                self.result_ready.emit(did, None, "smartctl not found")
            self.all_done.emit()
            return

        for did in self.disk_ids:
            passed = None
            label  = "N/A"
            for dtype in ("sat", "scsi", "auto"):
                try:
                    r = subprocess.run(
                        [SMARTCTL, "-d", dtype, "-H", f"/dev/{did}"],
                        capture_output=True, text=True, timeout=20,
                    )
                    out = r.stdout + r.stderr
                    if "PASSED" in out:
                        passed, label = True,  "PASSED"
                        break
                    if "FAILED" in out:
                        passed, label = False, "FAILED"
                        break
                except Exception:
                    pass
            self.result_ready.emit(did, passed, label)
        self.all_done.emit()


class HealthWorker(QThread):
    """
    Monitors RAID health status.
    Checks both Apple RAID (diskutil) and ZFS (zpool) if present.
    Incorporates the rebuild-progress logic from the existing codebase.
    """
    status_updated   = Signal(str, str)  # message, colour key
    progress_updated = Signal(int)       # rebuild %  (0 = hide bar)
    details_updated  = Signal(str)       # raw detail text

    def run(self):
        output_lines = []

        # ── Apple RAID ────────────────────────────────────────────
        try:
            r = subprocess.run(
                ["diskutil", "appleRAID", "list"],
                capture_output=True, text=True, timeout=15,
            )
            if r.stdout.strip():
                output_lines.append("=== Apple RAID ===")
                output_lines.append(r.stdout.strip())
        except Exception as exc:
            output_lines.append(f"[Apple RAID error: {exc}]")

        # ── ZFS ───────────────────────────────────────────────────
        zpool_bin = shutil.which("zpool") or ZPOOL
        if os.path.exists(zpool_bin):
            try:
                r2 = subprocess.run(
                    [zpool_bin, "status"],
                    capture_output=True, text=True, timeout=15,
                )
                if r2.stdout.strip():
                    output_lines.append("\n=== ZFS Pools ===")
                    output_lines.append(r2.stdout.strip())
            except Exception as exc:
                output_lines.append(f"[ZFS error: {exc}]")

        combined = "\n".join(output_lines)
        self.details_updated.emit(combined if combined.strip() else "(no RAID sets found)")

        # ── Determine status ──────────────────────────────────────
        if not combined.strip() or (
            "sets (0" in combined and "no pools" in combined.lower()
        ):
            self.status_updated.emit("No RAID set found", "gray")
            self.progress_updated.emit(0)
            return

        if "DEGRADED" in combined or "Failed" in combined or "FAULTED" in combined:
            self.status_updated.emit("⚠  DEGRADED — Drive Failure!", "red")
            self.progress_updated.emit(0)
        elif "Rebuilding" in combined or "resilvering" in combined.lower():
            self.status_updated.emit("Rebuilding / Resilvering…", "orange")
            # Apple RAID rebuild %
            m = re.search(r"Rebuild:\s+(\d+)%", combined)
            # ZFS resilver progress (e.g.  "4.55G scanned, 1.20G issued")
            m2 = re.search(r"(\d+)% done", combined)
            pct = int(m.group(1)) if m else (int(m2.group(1)) if m2 else 1)
            self.progress_updated.emit(pct)
        elif "Offline" in combined:
            self.status_updated.emit("Offline", "orange")
            self.progress_updated.emit(0)
        elif "Online" in combined or "ONLINE" in combined:
            self.status_updated.emit("Healthy ✓", "green")
            self.progress_updated.emit(0)
        else:
            self.status_updated.emit("Status Unknown", "gray")
            self.progress_updated.emit(0)


class RaidCreateWorker(QThread):
    """Creates a RAID 5 volume using SoftRAID or ZFS (raidz)."""
    log_line = Signal(str)
    done     = Signal(bool, str)  # success, message

    def __init__(self, backend: str, volume_name: str, disk_paths: list[str]):
        super().__init__()
        self.backend     = backend
        self.volume_name = volume_name
        self.disk_paths  = disk_paths

    def run(self):
        if self.backend == "softraid":
            self._run_softraid()
        elif self.backend == "zfs":
            self._run_zfs()
        else:
            self.done.emit(False,
                "No RAID 5 backend found.\n\n"
                "Install one of:\n"
                "  • OpenZFS  (free)  — https://openzfsonosx.org\n"
                "  • SoftRAID (paid)  — https://www.softraid.com"
            )

    # ── SoftRAID ──────────────────────────────────────────────────
    def _run_softraid(self):
        cli = shutil.which("softraid") or SOFTRAID_CLI
        if not os.path.exists(cli):
            self.done.emit(False,
                f"SoftRAID CLI not found at {cli}\n\n"
                "Download and install SoftRAID from https://www.softraid.com"
            )
            return
        cmd = [cli, "create", "-level", "5",
               "-name", self.volume_name] + self.disk_paths
        self._exec(cmd)

    # ── ZFS / OpenZFS ─────────────────────────────────────────────
    def _run_zfs(self):
        zpool_bin = shutil.which("zpool") or ZPOOL
        if not os.path.exists(zpool_bin):
            self.done.emit(False,
                f"zpool not found at {zpool_bin}\n\n"
                "Install OpenZFS from https://openzfsonosx.org"
            )
            return

        # Step 1 — wipe existing partition tables (removes Recovery partitions
        # and any other partitions that would block zpool even with -f)
        self.log_line.emit("── Step 1/2: Erasing partition tables ──\n")
        for path in self.disk_paths:
            disk_id = path.replace("/dev/", "")
            erase_cmd = ["sudo", "diskutil", "eraseDisk", "free", "FREE", disk_id]
            self.log_line.emit("$ " + " ".join(erase_cmd))
            try:
                r = subprocess.run(
                    erase_cmd,
                    capture_output=True, text=True, timeout=60,
                )
                out = (r.stdout + r.stderr).strip()
                if out:
                    self.log_line.emit(out)
                if r.returncode != 0:
                    self.done.emit(False,
                        f"Failed to erase {disk_id}.\n\n{r.stderr.strip()}\n\n"
                        "Make sure the disk is not mounted and try again."
                    )
                    return
            except Exception as exc:
                self.done.emit(False, f"Error erasing {disk_id}: {exc}")
                return

        # Step 2 — create the raidz pool
        self.log_line.emit("\n── Step 2/2: Creating raidz pool ──\n")
        # zpool uses raw disk names without /dev/ prefix on macOS
        vdevs = [p.replace("/dev/", "") for p in self.disk_paths]
        cmd = ["sudo", zpool_bin, "create", "-f",
               self.volume_name, "raidz"] + vdevs
        self._exec(cmd)

    # ── Shared executor ───────────────────────────────────────────
    def _exec(self, cmd: list[str]):
        self.log_line.emit("$ " + " ".join(cmd) + "\n")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for line in proc.stdout:
                self.log_line.emit(line.rstrip())
            proc.wait()
            if proc.returncode == 0:
                self.done.emit(True, "RAID 5 created successfully.")
            else:
                self.done.emit(False, f"Command exited with code {proc.returncode}.")
        except Exception as exc:
            self.done.emit(False, str(exc))


# ══════════════════════════════════════════════════════════════════════════════
#  Drives Tab
# ══════════════════════════════════════════════════════════════════════════════

class DrivesWidget(QWidget):
    """Shows all external physical drives; allows SMART checks and selection."""

    selection_changed = Signal(list)  # list[str] of /dev/diskN paths

    _COLS = ["", "Drive", "Model", "Size", "Protocol", "SMART"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.disks: list[dict] = []
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 10)

        # ── Button row ────────────────────────────────────────────
        btn_row = QHBoxLayout()
        self.btn_scan  = QPushButton("⟳  Scan Drives")
        self.btn_smart = QPushButton("✓  Check SMART Health")
        self.btn_smart.setEnabled(False)
        btn_row.addWidget(self.btn_scan)
        btn_row.addWidget(self.btn_smart)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # ── Drive table ───────────────────────────────────────────
        self.table = QTableWidget(0, len(self._COLS))
        self.table.setHorizontalHeaderLabels(self._COLS)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Stretch)
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 36)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)

        # ── Status label ─────────────────────────────────────────
        self.status_lbl = QLabel("Click 'Scan Drives' to detect your drives.")
        self.status_lbl.setStyleSheet("color: #95a5a6; padding: 4px 0;")
        layout.addWidget(self.status_lbl)

        self.btn_scan.clicked.connect(self._scan)
        self.btn_smart.clicked.connect(self._check_smart)

    # ── Scan ──────────────────────────────────────────────────────
    def _scan(self):
        self.btn_scan.setEnabled(False)
        self.btn_smart.setEnabled(False)
        self.status_lbl.setText("Scanning drives…")
        self.table.setRowCount(0)
        self.disks = []

        self._scan_worker = DiskScanWorker()
        self._scan_worker.result_ready.connect(self._on_scan_done)
        self._scan_worker.error_signal.connect(
            lambda e: (self.status_lbl.setText(f"Scan error: {e}"),
                       self.btn_scan.setEnabled(True))
        )
        self._scan_worker.start()

    def _on_scan_done(self, disks: list[dict]):
        self.disks = disks
        self.table.setRowCount(len(disks))

        for row, d in enumerate(disks):
            # Checkbox cell
            chk = QCheckBox()
            chk.stateChanged.connect(self._emit_selection)
            container = QWidget()
            cl = QHBoxLayout(container)
            cl.addWidget(chk)
            cl.setAlignment(Qt.AlignCenter)
            cl.setContentsMargins(0, 0, 0, 0)
            self.table.setCellWidget(row, 0, container)

            for col, key in enumerate(["id", "model", "size", "protocol", "smart"], 1):
                item = QTableWidgetItem(d[key])
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)

        self.btn_scan.setEnabled(True)
        self.btn_smart.setEnabled(bool(disks))
        n = len(disks)
        self.status_lbl.setText(
            f"Found {n} external drive{'s' if n != 1 else ''}. "
            "Check boxes to select drives for RAID 5, then run SMART checks."
        )

    # ── SMART ─────────────────────────────────────────────────────
    def _check_smart(self):
        if not self.disks:
            return
        self.btn_smart.setEnabled(False)
        self.status_lbl.setText("Running SMART health checks — this may take a moment…")

        self._smart_worker = SmartWorker([d["id"] for d in self.disks])
        self._smart_worker.result_ready.connect(self._on_smart_result)
        self._smart_worker.all_done.connect(self._on_smart_done)
        self._smart_worker.start()

    def _on_smart_result(self, disk_id: str, passed, label: str):
        for row, d in enumerate(self.disks):
            if d["id"] == disk_id:
                d["smart"]    = label
                d["smart_ok"] = passed
                item = QTableWidgetItem(label)
                item.setTextAlignment(Qt.AlignCenter)
                if passed is True:
                    item.setForeground(QColor(COLORS["green"]))
                elif passed is False:
                    item.setForeground(QColor(COLORS["red"]))
                else:
                    item.setForeground(QColor(COLORS["gray"]))
                self.table.setItem(row, 5, item)
                break

    def _on_smart_done(self):
        self.btn_smart.setEnabled(True)
        failed = [d["id"] for d in self.disks if d["smart_ok"] is False]
        if failed:
            self.status_lbl.setText(
                f"⚠  SMART FAILED on: {', '.join(failed)} — do not use these drives in a RAID."
            )
            self.status_lbl.setStyleSheet("color: #e74c3c; padding: 4px 0;")
        else:
            self.status_lbl.setText("SMART checks complete — all checked drives passed.")
            self.status_lbl.setStyleSheet("color: #2ecc71; padding: 4px 0;")

    # ── Selection ─────────────────────────────────────────────────
    def _emit_selection(self):
        self.selection_changed.emit(self.selected_paths())

    def selected_paths(self) -> list[str]:
        paths = []
        for row in range(self.table.rowCount()):
            container = self.table.cellWidget(row, 0)
            if container:
                chk = container.findChild(QCheckBox)
                if chk and chk.isChecked():
                    paths.append(self.disks[row]["path"])
        return paths


# ══════════════════════════════════════════════════════════════════════════════
#  Create RAID 5 Tab
# ══════════════════════════════════════════════════════════════════════════════

class CreateRaidWidget(QWidget):
    """Configure and create a RAID 5 volume."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_paths: list[str] = []
        self.backend = detect_backend()
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 10)
        layout.setSpacing(10)

        # ── Backend status ────────────────────────────────────────
        backend_grp = QGroupBox("RAID 5 Backend")
        b_layout = QVBoxLayout(backend_grp)
        if self.backend == "softraid":
            lbl = QLabel("✅  SoftRAID detected")
            lbl.setStyleSheet(f"color: {COLORS['green']};")
        elif self.backend == "zfs":
            lbl = QLabel("✅  OpenZFS (zpool) detected — will use RAIDZ (equivalent to RAID 5)")
            lbl.setStyleSheet(f"color: {COLORS['green']};")
        else:
            lbl = QLabel(
                "⚠  No RAID 5 backend found.\n\n"
                "Install one of the following, then relaunch this app:\n"
                "  • OpenZFS  (free)  → https://openzfsonosx.org\n"
                "  • SoftRAID (paid)  → https://www.softraid.com"
            )
            lbl.setStyleSheet(f"color: {COLORS['orange']};")
        lbl.setWordWrap(True)
        b_layout.addWidget(lbl)
        layout.addWidget(backend_grp)

        # ── Volume name ───────────────────────────────────────────
        name_grp = QGroupBox("Volume Name")
        n_layout = QHBoxLayout(name_grp)
        self.name_edit = QLineEdit("Raid-Zilla_V3")
        self.name_edit.setPlaceholderText("e.g. Raid-Zilla_V3")
        self.name_edit.setMaxLength(64)
        n_layout.addWidget(self.name_edit)
        layout.addWidget(name_grp)

        # ── Selected drives ───────────────────────────────────────
        sel_grp = QGroupBox("Selected Drives  (minimum 3 required for RAID 5)")
        s_layout = QVBoxLayout(sel_grp)
        self.sel_label = QLabel("None — check drives in the Drives tab first.")
        self.sel_label.setWordWrap(True)
        self.sel_label.setStyleSheet("color: #95a5a6;")
        s_layout.addWidget(self.sel_label)
        layout.addWidget(sel_grp)

        # ── Warning ───────────────────────────────────────────────
        warn = QLabel("⚠  ALL DATA on selected drives will be PERMANENTLY ERASED.")
        warn.setStyleSheet(f"color: {COLORS['red']}; font-weight: bold;")
        warn.setWordWrap(True)
        layout.addWidget(warn)

        # ── Create button ─────────────────────────────────────────
        btn_row = QHBoxLayout()
        self.btn_create = QPushButton("  Create RAID 5  ")
        self.btn_create.setEnabled(False)
        self.btn_create.setMinimumHeight(42)
        self.btn_create.setStyleSheet(
            "QPushButton {"
            "  background-color: #27ae60; color: #fff;"
            "  font-size: 14px; font-weight: bold;"
            "  border-radius: 6px; padding: 0 20px;"
            "}"
            "QPushButton:hover  { background-color: #2ecc71; }"
            "QPushButton:disabled { background-color: #2d2d2d; color: #555; }"
        )
        btn_row.addStretch()
        btn_row.addWidget(self.btn_create)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # ── Output log ────────────────────────────────────────────
        log_grp = QGroupBox("Output Log")
        l_layout = QVBoxLayout(log_grp)
        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("Menlo", 11))
        self.log_edit.setMinimumHeight(140)
        l_layout.addWidget(self.log_edit)
        layout.addWidget(log_grp)

        layout.addStretch()

        self.btn_create.clicked.connect(self._on_create)

    # ── Public API ────────────────────────────────────────────────
    def set_selected_paths(self, paths: list[str]):
        self.selected_paths = paths
        if paths:
            self.sel_label.setText("\n".join(paths))
            self.sel_label.setStyleSheet(f"color: {COLORS['blue']};")
            can_create = self.backend is not None and len(paths) >= 3
            self.btn_create.setEnabled(can_create)
        else:
            self.sel_label.setText("None — check drives in the Drives tab first.")
            self.sel_label.setStyleSheet("color: #95a5a6;")
            self.btn_create.setEnabled(False)

    # ── Handlers ─────────────────────────────────────────────────
    def _on_create(self):
        if len(self.selected_paths) < 3:
            QMessageBox.warning(self, "Not Enough Drives",
                "RAID 5 requires at least 3 drives. Select more drives in the Drives tab.")
            return

        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Volume Name Required",
                "Please enter a name for the RAID volume.")
            return

        answer = QMessageBox.warning(
            self, "Confirm — Data Will Be Erased",
            f"Create RAID 5 volume '{name}' using:\n\n"
            + "\n".join(f"  {p}" for p in self.selected_paths)
            + "\n\n⚠  ALL DATA ON THESE DRIVES WILL BE PERMANENTLY ERASED.\n\nContinue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        self.btn_create.setEnabled(False)
        self.log_edit.clear()
        self.log_edit.append(f"Creating RAID 5 volume '{name}'…\n")

        self._create_worker = RaidCreateWorker(
            self.backend, name, self.selected_paths
        )
        self._create_worker.log_line.connect(self.log_edit.append)
        self._create_worker.done.connect(self._on_create_done)
        self._create_worker.start()

    def _on_create_done(self, success: bool, msg: str):
        self.log_edit.append(f"\n{'✅' if success else '❌'}  {msg}")
        if success:
            QMessageBox.information(self, "Success", msg)
        else:
            QMessageBox.critical(self, "RAID Creation Failed", msg)
        self.btn_create.setEnabled(True)


# ══════════════════════════════════════════════════════════════════════════════
#  Monitor Tab
# ══════════════════════════════════════════════════════════════════════════════

class MonitorWidget(QWidget):
    """Live RAID health monitor with rebuild/resilver progress bar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(10_000)   # auto-refresh every 10 s

        self._refresh()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 10)
        layout.setSpacing(10)

        # ── Status card ───────────────────────────────────────────
        status_grp = QGroupBox("RAID Status")
        s_layout = QVBoxLayout(status_grp)

        self.status_lbl = QLabel("Checking…")
        self.status_lbl.setFont(QFont("Helvetica Neue", 20, QFont.Bold))
        self.status_lbl.setAlignment(Qt.AlignCenter)
        self.status_lbl.setMinimumHeight(50)
        s_layout.addWidget(self.status_lbl)

        # Rebuild / resilver progress bar (hidden unless active)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFormat("Rebuild / Resilver Progress: %p%")
        self.progress_bar.setVisible(False)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setMinimumHeight(24)
        s_layout.addWidget(self.progress_bar)

        layout.addWidget(status_grp)

        # ── Details ───────────────────────────────────────────────
        detail_grp = QGroupBox("Details")
        d_layout = QVBoxLayout(detail_grp)
        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setFont(QFont("Menlo", 11))
        self.detail_text.setMinimumHeight(240)
        d_layout.addWidget(self.detail_text)
        layout.addWidget(detail_grp)

        # ── Controls ─────────────────────────────────────────────
        ctrl_row = QHBoxLayout()
        self.lbl_interval = QLabel("Auto-refresh: every 10 s")
        self.lbl_interval.setStyleSheet("color: #95a5a6;")
        self.btn_refresh = QPushButton("⟳  Refresh Now")
        ctrl_row.addWidget(self.lbl_interval)
        ctrl_row.addStretch()
        ctrl_row.addWidget(self.btn_refresh)
        layout.addLayout(ctrl_row)

        layout.addStretch()

        self.btn_refresh.clicked.connect(self._refresh)

    def _refresh(self):
        self.btn_refresh.setEnabled(False)
        self._worker = HealthWorker()
        self._worker.status_updated.connect(self._on_status)
        self._worker.progress_updated.connect(self._on_progress)
        self._worker.details_updated.connect(self.detail_text.setPlainText)
        self._worker.finished.connect(lambda: self.btn_refresh.setEnabled(True))
        self._worker.start()

    @Slot(str, str)
    def _on_status(self, msg: str, color_key: str):
        self.status_lbl.setText(msg)
        color = COLORS.get(color_key, "#cdd6f4")
        self.status_lbl.setStyleSheet(f"color: {color};")

    @Slot(int)
    def _on_progress(self, value: int):
        if value > 0:
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(value)
        else:
            self.progress_bar.setVisible(False)


# ══════════════════════════════════════════════════════════════════════════════
#  Mount / Eject Workers
# ══════════════════════════════════════════════════════════════════════════════

class MountScanWorker(QThread):
    """Detects ZFS pools and Apple RAID sets and their mount status."""
    result_ready = Signal(list)   # list[dict]

    def run(self):
        volumes: list[dict] = []

        # ── ZFS pools ─────────────────────────────────────────────
        zpool_bin = shutil.which("zpool") or ZPOOL
        if os.path.exists(zpool_bin):
            try:
                # Imported (mounted) pools
                r = subprocess.run(
                    [zpool_bin, "list", "-H", "-o", "name,health"],
                    capture_output=True, text=True, timeout=15,
                )
                for line in r.stdout.strip().splitlines():
                    parts = line.strip().split("\t")
                    if parts[0]:
                        name   = parts[0]
                        health = parts[1] if len(parts) > 1 else "—"
                        volumes.append({
                            "name":    name,
                            "backend": "ZFS",
                            "status":  "Mounted",
                            "health":  health,
                            "device":  name,
                        })

                # Available (not yet imported) pools — needs sudo
                r2 = subprocess.run(
                    ["sudo", zpool_bin, "import"],
                    capture_output=True, text=True, timeout=15,
                )
                for m in re.finditer(r"^\s+pool:\s+(.+)$", r2.stdout, re.M):
                    pname = m.group(1).strip()
                    if not any(v["name"] == pname for v in volumes):
                        volumes.append({
                            "name":    pname,
                            "backend": "ZFS",
                            "status":  "Unmounted",
                            "health":  "—",
                            "device":  pname,
                        })
            except Exception:
                pass

        # ── Apple RAID sets ───────────────────────────────────────
        try:
            r = subprocess.run(
                ["diskutil", "appleRAID", "list"],
                capture_output=True, text=True, timeout=15,
            )
            # Each set header looks like:  /dev/diskN  *SetName  Online|Degraded…
            for m in re.finditer(
                r"(/dev/disk\d+)\s+\*?(.+?)\s+(Online|Degraded|Offline|Rebuilding)",
                r.stdout,
            ):
                dev, name, health = m.group(1), m.group(2).strip(), m.group(3).strip()
                volumes.append({
                    "name":    name,
                    "backend": "Apple RAID",
                    "status":  "Mounted" if health == "Online" else health,
                    "health":  health,
                    "device":  dev,
                })
        except Exception:
            pass

        self.result_ready.emit(volumes)


class MountActionWorker(QThread):
    """Mounts or unmounts/ejects a RAID volume."""
    log_line = Signal(str)
    done     = Signal(bool, str)  # success, message

    def __init__(self, action: str, volume: dict):
        super().__init__()
        self.action = action   # "mount" | "unmount"
        self.volume = volume

    def run(self):
        if self.volume["backend"] == "ZFS":
            self._zfs_action()
        elif self.volume["backend"] == "Apple RAID":
            self._apple_raid_action()
        else:
            self.done.emit(False, "Unknown backend.")

    def _zfs_action(self):
        zpool_bin = shutil.which("zpool") or ZPOOL
        name = self.volume["name"]
        if self.action == "unmount":
            cmd      = ["sudo", zpool_bin, "export", name]
            msg_ok   = f"Pool '{name}' exported. Safe to unplug."
            msg_fail = f"Failed to export ZFS pool '{name}'."
        else:
            cmd      = ["sudo", zpool_bin, "import", name]
            msg_ok   = f"Pool '{name}' imported and mounted."
            msg_fail = f"Failed to import ZFS pool '{name}'."
        self._exec(cmd, msg_ok, msg_fail)

    def _apple_raid_action(self):
        device = self.volume["device"]
        name   = self.volume["name"]
        if self.action == "unmount":
            cmd      = ["diskutil", "unmountDisk", device]
            msg_ok   = f"'{name}' unmounted. Safe to unplug."
            msg_fail = f"Failed to unmount '{name}'."
        else:
            cmd      = ["diskutil", "mountDisk", device]
            msg_ok   = f"'{name}' mounted."
            msg_fail = f"Failed to mount '{name}'."
        self._exec(cmd, msg_ok, msg_fail)

    def _exec(self, cmd: list[str], msg_ok: str, msg_fail: str):
        self.log_line.emit("$ " + " ".join(cmd))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            out = (r.stdout + r.stderr).strip()
            if out:
                self.log_line.emit(out)
            if r.returncode == 0:
                self.done.emit(True, msg_ok)
            else:
                self.done.emit(False, f"{msg_fail}\n\n{r.stderr.strip()}")
        except Exception as exc:
            self.done.emit(False, str(exc))


# ══════════════════════════════════════════════════════════════════════════════
#  Mount / Eject Tab
# ══════════════════════════════════════════════════════════════════════════════

class MountWidget(QWidget):
    """Scan RAID volumes, then mount or safely eject them before unplugging."""

    _COLS = ["Name", "Backend", "Status", "Health"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.volumes: list[dict] = []
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 10)
        layout.setSpacing(10)

        info = QLabel(
            "Scan to detect RAID volumes. Select a volume, then use "
            "Mount or Unmount / Eject to safely remove it before unplugging."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #95a5a6;")
        layout.addWidget(info)

        # ── Button row ────────────────────────────────────────────
        btn_row = QHBoxLayout()
        self.btn_scan    = QPushButton("⟳  Scan Volumes")
        self.btn_mount   = QPushButton("▶  Mount")
        self.btn_unmount = QPushButton("⏏  Unmount / Eject")
        self.btn_mount.setEnabled(False)
        self.btn_unmount.setEnabled(False)
        self.btn_unmount.setStyleSheet(
            "QPushButton {"
            "  background-color: #c0392b; color: #fff;"
            "  font-weight: bold; border-radius: 4px; padding: 4px 14px;"
            "}"
            "QPushButton:hover    { background-color: #e74c3c; }"
            "QPushButton:disabled { background-color: #2d2d2d; color: #555; }"
        )
        btn_row.addWidget(self.btn_scan)
        btn_row.addWidget(self.btn_mount)
        btn_row.addWidget(self.btn_unmount)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # ── Volume table ──────────────────────────────────────────
        self.table = QTableWidget(0, len(self._COLS))
        self.table.setHorizontalHeaderLabels(self._COLS)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table)

        # ── Status label ──────────────────────────────────────────
        self.status_lbl = QLabel("Click 'Scan Volumes' to detect RAID volumes.")
        self.status_lbl.setStyleSheet("color: #95a5a6; padding: 4px 0;")
        layout.addWidget(self.status_lbl)

        # ── Output log ────────────────────────────────────────────
        log_grp = QGroupBox("Output Log")
        l_layout = QVBoxLayout(log_grp)
        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("Menlo", 11))
        self.log_edit.setMaximumHeight(130)
        l_layout.addWidget(self.log_edit)
        layout.addWidget(log_grp)

        layout.addStretch()

        self.btn_scan.clicked.connect(self._scan)
        self.btn_mount.clicked.connect(lambda: self._action("mount"))
        self.btn_unmount.clicked.connect(lambda: self._action("unmount"))

    # ── Scan ──────────────────────────────────────────────────────
    def _scan(self):
        self.btn_scan.setEnabled(False)
        self.btn_mount.setEnabled(False)
        self.btn_unmount.setEnabled(False)
        self.status_lbl.setText("Scanning for RAID volumes…")
        self.status_lbl.setStyleSheet("color: #95a5a6; padding: 4px 0;")
        self.table.setRowCount(0)
        self.volumes = []

        self._scan_worker = MountScanWorker()
        self._scan_worker.result_ready.connect(self._on_scan_done)
        self._scan_worker.start()

    def _on_scan_done(self, volumes: list[dict]):
        self.volumes = volumes
        self.table.setRowCount(len(volumes))

        for row, v in enumerate(volumes):
            for col, key in enumerate(["name", "backend", "status", "health"]):
                item = QTableWidgetItem(v[key])
                item.setTextAlignment(Qt.AlignCenter)
                if key == "status":
                    if v[key] == "Mounted":
                        item.setForeground(QColor(COLORS["green"]))
                    elif v[key] == "Unmounted":
                        item.setForeground(QColor(COLORS["gray"]))
                    else:
                        item.setForeground(QColor(COLORS["orange"]))
                self.table.setItem(row, col, item)

        self.btn_scan.setEnabled(True)
        n = len(volumes)
        self.status_lbl.setText(
            f"Found {n} RAID volume{'s' if n != 1 else ''}. "
            "Select one to mount or eject."
            if n else "No RAID volumes detected. Make sure your enclosure is connected."
        )

    # ── Selection ─────────────────────────────────────────────────
    def _on_selection_changed(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.volumes):
            self.btn_mount.setEnabled(False)
            self.btn_unmount.setEnabled(False)
            return
        is_mounted = self.volumes[row]["status"] == "Mounted"
        self.btn_mount.setEnabled(not is_mounted)
        self.btn_unmount.setEnabled(is_mounted)

    # ── Mount / Unmount ───────────────────────────────────────────
    def _action(self, action: str):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.volumes):
            return
        v = self.volumes[row]

        if action == "unmount":
            answer = QMessageBox.question(
                self, "Confirm Eject",
                f"Safely eject '{v['name']}'?\n\n"
                "Make sure all apps using this volume are closed first.",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        self.btn_mount.setEnabled(False)
        self.btn_unmount.setEnabled(False)
        self.btn_scan.setEnabled(False)
        self.log_edit.clear()
        verb = "Mounting" if action == "mount" else "Ejecting"
        self.log_edit.append(f"{verb} '{v['name']}'…\n")

        self._action_worker = MountActionWorker(action, v)
        self._action_worker.log_line.connect(self.log_edit.append)
        self._action_worker.done.connect(
            lambda ok, msg: self._on_action_done(ok, msg)
        )
        self._action_worker.start()

    def _on_action_done(self, success: bool, msg: str):
        self.log_edit.append(f"\n{'✅' if success else '❌'}  {msg}")
        if success:
            QMessageBox.information(self, "Success", msg)
            self.status_lbl.setStyleSheet("color: #2ecc71; padding: 4px 0;")
            self.status_lbl.setText(msg)
        else:
            QMessageBox.critical(self, "Operation Failed", msg)
            self.status_lbl.setStyleSheet("color: #e74c3c; padding: 4px 0;")
            self.status_lbl.setText("Operation failed. See log for details.")
        self._scan()   # refresh the volume list after any change


# ══════════════════════════════════════════════════════════════════════════════
#  Main Window
# ══════════════════════════════════════════════════════════════════════════════

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Raid-Zilla — RAID 5 Manager")
        self.setMinimumSize(860, 640)
        self.resize(960, 700)
        _apply_dark_theme(QApplication.instance())
        self._build_ui()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header bar ────────────────────────────────────────────
        header = QFrame()
        header.setFixedHeight(58)
        header.setStyleSheet(
            "QFrame { background: #12121f; border-bottom: 2px solid #e74c3c; }"
        )
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(18, 0, 18, 0)

        title_lbl = QLabel("RAID-ZILLA")
        title_lbl.setFont(QFont("Helvetica Neue", 20, QFont.Bold))
        title_lbl.setStyleSheet("color: #e74c3c; letter-spacing: 3px;")

        sub_lbl = QLabel("RAID 5 Manager")
        sub_lbl.setFont(QFont("Helvetica Neue", 12))
        sub_lbl.setStyleSheet("color: #888; margin-left: 10px;")

        h_row.addWidget(title_lbl)
        h_row.addWidget(sub_lbl)
        h_row.addStretch()
        root.addWidget(header)

        # ── Tabs ──────────────────────────────────────────────────
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        self.drives_tab  = DrivesWidget()
        self.create_tab  = CreateRaidWidget()
        self.monitor_tab = MonitorWidget()
        self.mount_tab   = MountWidget()

        self.tabs.addTab(self.drives_tab,  "💾  Drives")
        self.tabs.addTab(self.create_tab,  "⚙   Create RAID 5")
        self.tabs.addTab(self.monitor_tab, "📊  Monitor")
        self.tabs.addTab(self.mount_tab,   "⏏   Mount / Eject")

        root.addWidget(self.tabs)

        # Wire drive selection → create tab
        self.drives_tab.selection_changed.connect(self.create_tab.set_selected_paths)

        # Status bar
        backend = detect_backend()
        if backend == "softraid":
            backend_msg = "Backend: SoftRAID"
        elif backend == "zfs":
            backend_msg = "Backend: OpenZFS (raidz)"
        else:
            backend_msg = "⚠  No RAID 5 backend — install SoftRAID or OpenZFS"
        self.statusBar().showMessage(
            f"Raid-Zilla ready  •  {backend_msg}  •  Scan Drives to begin"
        )


# ── Dark theme ────────────────────────────────────────────────────────────────

def _apply_dark_theme(app: QApplication):
    app.setStyle("Fusion")
    palette = QPalette()
    bg      = QColor("#1e1e2e")
    bg_alt  = QColor("#181825")
    text    = QColor("#cdd6f4")
    base    = QColor("#181825")
    btn     = QColor("#313244")
    hi      = QColor("#89b4fa")
    hi_text = QColor("#1e1e2e")

    palette.setColor(QPalette.Window,          bg)
    palette.setColor(QPalette.WindowText,      text)
    palette.setColor(QPalette.Base,            base)
    palette.setColor(QPalette.AlternateBase,   bg_alt)
    palette.setColor(QPalette.Text,            text)
    palette.setColor(QPalette.Button,          btn)
    palette.setColor(QPalette.ButtonText,      text)
    palette.setColor(QPalette.Highlight,       hi)
    palette.setColor(QPalette.HighlightedText, hi_text)
    palette.setColor(QPalette.Link,            QColor("#89dceb"))
    palette.setColor(QPalette.ToolTipBase,     bg_alt)
    palette.setColor(QPalette.ToolTipText,     text)
    app.setPalette(palette)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("Raid-Zilla")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
