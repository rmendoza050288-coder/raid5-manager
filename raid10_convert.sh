#!/bin/zsh
# ============================================================
#  raid10_convert.sh
#  Converts Raid-Zilla_V3 from RAID 0 (stripe) to RAID 10
#  (4 mirrored pairs, then striped together)
#
#  Layout:
#    Mirror 1: disk4  + disk5
#    Mirror 2: disk6  + disk7
#    Mirror 3: disk8  + disk9
#    Mirror 4: disk10 + disk11
#    Stripe across all 4 mirrors  →  ~40 TB usable
#
#  Fault tolerance: survives 1 drive failure per mirror pair
#  (up to 4 simultaneous failures if one per pair)
# ============================================================

set -euo pipefail

RAID_UUID="YOUR-RAID-UUID-HERE"   # Replace with your array's UUID (diskutil appleRAID list)
FINAL_NAME="Raid-Zilla_V3"
MEMBER_DISKS=(disk4 disk5 disk6 disk7 disk8 disk9 disk10 disk11)

# ── Poll until a named RAID set reaches Online status ───────
wait_for_online() {
    local name="$1"
    local max=120
    local elapsed=0
    local raid_status=""
    printf "      Waiting for %s to come Online" "$name"
    while [[ $elapsed -lt $max ]]; do
        raid_status=$(diskutil appleRAID list 2>/dev/null \
            | awk -v n="$name" '/^Name:/{cur=$2} cur==n && /^Status:/{print $2; exit}')
        if [[ "$raid_status" == "Online" ]]; then
            echo " → Online."
            return 0
        fi
        sleep 3
        elapsed=$((elapsed + 3))
        printf "."
    done
    echo " → TIMEOUT (last status: ${raid_status:-unknown})"
    return 1
}

# ── Must run as root ────────────────────────────────────────
if [[ $EUID -ne 0 ]]; then
    echo "This script must be run with sudo."
    echo "Usage: sudo zsh raid10_convert.sh"
    exit 1
fi

echo ""
echo "======================================================"
echo "  Raid-Zilla_V3: RAID 0 → RAID 10 Conversion"
echo "======================================================"
echo ""
echo "  Mirror 1: disk4  + disk5  (Seagate ST10000VN0004)"
echo "  Mirror 2: disk6  + disk7  (Seagate ST10000VN0004)"
echo "  Mirror 3: disk8  + disk9  (Seagate ST10000VN0004)"
echo "  Mirror 4: disk10 + disk11 (ST10000VN0004 + ST10000VN0008)"
echo ""
echo "  Usable capacity: ~40 TB"
echo "  Fault tolerance: 1 drive failure per mirror pair"
echo ""
echo "  *** ALL DATA ON THE ARRAY WILL BE ERASED ***"
echo ""
read "CONFIRM?  Type YES to continue: "
if [[ "$CONFIRM" != "YES" ]]; then
    echo "Aborted."
    exit 0
fi
echo ""

# ── Step 1: Delete existing RAID 0 ─────────────────────────
echo "[1/5] Removing existing RAID 0 stripe set (if present)..."

# Kill mds (Spotlight) — only process holding the volume open — then
# use hdiutil detach -force which bypasses DiskArbitration entirely
echo "      Killing Spotlight indexer and force-detaching RAID volume..."
killall -9 mds mds_stores 2>/dev/null || true
hdiutil detach -force disk12 2>&1 || true
sleep 2

echo "      Deleting RAID set (if it exists)..."
diskutil appleRAID delete "$RAID_UUID" 2>&1 || true
sleep 3
echo "      Done."
echo ""

# ── Step 2: Erase all 8 member disks (fresh GPT) ───────────
echo "[2/5] Erasing all 8 member disks with clean GPT partition tables..."
for d in "${MEMBER_DISKS[@]}"; do
    printf "      %-8s ... " "$d"
    diskutil eraseDisk free UNTITLED GPT "$d" > /dev/null 2>&1 && echo "OK" || echo "FAILED (check disk manually)"
done
sleep 2
echo ""

# ── Step 3: Create 4 RAID 1 (mirror) pairs ─────────────────
echo "[3/5] Creating 4 RAID 1 mirror pairs..."

echo "      Creating RZ_Mirror_1 (disk4 + disk5)..."
diskutil appleRAID create mirror "RZ_Mirror_1" "Journaled HFS+" disk4 disk5
wait_for_online "RZ_Mirror_1"

echo "      Creating RZ_Mirror_2 (disk6 + disk7)..."
diskutil appleRAID create mirror "RZ_Mirror_2" "Journaled HFS+" disk6 disk7
wait_for_online "RZ_Mirror_2"

echo "      Creating RZ_Mirror_3 (disk8 + disk9)..."
diskutil appleRAID create mirror "RZ_Mirror_3" "Journaled HFS+" disk8 disk9
wait_for_online "RZ_Mirror_3"

echo "      Creating RZ_Mirror_4 (disk10 + disk11)..."
diskutil appleRAID create mirror "RZ_Mirror_4" "Journaled HFS+" disk10 disk11
wait_for_online "RZ_Mirror_4"

# Final settle time before stripe creation
sleep 5
echo ""

# ── Step 4: Identify the new mirror virtual disk nodes ──────
echo "[4/5] Identifying mirror virtual disk nodes..."

MIRROR_NODES=($(diskutil appleRAID list 2>/dev/null \
    | awk '/^Name:/{name=$2} /Type:.*Mirror/{is_mirror=1} is_mirror && /Device Node:/{print $NF; is_mirror=0}'))

if [[ ${#MIRROR_NODES[@]} -ne 4 ]]; then
    echo ""
    echo "ERROR: Expected 4 mirror virtual disks, found ${#MIRROR_NODES[@]}."
    echo "Current RAID state:"
    diskutil appleRAID list
    echo ""
    echo "Resolve the mirror creation issue above, then manually run:"
    echo "  sudo diskutil appleRAID create stripe \"$FINAL_NAME\" \"Journaled HFS+\" <disk_m1> <disk_m2> <disk_m3> <disk_m4>"
    exit 1
fi

echo "      Mirror nodes: ${MIRROR_NODES[*]}"
echo ""

# ── Step 5: Stripe the 4 mirrors (RAID 10) ─────────────────
echo "[5/5] Creating RAID 0 stripe across the 4 mirrors (RAID 10 complete)..."
diskutil appleRAID create stripe "$FINAL_NAME" "Journaled HFS+" "${MIRROR_NODES[@]}"
sleep 5

echo ""
echo "======================================================"
echo "  RAID 10 conversion complete!"
echo "======================================================"
echo ""
diskutil appleRAID list
echo ""
df -h /Volumes/"$FINAL_NAME" 2>/dev/null || true
echo ""
echo "Run this to verify SMART data now that smartmontools is installed:"
echo "  sudo smartctl -d sat -a /dev/disk4"
