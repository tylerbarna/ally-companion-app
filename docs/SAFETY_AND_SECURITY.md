# Safety & Security

## In short

- Ally Companion never changes drivers, BIOS, fan or power limits, or Windows security.
- It shows you what will happen before it changes, moves or deletes anything.
- It copies your saves before restoring a backup, and keeps the files a mod replaces, so you can undo both.
- There is no account and no tracking. Your files go only between your own devices.
- If you pair a computer, setup turns on Windows' remote access (SSH) on the handheld, for private networks only. That computer can then control the handheld. If you pair a phone, it can do what the phone app offers.

## What it contacts on the internet

Only what a feature needs, when you use it. The [privacy policy](PRIVACY.md) has the whole list.

- **Updates:** once a day the app asks GitHub which version is the newest. It sends nothing about you, your version or your games. You can turn this off under **Health & Settings**, **Get Updates**. A new version is downloaded only after you choose **Update Now**, only from this app's own releases on GitHub, and it is checked before it is used: against the published list of checksums, and against GitHub's signed record of where it was built. A copy without the free part `cryptography`, such as the one on a handheld, can only do the first check, and says so before you update.
- **Mods:** searching, installing and checking for updates contacts Nexus Mods, Thunderstore, GitHub and smapi.io. They see the game, your search words, or the names of the mods being checked. Your Nexus key is sent only to Nexus Mods.
- **Saves:** if the free program Ludusavi is installed on the handheld, looking for saves can make it load a newer list of games from GitHub. It says nothing about your games.
- **Game info:** off until you turn it on. Then the name of the game you choose is sent to Steam's store or Wikipedia.
- **Installing a helper:** Moonlight, chiaki-ng, RetroArch and Tailscale come through Windows' own installer. Ludusavi can also come from GitHub.
- **Setting up:** the setup scripts may download Python from python.org if it is missing. On a Mac, the app asks once to get the parts for its own window, phone pairing and some mods from Python's package site, PyPI. Setting up the phone app on a handheld gets one part from there too, and pairing may add OpenSSH Server through Windows.

To report a security problem, see [the security page](https://github.com/tylerbarna/ally-companion-app/security/policy).

The rest of this page has the technical details.

## Drivers, firmware and Windows settings

- **Zero Driver, BIOS, VRAM, TDP, or Security Mutations:** Ally Companion **never** installs, modifies, rolls back, disables, or tweaks GPU, chipset, Wi-Fi, SD card reader, or controller drivers, BIOS/UEFI firmware, UMA VRAM allocations, TDP/fan curves, NPU states, `HKLM` `CsEnabled` keys, Device Manager hardware wake flags, Windows Update driver policies (`ExcludeWUDriversInQualityUpdate`), Smart App Control (`VerifiedAndReputablePolicyState`), Windows Defender, or OEM suites (`Armoury Crate SE`, `Legion Space`, `MSI Center M`).
- **100% Read-Only Hardware & Battery Diagnostics:** Handheld model profile, BIOS version, graphics driver version, battery Design vs Full Charge Wh capacity report, Windows Defender state, Smart App Control status, and disk SMART health are inspected strictly read-only.
- **Reversible Windows Settings Only:**
  - Power presets (`hibernate_on_power_button`, `bag_safe_wake_guard`, and optional `disable_fast_startup`) use standard Windows `powercfg` settings (`SUB_BUTTONS`, `SUB_SLEEP` -> `RTCWAKE` DC = `0`, and `HiberbootEnabled`), recording your prior values first. **Restore Saved Power Settings** puts back only values the app recorded, and only where the app's value is still in place. Fast Startup (`HiberbootEnabled`) is an `HKLM` value and needs Administrator permission.
  - **Startup Apps** modifies strictly `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run` using Windows Task Manager's 12-byte binary enable/disable format — zero `HKLM` edits, zero Windows services touched, never deleting `Run` entries, OEM/security/connectivity apps locked, and a saved copy of the original state for **Restore Original Startup Apps**.
  - **Links from Nexus Mods:** once you choose **Turn On** for "Mod Manager Download", they use `HKCU\Software\Classes\nxm` on Windows, or the default app for `nxm` links on a Mac.
- **Session-1 User-Space Rescue Guardrails:** **Close Gracefully** only asks a program to close and never forces it; **Force Close** is a separate choice. Installers, updaters, and firmware tools cannot be closed. **Unstick Frozen Game** affects only interactive user-session (`SessionId > 0`, `PID > 4`) games and launchers after double atomic PID + executable stem verification against an immutable blocklist protecting Windows OS services, `sshd`, `explorer`, Windows Defender, OEM suites, and Xbox Full Screen Experience.
- **Strictly Scoped Cache Cleanup:** **Free Up Space** looks only at `steamapps\shadercache\<appid>` folders of uninstalled Steam games and at `.ally_staging` upload folders older than 24 hours. It leaves shortcuts to non-Steam games alone and deletes only folders it has listed. It never touches `%LOCALAPPDATA%\AMD\DxCache`, `DxcCache`, `D3DSCache`, `AppData`, or `C:\Windows\*`.

## Storage, microSD NTFS & File Guardrails

1. **Preview Before Every Change & Cross-Surface Lock:** Moving or archiving games, formatting a microSD card, applying presets, backing up or restoring saves, and installing or rolling back mods display a dry-run preview first and take a lock on this computer plus a short-lived lease on the handheld, so the app, the phone app, the command line, and other paired computers refuse to start while one of these is running. Copies older than this version do not know about the handheld lease, so update every paired computer.
2. **Protected System Folders Hard-Blocked:** Writes inside `C:\Windows`, `C:\ProgramData`, `C:\Users` root, Boot/EFI partitions, OEM vendor folders, UNC paths, symlinks, and `..` traversal paths are rejected automatically.
3. **7-Layer Safe microSD `exFAT -> NTFS` Upgrader:**
   - Hard-blocks `C:`, the OS system drive, and Disk 0 at both Python and PowerShell validation layers; refuses USB and SCSI disks that do not report removable media; requires the charger; checks for running launchers, emulators, and programs started from the card; and verifies free staging headroom plus a 15 GiB OS safety reserve. It cannot see every open file, so close other programs that use the card.
   - Backs up every file (including Win32 extended `\\?\` paths longer than 260 characters) into staging with a SHA-256 manifest, then re-reads the whole card and the whole backup and compares every hash. This doubles the reading time on large cards.
   - Right before formatting, repeats the program and charger checks, confirms no file changed since the backup, and confirms the disk number, partition, size, and volume serial number are still those of the card that was backed up.
   - Formats the removable volume to NTFS and grants `*S-1-5-11:(OI)(CI)M` (Authenticated Users Modify) so non-elevated launchers such as Steam and Xbox can write libraries cleanly; if formatting fails, the verified staging backup remains intact and its path is surfaced immediately.
   - Restores all files and checks every restored file's SHA-256 before removing staging. If Windows does not confirm that all data reached the card, staging is kept.
   - If the connection drops during the restore, the backup stays on the handheld. Choose **Finish Restoring Card** on the **Storage & Captures** page to finish. It never formats and never replaces a different file already on the card.
4. **exFAT & Xbox Game Protection + `RC71L` Thermal Advisory:** Keeps Microsoft Store / `XboxGames` titles on NTFS volumes, and surfaces size-aware microSD thermal transfer advisories on original 2023 ASUS ROG Ally (`RC71L`) units.
5. **Graceful Steam Exit & Atomic VDF Verification:** Refuses Steam library moves while Steam is running, dispatches clean Session-1 `steam.exe -shutdown` (never `taskkill /F`), enforces a 2.0 GiB free-space buffer, compares file count and total size (not a hash of each file), and atomically writes + re-parses `libraryfolders.vdf` before deleting source folders.
6. **Honest Backup Results:** A backup that had to skip a locked or unreadable file is reported as incomplete and lists the file. Sync copies Ludusavi backups to this computer, keeps one earlier copy of each game, and puts a game's backup back if the handheld no longer has it. Saves that Ludusavi keeps in the Windows registry are backed up but must be restored in Ludusavi itself. Backups on the handheld are never deleted automatically.
7. **Mandatory Pre-Restore Save & Mod Backups:** Save restores verify SHA-256 digests and record a `pre_restore_<timestamp>` snapshot of current local saves first; mod overwrites and removals record SHA-256 rollback manifests under `ModBackups`, and a rollback can itself be undone.

## Localhost, SSH & Mobile Cryptographic Boundaries

- **On-Demand Execution & Off-by-Default Listeners:** Runs zero persistent daemons on battery. The app stops when you close its window, or when the running task ends. The phone service stays off until you choose **Turn On Phone Pairing**.
- **Localhost `127.0.0.1` + Token + Strict CSP:** The console opens through a one-time link from the launcher; typing its address does not work. Enforces a per-launch CSPRNG token on all `/api/*` endpoints (including media thumbnails rendered via authenticated `data:image/*` reads), validates `Host`/`Origin`/`Referer`, avoids inline `onclick=` attributes, and sends strict `Content-Security-Policy` and `X-Content-Type-Options: nosniff` headers. Zero arbitrary `/exec` endpoints exist on Web or Mobile APIs.
- **Key-Only SSH & Private Firewall (Remote Mode):** `Setup-Handheld-Remote.ps1` disables password authentication, locks `administrators_authorized_keys` ACLs to `SYSTEM` (`*S-1-5-18`) and `Administrators` (`*S-1-5-32-544`), keeps `ListenAddress` unset for boot resilience, self-tests `sshd.exe -t`, and restricts port 22 to **Private** networks. A customized `sshd_config` is never replaced unless you pass `-ReplaceExistingConfig`. Anyone holding the paired private key can run commands on the handheld, with administrator rights if that Windows account is an administrator. Temporary PIN pairing (`pair-host`) runs over TLS for up to 5 minutes. The PIN only stops strangers from raising prompts; what protects you is the 8-character code that both screens show, so approve only if they match. The handheld's SSH host key is pinned during pairing.
- **SPKI-Pinned TLS + Per-Request Ed25519 Mobile Auth:** Phone pairing uses a 120-second single-use `allypair://v1` token binding the server's X.509 `SubjectPublicKeyInfo` SHA-256 fingerprint, signs every HTTP request with Ed25519 + timestamp + replay nonce + body SHA-256, and requires approval for high-impact operations. The approval is part of the signed request and is co-signed by a second key that the phone releases after biometric or screen-lock approval. The phone's operating system enforces this only if biometrics were set up when pairing. Phones paired with an earlier version must be paired again. A phone can unpair only itself, and the TLS certificate can be replaced only from the console, which unpairs every phone.
