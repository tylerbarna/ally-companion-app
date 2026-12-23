# Dockerized ROG Ally Test Appliance

Self-contained OpenSSH + Windows handheld environment simulator for end-to-end integration testing of `ally_companion` over real key-only SSH (`SshTransport`).

## Profiles (`ALLY_SIM_PROFILE`)

- `fresh_rc72la`: ROG Ally X (`RC72LA`, BIOS `RC72LA.313`, 24 GiB RAM, `C:` NTFS only, zero installed games or third-party utilities).
- `brownfield_rc72la`: ROG Ally X (`C:` NTFS + `D:` exFAT, pre-existing SSH public key, multi-drive Steam library with `Stardew Valley` `413150` + SMAPI mod and `Cyberpunk 2077` `1091500`, orphaned `shadercache/999888`, `C:\XboxGames\Halo Infinite`, `Genshin Impact` anti-cheat fixture, EmuDeck + ES-DE + Syncthing `.sync-conflict-` fixture, `ludusavi`, Moonlight, and `chiaki-ng`).
- `dual_ntfs_rc72la`: ROG Ally X (`C:` NTFS + secondary `D:` NTFS with multi-drive Steam library and dual `XboxGames` roots).
- `thermal_rc71l`: 2023 ROG Ally (`RC71L`, BIOS `RC71L.341`, 16 GiB RAM, `C:` NTFS + `D:` exFAT microSD with >20 GiB transfer advisory coverage).

## Running Verification

```bash
python3 tests/docker_ally_sim/verify_sim.py
```
