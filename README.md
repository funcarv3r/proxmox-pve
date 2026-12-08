# Proxmox PVE für Home Assistant

Zeigt Updates, Speicher und Backups eines Proxmox-VE-Hosts in Home Assistant an
und lässt dich Backups direkt aus Home Assistant einrichten.

Nichts passiert automatisch: Updates werden nur installiert und der Host nur neu
gestartet, wenn du den jeweiligen Knopf drückst.

## Funktionen

**Updates**
- Anzahl verfügbarer Updates mit Paketliste
- eigener Sensor für Kernel-Updates
- „Neustart erforderlich“, sobald ein neuerer Kernel installiert ist als gerade läuft
- Knöpfe: Paketlisten aktualisieren, Host neu starten, Updates installieren (letzterer nur mit SSH, siehe unten)

**Speicher**
- je Speicher (local, local-lvm, NAS, …) ein eigenes Gerät mit Belegt, Frei, Gesamt und Belegung in %
- neu angelegte Speicher erscheinen automatisch

**Backups**
- Einrichten über *Konfigurieren → Backup einrichten*: Speicher, Wochentage, Uhrzeit,
  VMs/Container, Modus und Aufbewahrung
- Die Integration legt dafür in Proxmox einen normalen Backup-Job mit der ID
  `homeassistant` an. Du siehst ihn auch unter *Rechenzentrum → Backup*, und er läuft
  auch, wenn Home Assistant aus ist.
- Sensoren: Zeitplan, nächstes Backup, letztes Backup, Ergebnis, Anzahl Backups auf dem Speicher
- Schalter „Backup aktiv“, Knopf „Backup jetzt starten“
- Bestehende Backup-Jobs werden im Sensor „Backup-Jobs“ angezeigt, aber nicht verändert.

## Installation über HACS

1. HACS → oben rechts ⋮ → *Benutzerdefinierte Repositories*
2. URL dieses Repositories eintragen, Typ *Integration*, hinzufügen.
3. „Proxmox PVE“ suchen, herunterladen, Home Assistant neu starten.
4. *Einstellungen → Geräte & Dienste → Integration hinzufügen → Proxmox PVE*

## API-Token in Proxmox anlegen

Am einfachsten in der Shell des PVE-Hosts (*Node → Shell*):

```bash
pveum role add HomeAssistant -privs "Sys.Audit Sys.Modify Sys.PowerMgmt Datastore.Audit Datastore.Allocate Datastore.AllocateSpace VM.Audit VM.Backup"
pveum user add homeassistant@pve --comment "Home Assistant"
pveum acl modify / -user homeassistant@pve -role HomeAssistant
pveum user token add homeassistant@pve ha --privsep 0
```

Der letzte Befehl gibt das Secret **einmalig** aus, gleich kopieren.

In Home Assistant eintragen:
- Host: IP des PVE-Hosts, Port `8006`
- Token-ID: `homeassistant@pve!ha`
- Token-Secret: das ausgegebene Secret
- SSL-Zertifikat prüfen: aus, solange PVE das selbstsignierte Zertifikat nutzt

Wozu die Rechte gebraucht werden:

| Recht | wofür |
|---|---|
| Sys.Audit | Status, Updates, Kernel, Aufgabenliste |
| Sys.Modify | Paketlisten aktualisieren, Backup-Job anlegen/ändern |
| Sys.PowerMgmt | Neustart-Knopf |
| Datastore.Audit | Speicher und Backup-Dateien anzeigen |
| Datastore.Allocate | Aufbewahrungsregeln am Backup-Job setzen |
| Datastore.AllocateSpace | Backups auf den Speicher schreiben |
| VM.Audit, VM.Backup | VMs/Container auflisten und sichern |

## Updates installieren (optional, per SSH)

Die Proxmox-API kann Updates anzeigen, aber nicht installieren. Für den Knopf
„Updates installieren“ braucht die Integration deshalb zusätzlich SSH-Zugriff. Ohne
SSH funktioniert alles andere trotzdem, der Knopf fehlt dann nur.

Im Terminal-Add-on von Home Assistant:

```bash
mkdir -p /config/.ssh
ssh-keygen -t ed25519 -f /config/.ssh/id_ed25519 -N "" -C "homeassistant-proxmox"
ssh-copy-id -i /config/.ssh/id_ed25519.pub root@<PVE-IP>
ssh-keyscan -t ed25519 <PVE-IP> > /config/.ssh/known_hosts
```

Dann bei der Einrichtung (oder später unter *Konfigurieren → Update-Installation*)
„Updates per SSH installieren“ einschalten.

Das Update läuft auf dem Host als eigene systemd-Unit `ha-pve-upgrade`
(`apt-get update` + `apt-get dist-upgrade`, vorhandene Konfigurationsdateien
bleiben erhalten). Es läuft weiter, auch wenn Home Assistant dabei neu startet.
Protokoll: `/var/log/ha-pve-upgrade.log`.

## Sicherheitsabfragen

- Installieren wird abgelehnt, wenn gerade ein Backup oder Update läuft.
- Neustart wird abgelehnt, wenn gerade ein Backup oder Update läuft.
- Läuft Home Assistant selbst als VM auf dem Host, ist es nach „Host neu starten“
  weg, bis der Host wieder hochgefahren ist.

## Beispiel: Benachrichtigung bei Kernel-Update

```yaml
alias: Proxmox - Kernel-Update verfügbar
triggers:
  - trigger: numeric_state
    entity_id: sensor.proxmox_pve_kernel_updates
    above: 0
actions:
  - action: notify.notify
    data:
      title: Proxmox
      message: Für den Proxmox-Host ist ein Kernel-Update verfügbar.
mode: single
```

Die Entity-IDs hängen vom Node-Namen ab, bitte unter *Geräte & Dienste* nachsehen.
