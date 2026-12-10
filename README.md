# PVE Manager für Home Assistant

Eine Home-Assistant-Integration für Proxmox VE. Kein offizielles Produkt von Proxmox.
Proxmox® ist eine eingetragene Marke der Proxmox Server Solutions GmbH.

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

**Geräte in Home Assistant**

| Gerät | Inhalt |
|---|---|
| `1. Node: <name>` | Updates, Kernel, Neustart, Backups |
| `2. VM <ID> <name>` / `2. CT <ID> <name>` | Status, CPU-Auslastung, RAM, Disk-Größe (bei CTs auch Belegung), Startzeit |
| `3. Storage <name>` | Belegt, Frei, Gesamt, Belegung in %, SMART-Status, Temperatur, Verschleiß |
| `4. Disk <modell>` | Datenträger, die keinem Storage zugeordnet sind (z. B. USB-Platte), mit SMART |

Der Eintrag selbst heißt `PVE Manager: <node>`. Die Nummern sorgen dafür, dass Home
Assistant die Geräte in dieser Reihenfolge anzeigt.

Neue VMs, Container, Storages und Datenträger erscheinen automatisch.

SMART-Werte: Die Integration ordnet jedem Storage seine physischen Datenträger zu
(LVM, LVM-Thin, ZFS, Verzeichnis). Die Datenträgerliste steht im Attribut des
Sensors „SMART-Status“. Bei Netzwerkspeichern (NFS, SMB/CIFS, PBS …) gibt es kein
SMART, weil die Platten im NAS stecken. SMART wird nur alle 30 Minuten abgefragt,
damit schlafende Festplatten nicht ständig geweckt werden.

Bei VMs meldet Proxmox die belegte Disk-Größe nicht (nur bei Containern), deshalb
gibt es bei VMs nur die Disk-Größe.

**Backups**
- *Konfigurieren → Backup-Jobs bearbeiten*: alle Backup-Jobs aus Proxmox auswählen und
  ändern (Speicher, Wochentage, Uhrzeit, VMs/Container, Modus, Aufbewahrung, aktiv),
  neue Jobs anlegen oder Jobs löschen. Aufbewahrung überall 0 = Einstellung des Speichers.
- Die Integration legt dafür in Proxmox einen normalen Backup-Job mit der ID
  `homeassistant` an. Du siehst ihn auch unter *Rechenzentrum → Backup*, und er läuft
  auch, wenn Home Assistant aus ist.
- Sensoren: Zeitplan, nächstes Backup, letztes Backup, Ergebnis, Anzahl Backups auf dem Speicher
- Schalter „Backup aktiv“, Knopf „Backup jetzt starten“
- Alle Backup-Jobs stehen zusätzlich im Sensor „Backup-Jobs“.

## Installation über HACS

1. HACS → oben rechts ⋮ → *Benutzerdefinierte Repositories*
2. URL dieses Repositories eintragen, Typ *Integration*, hinzufügen.
3. „PVE Manager“ suchen, herunterladen, Home Assistant neu starten.

## Einrichtung

*Einstellungen → Geräte & Dienste → Integration hinzufügen → PVE Manager*. Danach
wählst du zwischen zwei Wegen.

### Automatisch mit root-Passwort (empfohlen)

Du gibst nur IP und root-Passwort ein. Die Integration legt dann selbst an:

- die Rolle `HomeAssistant` mit genau den nötigen Rechten (siehe Tabelle)
- den Benutzer `homeassistant@pve` und einen API-Token für ihn
- optional einen SSH-Schlüssel für die Update-Installation: Er wird erzeugt, unter
  `/config/.ssh/proxmox_pve_<IP>` gespeichert und auf dem Host in
  `/root/.ssh/authorized_keys` eingetragen.

Das root-Passwort wird nur dafür verwendet und **nicht gespeichert**. Danach arbeitet
die Integration ausschließlich mit Token und Schlüssel.

Ist für root die Zwei-Faktor-Anmeldung aktiv, geht dieser Weg nicht. Dann den manuellen
Weg nutzen.

### Manuell mit vorhandenem API-Token

Token in der Shell des PVE-Hosts anlegen (*Node → Shell*):

```bash
pveum role add HomeAssistant -privs "Sys.Audit Sys.Modify Sys.PowerMgmt Datastore.Audit Datastore.Allocate Datastore.AllocateSpace VM.Audit VM.Backup"
pveum user add homeassistant@pve --comment "Home Assistant"
pveum acl modify / -user homeassistant@pve -role HomeAssistant
pveum user token add homeassistant@pve ha --privsep 0
```

Der letzte Befehl gibt das Secret **einmalig** aus. In Home Assistant trägst du dann
Token-ID `homeassistant@pve!ha` und das Secret ein. Im nächsten Schritt kannst du für
die Update-Installation das root-Passwort eingeben. Dann wird der SSH-Schlüssel auch
hier automatisch eingerichtet.

### Rechte der Rolle

| Recht | wofür |
|---|---|
| Sys.Audit | Status, Updates, Kernel, Aufgabenliste |
| Sys.Modify | Paketlisten aktualisieren, Backup-Job anlegen/ändern |
| Sys.PowerMgmt | Neustart-Knopf |
| Datastore.Audit | Speicher und Backup-Dateien anzeigen |
| Datastore.Allocate | Aufbewahrungsregeln am Backup-Job setzen |
| Datastore.AllocateSpace | Backups auf den Speicher schreiben |
| VM.Audit, VM.Backup | VMs/Container auflisten und sichern |

### SSL-Zertifikat

„SSL-Zertifikat prüfen“ bleibt aus, solange PVE sein selbstsigniertes Zertifikat nutzt.

## Updates installieren (SSH)

Die Proxmox-API kann Updates anzeigen, aber nicht installieren. Der Knopf
„Updates installieren“ braucht daher einen SSH-Schlüssel. Bei der automatischen
Einrichtung wird er gleich mit angelegt. Nachträglich geht das unter
*Konfigurieren → Update-Installation (SSH)*: Haken setzen, root-Passwort eintragen, fertig.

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
