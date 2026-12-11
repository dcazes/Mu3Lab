# Storage plan: one page for every drive, folder and backup location

Status: **library moves built 2026-12-01** (Settings → Storage, Where your libraries are; ctl/drives/libraries.py).
Earlier: **shared folders built 2026-11-28** (uncommitted on feature/home-apps-layout): Settings →
Storage (drives, where things are, shared folders, media, backups), per-person access in People,
Nextcloud mounts, read-only backups, new/missing-drive notices. **Not built yet:** the
"Where things go" moves (shown read-only), Immich photos in Nextcloud, restore/uninstall layout
steps. Written 2026-11-28 after the owner chose option A (a Mu3Lab-wide "Shared folders" model)
over per-app setup steps or Nextcloud's own admin page.

Build decisions (owner, 2026-11-28): each **top-level folder** of a drive is its own shared folder
(never the drive's top, so a missing drive can't fill the main drive); the backups are given to the
desktop login read-only (0440/0550) with Nextcloud's group reading, and only the encrypted
repository is shown, not Restores; **media libraries get per-person access too** (default as before:
everyone edits, Add torrents admins only).

Goal: on any machine — one drive or five, SSD or HDD, internal or USB — a person picks
*where kinds of things live* once, in plain words, and Mu3Lab does the folders, moves,
permissions, Nextcloud mounts, backups and "drive missing" safety by itself.

---

## 1. What Mu3Lab stores today (measured on this machine)

Everything sits under `/srv/mu3lab` on the main drive, in four roots, except the backups,
which the owner already moved to the Storage drive.

| Root | What is in it | Size here | Notes |
|---|---|---|---|
| `data/` | ~45 apps' databases, config, and **personal libraries** | 89 GB | Immich photos alone are 70 GB |
| `media/` | 7 shared libraries: movies, shows, audiobooks, podcasts, roms, downloads, add-torrents | 71 GB | Declared per app in `app.yaml` `media:`; Nextcloud shows them all |
| `backups/` → `/mnt/storage/mu3lab-backups` | Kopia repository + restores | moved | Already has a drive picker, marker file, move job |
| `state/`, `projects/` | Mu3Lab's own records and rendered app setups | 25 MB | Stay on the main drive, always |
| *(outside Mu3Lab)* `/var/lib/docker` | App programs (images) | **138 GB** | The single biggest thing on the main drive |

Inside `data/` there are really four different kinds of thing mixed together, and they want
different drives:

| Kind | Examples | Wants |
|---|---|---|
| **App internals** | Postgres/Redis/SQLite, config, logs | Fast drive (SSD), backed up as dumps. Never shown in Nextcloud — editing them breaks apps. |
| **Personal libraries** | Immich photos, Nextcloud people's files, Paperless documents, Outline files, LibreChat uploads, Navidrome music, AdventureLog media | Big, irreplaceable, backed up. Fine on a slower big drive. |
| **Re-downloadable** | Ollama models (7.8 GB), Speaches models, Dawarich map index (7.4 GB), Jellyfin cache | Fast drive if possible, **never backed up** (already excluded). |
| **Drop folders** | Paperless "consume", Dawarich "watched", qBittorrent "add-torrents" | Small, wanted in Nextcloud so people can drop files in. |

## 2. How other systems do it (what to copy, what to avoid)

| System | Model | Take | Avoid |
|---|---|---|---|
| **Home Assistant OS** | Drives get a *purpose*: Media, Backup, Share. "Move data disk" moves everything in one go. | **Purpose-based choices** — the simplest UI in the field. | Moving *everything* as one unit is too coarse for big media. |
| **CasaOS / ZimaOS** | Fixed folders: AppData, Media, Downloads, Backups; apps auto-mapped to them. | **Fixed, named categories apps plug into** — no per-app path questions. | Its drive "merge" (mergerfs) hides which drive holds what. |
| **Synology DSM** | Storage Manager (drives) + Shared Folders (per-user Read/Write, Read-only, No access) + installer asks which volume. | **Shared Folders with a per-person access grid**, read-only as a first-class choice. | Many screens; volume choice buried in each package. |
| **Unraid** | "Shares" per purpose (appdata, media, backups) with primary/secondary storage; a "mover" migrates files. | **Per-share drive choice + a mover job.** | Huge option surface (split levels, allocation methods). |
| **TrueNAS SCALE** | Datasets; each app storage item is "automatic" or "host path"; ACL presets for apps. | **"Automatic unless you choose"** and **ACL presets** for app users. | Asking a host path per app per volume — too technical. |
| **YunoHost** | Install-time questions per app; one shared "multimedia" tree all apps use. | **One shared multimedia tree** (Mu3Lab already does this with `media/`). | Per-app install questions for storage. |

**Conclusion:** purposes, not paths (Home Assistant, CasaOS) + Shared Folders with a
per-person read/write/read-only grid (Synology) + automatic layout with a mover for changes
(Unraid, TrueNAS). Apps never ask storage questions; they declare what *kind* of folder they
need in `app.yaml`, as `media:` already does.

## 3. The page (recommended layout)

**Settings → Storage**, administrators only. Three cards, top to bottom. Default is
automatic; nothing needs touching on a one-drive machine.

```
┌ Drives ─────────────────────────────────────────────────────────────┐
│ ● Main drive    Samsung NVMe · SSD    ████████████░░  56 GB free    │
│ ● Storage       WD Blue · SSD         █████░░░░░░░░  324 GB free    │
│ ○ Windows       NTFS · can't be used (Windows' own drive)           │
│                                                                     │
│ A new drive "Backup2" (2 TB) was found.  [ Use it… ]                │
└─────────────────────────────────────────────────────────────────────┘

┌ Where things go ───────────────────────────── [ Suggested layout ] ┐
│ Apps and databases        Main drive (fixed)                        │
│ Photos and personal files [ Main drive   ▾ ]   94 GB                │
│ Movies, shows and music   [ Storage      ▾ ]   71 GB                │
│ AI models and caches      [ Main drive   ▾ ]   18 GB · not backed up│
│ Shared folders            [ Storage      ▾ ]  126 GB                │
│ Backups                   [ Storage      ▾ ]  ✓ different drive     │
│                                                                     │
│ Changing a drive moves the files: copy, check, switch, then remove  │
│ the old copy. Apps using them pause for the switch only.           │
└─────────────────────────────────────────────────────────────────────┘

┌ Shared folders ─────────────────────────────────── [ + New folder ]┐
│ Name           Drive     Who can see              In Nextcloud     │
│ Files          Storage   Dan, Laura   (edit)      ✓                │
│ Movies         Storage   Everyone     (edit)      ✓  from Jellyfin │
│ Add torrents   Storage   Admins       (edit)      ✓  from qBit…    │
│ Backups        Storage   Admins       (view only) ✓  can't change  │
│ Laura's photos Main      Laura        (view only) ✓  from Immich   │
└─────────────────────────────────────────────────────────────────────┘
```

**Settings → People → (person)** gets a *Folders* list: each shared folder with
`No access / View / Edit`. Same data as the grid above, seen per person.

### Simplicity rules
- **Automatic first.** On install and whenever a new drive appears, Mu3Lab proposes a layout
  ("Suggested layout": apps/DBs and AI models on the fastest drive; backups on a *different
  physical* drive; media and shared folders on the largest; personal files with apps unless
  the main drive is small). One button accepts it.
- **Purposes, not paths.** No path is ever typed. Advanced: show the real path under each row.
- **Every change is a move job** (the backup move already proves the pattern: pause, copy,
  compare, switch, verify, remove old). Free-space check before starting.
- **One place.** The Backup-drive picker in Security & backups becomes a link to this page.

## 4. Nextcloud's access (owner's rule: everything, but backups read-only)

| Folder | Nextcloud sees | How enforced |
|---|---|---|
| Shared folders (Files…) | Read/write, per-person | Nextcloud mount "applicable users"; disk ACL |
| Media libraries | Read/write, everyone (as today) | Existing `media.sh` |
| Drop folders (consume, watched, add-torrents) | Write, owner/admins | New, same mechanism |
| **Backups** | **View, download, share links; no edit/delete** | Bind-mounted **`:ro`** into the container — the kernel refuses writes, so no Nextcloud setting can undo it |
| **Immich photos** | Each person's own, **view only** | Requires Immich's *storage template* (files named `person/year/month/name.jpg` instead of IDs); `:ro` mount, one mount per person. No second copy. |
| App internals (databases, config) | **Never** | Not mounted |

The Immich row is what removes the "3rd and 4th copy" worry: photos stay in Immich, Nextcloud
only looks at them, and Kopia backs them up once.

## 5. Everything the page must handle on other people's machines

**Drives**
1. Detect drives (`lsblk`, already in `backup_location.choices`), label SSD vs HDD (`ROTA`),
   size, free, model, and *physical disk* (two partitions on one disk are not "a different
   drive" for backups — already tracked).
2. Formats: ext4/xfs/btrfs/f2fs usable. **NTFS/exFAT/FAT**: no Linux permissions/ACLs → offer
   *view-only import* or nothing; never databases or backups there.
3. Windows / dual-boot partitions and the boot/EFI partitions: never offered.
4. Drives mounted only at desktop login (`/media/<user>/…`): explain, and offer "Mount at
   startup" (writes an fstab line by UUID with `nofail`) — this is a system change, so an
   explicit confirm step.
5. Brand-new unformatted drive: **Mu3Lab never formats.** Show a guided terminal command
   (like the existing `setup-storage-drive.sh` deliverable), with a typed confirmation.
6. Encrypted (LUKS) drives that need a passphrase at boot: detected as "locked", not usable
   until unlocked; warn that unattended reboots will leave it missing.
7. Network shares (NAS, NFS/SMB): **later**; media and backups only, never databases.

**Missing drive safety (owner: Nextcloud must not fail)**
8. Every Mu3Lab folder on a drive carries a **marker file** (the backup drive's design).
   No marker → that drive is "missing".
9. Containers see drives through a **live (`rslave`) mount of the drive's mount point**, so
   unplug/replug is noticed without restarts.
10. Missing drive → its Nextcloud folders are hidden (unavailable, never an empty folder that
    fills the main drive), apps whose *data* is there stay stopped with "Storage drive
    missing", Home shows one warning, backups pause (already). Plugging it back in resumes all
    of it on the next upkeep event.
11. Drives that sleep (USB HDD): checks never wake them more than the hourly upkeep does.

**Permissions**
12. Desktop login (`dak` here — whoever ran install.sh), Nextcloud (`www-data`, uid 33),
    media apps (root), Kopia (root) must all read/write the shared folders. Use **default
    ACLs** (`setfacl -d`) so new files from any side stay editable by the others — not
    `chown -R www-data` as `media.sh` does today (that took ownership away from the desktop
    user). Root work runs in a throwaway container, as the backup move already does: **no
    sudo prompt** after install.
13. Backups: Kopia's files stay root-owned; Nextcloud gets read via ACL only.

**Moves and lifecycle**
14. Move job per purpose: size check, pause affected apps, copy, compare, switch, start,
    remove old. Interruption leaves the old copy in place.
15. Kopia sources follow the folders (backup_service already re-reads mounts).
16. App installs: new apps get their folders on the drive their *purpose* points at;
    `app.yaml` declares the purpose (`media:` exists; add `library:` for personal files and
    `cache:` for re-downloadable).
17. `install.sh --restore` on a new computer: asks for a layout (default: suggested) before
    restoring, since the drives differ.
18. Uninstall: folders on other drives are **kept** unless the person ticks them (as moved
    backups are kept today).
19. Low-space warnings per drive (exists) now point at this page.

**Out of scope for v1 (listed so it is a decision, not an oversight)**
- Moving Docker's own program storage (`/var/lib/docker`, 138 GB here): owner decided not
  movable (re-downloadable programs).
- Pooling drives into one (mergerfs/RAID) — recommend tools, don't build.
- Off-site copies (SFTP, the deferred item) — the read-only Backups folder in Nextcloud plus
  the Nextcloud app on another device is an interim off-site copy.

## 6. Build order (when approved)

1. Purposes in `app.yaml` + runtime roots per purpose (pointer files like `backup-location.json`).
2. Drive card + Where-things-go card + move job (generalise `backup_location.move`).
3. Shared folders: storage model, ACL setup, Nextcloud mounts script (replaces `media.sh`),
   `:ro` Backups folder.
4. People → Folders switches.
5. Immich storage template + per-person read-only Photos in Nextcloud.
6. Missing-drive handling everywhere; restore and uninstall flows.

## 7. Owner decisions (2026-11-28)

1. **Docker programs: not movable, not in Nextcloud.** They are the apps' downloaded
   programs, re-pulled if lost; the page only shows their size.
2. **Immich storage template: off for now.** Owner decides later from the pros and cons
   below; until then Immich photos do not appear in Nextcloud.
   - *Pros:* readable folders (`person/year/month/photo.jpg`); Nextcloud can show each
     person's photos read-only with no second copy; photos stay usable without Immich;
     backups browse by date.
   - *Cons:* Immich moves and renames every existing file once (70 GB here: hours of disk
     work); changing the pattern later moves them again; edits and deletes must still happen
     in Immich (the Nextcloud view must stay read-only or Immich breaks); name clashes get a
     `+1` suffix.
3. **Personal files default to the drive Mu3Lab is on.** A one-drive machine just works, and
   each app's database stays beside its files, so backups and restores keep them in step.
   When that drive runs low, the page suggests moving them to a bigger drive.
4. **NTFS/exFAT/FAT drives: hidden** for now.
5. **New drive found: announced on Home** (administrators), linking to the Storage page.
6. **Desktop login sees every folder**, always (read access at least; shared folders
   read/write, backups read-only).
