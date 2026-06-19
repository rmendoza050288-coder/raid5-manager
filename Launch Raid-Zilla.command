#!/bin/zsh
# Double-click this file to launch Raid-Zilla

# Change to the app directory
cd "$(dirname "$0")"

# Ensure ZFS binaries are on PATH
export PATH="/usr/local/zfs/bin:$PATH"

# Auto-import the ZFS pool if it isn't already active
if ! zpool list Raid-Zilla_V3 &>/dev/null; then
    echo "Importing Raid-Zilla_V3 pool..."
    sudo zpool import -d /dev Raid-Zilla_V3
fi

# Ensure the current user owns the pool root so it is writable
POOL_MOUNT="/Volumes/Raid-Zilla_V3"
CURRENT_USER=$(whoami)
if [[ -d "$POOL_MOUNT" && "$(stat -f '%Su' "$POOL_MOUNT")" != "$CURRENT_USER" ]]; then
    echo "Fixing pool ownership for $CURRENT_USER..."
    sudo chown "$CURRENT_USER" "$POOL_MOUNT"
fi

# Launch the app
python3 raid5_manager.py
