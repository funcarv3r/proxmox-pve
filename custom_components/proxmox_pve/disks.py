"""Physische Datenträger, SMART-Werte und deren Zuordnung zu Storages."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Any

NETWORK_STORAGE_TYPES = {
    "nfs", "cifs", "pbs", "glusterfs", "cephfs", "rbd", "iscsi", "iscsidirect", "esxi",
}

_PARENT_RE = re.compile(
    r"^(/dev/(?:nvme\d+n\d+|mmcblk\d+|sd[a-z]+|vd[a-z]+|hd[a-z]+|xvd[a-z]+))(?:p?\d+)?$"
)


def parent_disk(dev: str) -> str:
    """/dev/sda3 -> /dev/sda, /dev/nvme0n1p3 -> /dev/nvme0n1."""
    match = _PARENT_RE.match(dev)
    return match[1] if match else dev


@dataclass(slots=True)
class DiskInfo:
    devpath: str
    model: str = ""
    serial: str = ""
    vendor: str = ""
    type: str = ""
    size: int | None = None
    used: str = ""
    health: str = ""
    wearout: int | None = None  # verbrauchte Lebensdauer in % (wie in der PVE-Oberfläche)
    by_id: str = ""
    temperature: int | None = None
    power_on_hours: int | None = None

    @property
    def name(self) -> str:
        return os.path.basename(self.devpath)

    @property
    def smart_state(self) -> str:
        health = self.health.upper()
        if health in ("PASSED", "OK"):
            return "ok"
        if health in ("FAILED", "FAILING"):
            return "failed"
        return "unknown"

    def as_dict(self) -> dict[str, Any]:
        return {
            "geraet": self.devpath,
            "modell": self.model,
            "seriennummer": self.serial,
            "typ": self.type,
            "groesse_gib": round(self.size / 1024**3, 1) if self.size else None,
            "smart": self.health or "unbekannt",
            "verschleiss_prozent": self.wearout,
            "temperatur_c": self.temperature,
            "betriebsstunden": self.power_on_hours,
            "verwendung": self.used,
        }


def parse_disk_list(items: list[dict[str, Any]]) -> dict[str, DiskInfo]:
    disks: dict[str, DiskInfo] = {}
    for item in items or []:
        dev = str(item.get("devpath") or "")
        if not dev:
            continue
        wear = item.get("wearout")
        try:
            wear_val = int(wear) if wear not in (None, "", "N/A") else None
        except (TypeError, ValueError):
            wear_val = None
        disks[dev] = DiskInfo(
            devpath=dev,
            model=str(item.get("model") or "").strip(),
            serial=str(item.get("serial") or "").strip(),
            vendor=str(item.get("vendor") or "").strip(),
            type=str(item.get("type") or ""),
            size=item.get("size"),
            used=str(item.get("used") or ""),
            health=str(item.get("health") or ""),
            wearout=wear_val,
            by_id=os.path.basename(str(item.get("by_id_link") or "")),
        )
    return disks


_FIRST_INT = re.compile(r"\d+")


def apply_smart(disk: DiskInfo, smart: dict[str, Any] | None) -> None:
    """Temperatur und Betriebsstunden aus /disks/smart übernehmen."""
    if not smart:
        return
    if smart.get("health"):
        disk.health = str(smart["health"])
    for attr in smart.get("attributes") or []:
        try:
            attr_id = int(attr.get("id"))
        except (TypeError, ValueError):
            continue
        raw = _FIRST_INT.search(str(attr.get("raw") or ""))
        if raw is None:
            continue
        if attr_id in (194, 190) and disk.temperature is None:
            disk.temperature = int(raw[0])
        elif attr_id == 9:
            disk.power_on_hours = int(raw[0])
    text = str(smart.get("text") or "")
    if text:  # NVMe liefert Text
        temp = re.search(r"^Temperature:\s+(\d+)\s+Celsius", text, re.M)
        if temp and disk.temperature is None:
            disk.temperature = int(temp[1])
        hours = re.search(r"^Power On Hours:\s+([\d,.]+)", text, re.M)
        if hours:
            disk.power_on_hours = int(re.sub(r"[,.]", "", hours[1]))


def _match_zfs_leaf(leaf: str, disks: dict[str, DiskInfo]) -> str | None:
    if leaf.startswith("/dev/"):
        return parent_disk(leaf)
    cand = parent_disk(f"/dev/{leaf}")
    if cand in disks:
        return cand
    base = re.sub(r"-part\d+$", "", leaf)
    for dev, disk in disks.items():
        if disk.by_id and disk.by_id == base:
            return dev
        if disk.serial and disk.serial in leaf:
            return dev
    return None


def _zfs_leaves(node: dict[str, Any]) -> list[str]:
    children = node.get("children") or []
    if not children:
        return [str(node.get("name") or "")]
    leaves: list[str] = []
    for child in children:
        leaves.extend(_zfs_leaves(child))
    return leaves


def map_storages(
    storage_cfg: dict[str, dict[str, Any]],
    disks: dict[str, DiskInfo],
    lvm: dict[str, Any] | None,
    zfs: dict[str, dict[str, Any]],
    directories: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Storage-Name -> Liste physischer Datenträger (devpath)."""
    vg_disks: dict[str, list[str]] = {}
    for vg in (lvm or {}).get("children") or []:
        devs = {parent_disk(str(pv.get("name") or "")) for pv in vg.get("children") or []}
        vg_disks[str(vg.get("name"))] = sorted(d for d in devs if d)

    pool_disks: dict[str, list[str]] = {}
    for pool, detail in zfs.items():
        devs = {_match_zfs_leaf(leaf, disks) for leaf in _zfs_leaves(detail or {})}
        pool_disks[pool] = sorted(d for d in devs if d)

    mounts = sorted(
        ((str(d.get("path") or ""), parent_disk(str(d.get("device") or ""))) for d in directories or []),
        key=lambda x: len(x[0]),
        reverse=True,
    )
    root_disks = vg_disks.get("pve") or pool_disks.get("rpool") or []

    result: dict[str, list[str]] = {}
    for name, cfg in storage_cfg.items():
        stype = str(cfg.get("type") or "")
        devs: list[str] = []
        if stype in ("lvm", "lvmthin"):
            devs = vg_disks.get(str(cfg.get("vgname") or ""), [])
        elif stype == "zfspool":
            devs = pool_disks.get(str(cfg.get("pool") or "").split("/")[0], [])
        elif stype in ("dir", "btrfs"):
            path = str(cfg.get("path") or "")
            for mount, dev in mounts:
                if mount and (path == mount or path.startswith(mount.rstrip("/") + "/")):
                    devs = [dev]
                    break
            else:
                if not path.startswith(("/mnt/", "/media/")):
                    devs = list(root_disks)
        result[name] = [d for d in devs if d in disks]
    return result
