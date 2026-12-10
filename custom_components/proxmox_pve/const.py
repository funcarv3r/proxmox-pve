"""Konstanten für die Integration PVE Manager."""

from __future__ import annotations

import re
from datetime import timedelta

DOMAIN = "proxmox_pve"

# Config-Entry-Daten
CONF_NODE = "node"
CONF_TOKEN_ID = "token_id"
CONF_TOKEN_SECRET = "token_secret"
CONF_SSH_ENABLED = "ssh_enabled"
CONF_SSH_USERNAME = "ssh_username"
CONF_KEY_FILE = "key_file"
CONF_KNOWN_HOSTS = "known_hosts"

# Optionen
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_PORT = 8006
DEFAULT_SSH_PORT = 22
DEFAULT_SSH_USERNAME = "root"
DEFAULT_KEY_FILE = "/config/.ssh/id_ed25519"
DEFAULT_SCAN_INTERVAL = 5  # Minuten
FAST_SCAN_INTERVAL = 30  # Sekunden, solange Backup oder Update läuft
DISK_SCAN_INTERVAL = timedelta(minutes=30)  # SMART seltener abfragen

# Backup-Job, den Home Assistant verwaltet
BACKUP_JOB_ID = "homeassistant"
# Kommentar unverändert lassen: daran werden bestehende Jobs wiedererkannt
BACKUP_JOB_COMMENT = "Verwaltet von Home Assistant (Proxmox PVE)"

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
BACKUP_MODES = ["snapshot", "suspend", "stop"]
RETENTION_KEYS = ["keep-last", "keep-daily", "keep-weekly", "keep-monthly", "keep-yearly"]

# Kernel-Pakete in der Liste der verfügbaren Updates
KERNEL_PACKAGE_RE = re.compile(
    r"^(proxmox-kernel-|pve-kernel-|proxmox-default-kernel$|linux-image-)"
)
# Installierte Kernel in /apt/versions, z.B. proxmox-kernel-6.8.12-9-pve-signed
INSTALLED_KERNEL_RE = re.compile(
    r"^(?:proxmox|pve)-kernel-(\d+\.\d+\.\d+-\d+-pve)(?:-signed)?$"
)

# --- SSH (nur für die Installation von Updates) ---------------------------
UPGRADE_UNIT = "ha-pve-upgrade"
UPGRADE_LOG = "/var/log/ha-pve-upgrade.log"

SSH_STATUS_SCRIPT = f"""export LANG=C LC_ALL=C
echo '###RUNNING'; systemctl is-active {UPGRADE_UNIT}.service 2>/dev/null || true
echo '###LASTRESULT'; tail -n1 {UPGRADE_LOG} 2>/dev/null || true
"""

UPGRADE_INNER = (
    "export DEBIAN_FRONTEND=noninteractive; "
    "{ echo \"=== Start $(date -Is)\"; "
    "apt-get update && apt-get -y "
    "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
    "dist-upgrade; rc=$?; "
    "echo \"=== Ende $(date -Is)\"; echo \"EXIT=$rc\"; } "
    f"> {UPGRADE_LOG} 2>&1"
)
UPGRADE_COMMAND = (
    f"systemd-run --unit={UPGRADE_UNIT} --collect "
    f"--description='Home Assistant PVE Upgrade' /bin/bash -c '{UPGRADE_INNER}'"
)
