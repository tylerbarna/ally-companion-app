# Ally Companion Mobile (iOS & Android)

Cross-platform iPhone and Android companion application built with **Expo SDK 52**, **React Native**, **TypeScript**, and **Expo Router** for managing Windows 11 gaming handhelds (`ASUS ROG Ally`, `Ally X`, `ROG Xbox Ally / Ally X`, `Lenovo Legion Go`, `MSI Claw`, `Steam Deck Windows`) locally over Home Wi-Fi or optional Tailscale with zero cloud accounts.

## Progressive Enablement & Pairing Flow

1. **Off-by-Default Encrypted Listener:** In Ally Companion on your PC, Mac or handheld, choose **Pair Mobile Phone** at the top, then **Turn On Phone Pairing** (or run `setup\Setup-Handheld-Mobile.ps1` directly on the handheld for standalone Mode A access). Until enabled, zero mobile listener ports stay open.
2. **Single-Use 120-Second `allypair://v1` QR Code:** Scan the live countdown QR code from the Ally Companion mobile app to complete TOFU SPKI certificate pinning and register the phone's two public keys (one identifies the phone, one approves high-impact actions). The app refuses to finish if the device that answers is not the one in the QR code, and asks before replacing an existing pairing. You can revoke individual phones or turn off the phone service in one click from the Web Console at any time.

## Security & Connectivity Architecture

1. **QR-Bootstrapped TOFU SPKI Certificate Pinning (`modules/ally-tls/`):**
   - Native Swift (`URLSession` + ASN.1 `SubjectPublicKeyInfo` SHA-256 verification) on iOS, native Kotlin (`OkHttpClient` + `X509TrustManager` SPKI SHA-256 verification + `ForegroundService` `dataSync`) on Android, and `node:tls` `X509Certificate` SPKI verification in Node/Jest.
   - Ignores public CA trust chains for paired endpoints and enforces an exact constant-time SHA-256 match against the SPKI fingerprint embedded in the `allypair://v1` pairing QR code.
   - Redirects are never followed, so signed headers only reach the pinned endpoint.
2. **Per-Request Ed25519 Signed Authentication (`src/security/ed25519Auth.ts`):**
   - Device private keys are generated on-device in software and stored encrypted with `expo-secure-store` (iOS Keychain, `WHEN_UNLOCKED_THIS_DEVICE_ONLY`; Android, encrypted with a Keystore key). They are not generated in or confined to secure hardware: the app reads the key into memory to sign.
   - Every request signs `<HTTP_METHOD>\n<RAW_PATH_AND_QUERY>\n<X-Ally-Timestamp>\n<X-Ally-Nonce>\n<SHA256_HEX_OF_BODY>`.
   - High-impact actions (such as microSD NTFS formatting, save restore, uploads, mod changes, or Hibernate) send `X-Ally-User-Confirmed: true`, which adds a trailing `\nX-Ally-User-Confirmed:true` line to the signed string. They also carry `X-Ally-Confirm-Signature`, a second signature over the same bytes from the phone's approval key.
   - **With Face ID or a fingerprint set up when pairing**, the approval key is stored with `requireAuthentication`, so the operating system releases it only after a biometric check. **Without it**, the approval key relies on the app's own screen-lock prompt, which is weaker. Settings shows which applies. Changing enrolled biometrics discards the key, and the phone must be paired again.
   - Phones paired before approval keys existed must be paired again to use these actions.
   - If a connection drops, only reads, previews, and jobs the agent de-duplicates are sent again. For anything else the app says the action may or may not have run.
3. **Hybrid Auto-Failover & Resumable Transfers (`src/api/endpointResolver.ts`, `src/api/transfers.ts`):**
   - Concurrent SPKI-pinned probes select `direct_lan` (`1200 ms`) > `direct_tailscale` (`2500 ms`) > `pc_bridge` (`1800 ms`), with active-transfer hysteresis and cached read-only fallback when the handheld is in Hibernate (`HANDHELD_ASLEEP`).
   - Large uploads split into `4 MiB` (`4,194,304` byte) chunks verified by `X-Chunk-Sha256` and resume automatically from the last acknowledged chunk across Wi-Fi to Tailscale transitions.
4. **Feature & Safety Invariants:**
   - Dry-run preview before every write operation (`PreviewConfirmSheet`) and cross-surface `OperationLockManager` mutual exclusion with the desktop/handheld Web Console.
   - Safe microSD `exFAT -> NTFS` Auto-Backup Formatter with 7-layer pre-flight safety, `\\?\` >260-char long-path staging backup, and double SHA-256 parity restore.
   - Media Hub browsing for Steam screenshots, Windows `Screenshots`, and Xbox Game Bar clips, plus 6-point Travel Check, Session-1 Unstick Frozen Game rescue, Battery Health & Bag-Safe Wake Guard, and reversible **Startup Apps** settings.
   - Long tasks are followed on the phone while the app is open: progress, the result, and a plain message when something failed.
   - The leftovers cleaner touches only `steamapps/shadercache/<appid>` folders of uninstalled Steam games (not shortcuts) and expired `.ally_staging` folders.
   - Strict Driver & Firmware Non-Interference Guarantee: zero arbitrary `/exec` routes and zero GPU/chipset/Wi-Fi/SD/controller driver, BIOS, UMA VRAM, TDP, Smart App Control, or Windows Defender mutation controls.

## Development, Type-Checking & Tests

```bash
npm install
npm run typecheck
npm test -- --runInBand
```

CI also generates and compiles the native Android and iOS projects. Each run's `ally-companion-android` artifact is an APK you can install on your own phone; it is signed with the public Android debug key, so do not publish it. `modules/ally-tls` is linked through its `ios/AllyTls.podspec` and `android/build.gradle`; the jest suite runs the Expo autolinker to check that both are found.

### Free Local Native Builds & Maestro E2E (Zero Cloud Service Required)

Because `modules/ally-tls` provides native iOS `URLSession` and Android `OkHttp` SPKI pinning, build and install locally on your own computer rather than Expo Go. Local builds use Xcode (macOS, free personal Apple ID signing supported) or Android Studio / Android SDK (Windows, macOS, or Linux) directly on your machine with **zero paid cloud build service or EAS subscription required**:

```bash
# Generate native ios/ and android/ projects locally
npx expo prebuild

# Build and run locally on a connected iPhone/Simulator (macOS + Xcode)
npx expo run:ios

# Build and run locally on a connected Android phone/Emulator (Android SDK)
npx expo run:android

# Optional Maestro UI flows
maestro test .maestro/onboarding_and_demo.yaml
maestro test .maestro/storage_and_mods.yaml
```
