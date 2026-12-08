#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared recovery-shell step run after a verified installation (installer r3)."""

# Runs inside the small launcher, after the exact original installer exited 0.
# It clears regenerable boot state under /cache (including /cache/oneui9-metadata:
# aconfig, apex, bootstat, watchdog, staged-install, prefetch) while preserving
# /cache/lost+found, /cache/recovery (queued OpenRecoveryScript / recovery state),
# and /cache/yurom_ota (OTA staging / queued packages). Nothing in /data is ever
# touched: ART boot images and FBE user data stay intact. Failures here only
# produce a warning because the images were already written and verified.
POST_INSTALL_SH = r'''CACHE_DIR=/cache
MOUNTS_FILE=/proc/mounts
mounted_ext4() { awk -v mp="$1" '$2 == mp && $3 == "ext4" { found=1 } END { exit !found }' "$MOUNTS_FILE"; }
wipe_contents() {
    case "$1" in *..*) return 1 ;; "$CACHE_DIR") ;; *) return 1 ;; esac
    [ -n "$CACHE_DIR" ] && [ -d "$1" ] && [ ! -L "$1" ] || return 1
    for entry in "$1"/* "$1"/.[!.]* "$1"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        case "${entry##*/}" in
            lost+found|recovery|yurom_ota)
                if [ -d "$entry" ] && [ ! -L "$entry" ]; then
                    continue
                fi
                ;;
        esac
        rm -rf "$entry" || return 1
    done
    return 0
}
post_install_cleanup() {
    ui 'Clearing /cache (regenerable boot state; keeping recovery and yurom_ota). Apps, accounts and files stay.'
    mounted_ext4 "$CACHE_DIR" || mount "$CACHE_DIR" >/dev/null 2>&1
    if mounted_ext4 "$CACHE_DIR" && wipe_contents "$CACHE_DIR"; then
        ui 'Cleared /cache.'
    else
        ui 'WARNING: /cache was not cleared. Use Wipe > Advanced Wipe > Cache before rebooting.'
    fi
}
'''
