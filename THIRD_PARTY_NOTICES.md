# Third-Party Open-Source Notices

Ally Companion App is licensed under the **MIT License** (see [`LICENSE`](LICENSE)).

This document summarizes the open-source licenses for third-party libraries used by the Python desktop/handheld package and the React Native / Expo mobile companion app, as well as optional external tools that users may install independently on their Windows handhelds.

---

## 1. Python Package Dependencies

The Mac app and the source code get these from PyPI. The Windows downloads contain them, together with Python itself. Their full license texts are in the `_internal\licenses` folder of the Windows app, one folder for each.

| Package | Version Constraint | License | Usage in Ally Companion App |
| :--- | :--- | :--- | :--- |
| **[`cryptography`](https://github.com/pyca/cryptography)** | `>=42.0` | Apache-2.0 OR BSD-3-Clause | ECDSA P-256 TLS identity generation, SubjectPublicKeyInfo (SPKI) SHA-256 pinning, and Ed25519 request verification (`ally_companion.api`). |
| **[`py7zr`](https://github.com/miurahr/py7zr)** | `>=0.21` | LGPL-2.1-or-later | Used unmodified for `.7z` mod archive header inspection and extraction (`ally_companion.features.mods.archive`), with automatic fallback to external `7z` or `bsdtar` binaries when absent. Under LGPL-2.1 you may replace it with your own version: in your Python environment, or in the Windows app by building it again with `packaging/ally_companion.spec` from this source code. |
| **[`segno`](https://github.com/heuer/segno)** | `>=1.6` | BSD-3-Clause | Pure-Python ISO/IEC 18004 QR Code matrix generation for single-use `allypair://v1` mobile pairing cards (`ally_companion.api.pairing`), with stdlib matrix fallback when absent. |
| **[Lucide](https://lucide.dev)** icons | 0.468.0 | ISC, parts from Feather under MIT | The icons on tabs and buttons, as drawings in `ally_companion/web/icons.py`. Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2022. |
| **[`pywebview`](https://github.com/r0x0r/pywebview)** *(optional `desktop` extra)* | `>=5.0` | BSD-3-Clause | Optional standalone native WebView window wrapper when launching `ally-companion web --app`. Not in the Windows downloads. |

Two community projects are the source of facts in `ally_companion/features/mods/known_games.py`. None of their code is included:

| Project | License | Used for |
| :--- | :--- | :--- |
| **[modorganizer-basic_games](https://github.com/ModOrganizer2/modorganizer-basic_games)** | MIT, Copyright 2020 Holt59 | The folder that mods go into, for some games |
| **[AreWeAntiCheatYet](https://github.com/AreWeAntiCheatYet/AreWeAntiCheatYet)** | MIT, Copyright © 2021 Starz0r, Curve | Which games are known to use anti-cheat protection |

Both under the MIT License: Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

The Windows downloads also contain:

| Part | License | Used for |
| :--- | :--- | :--- |
| **[Python](https://www.python.org)** | PSF-2.0 | Running the app. Its license text also covers OpenSSL and the other libraries that come with Python. |
| **[PyInstaller](https://pyinstaller.org)** start program | GPL-2.0-or-later, with an exception for the apps it packs | Starting the app |
| **`multivolumefile`**, **`pybcj`**, **`pyppmd`**, **`inflate64`** | LGPL-2.1-or-later | Parts of `py7zr`. The note about replacing `py7zr` is true for these too. |
| **`pycryptodomex`** | BSD-2-Clause and public domain | Part of `py7zr` |
| **`backports.zstd`** | PSF-2.0 | Part of `py7zr` |
| **`brotli`**, **`texttable`** | MIT | Parts of `py7zr` |
| **`psutil`** | BSD-3-Clause | Part of `py7zr` |
| **`cffi`** | MIT-0 | Part of `cryptography` |
| **`pycparser`** | BSD-3-Clause | Part of `cffi` |
| **`setuptools`**, **`packaging`** | MIT; Apache-2.0 or BSD-2-Clause | Building the app |

---

## 2. Mobile Companion Dependencies (`mobile/`, iOS & Android)

| Package | License | Attribution / Usage |
| :--- | :--- | :--- |
| **`expo`** & **`expo-*` SDK modules** | MIT | 650 Industries, Inc. — Mobile runtime, router, SecureStore/Keychain storage, biometric confirmation, camera QR scanning, and file system APIs. |
| **`react`** & **`react-native`** | MIT | Meta Platforms, Inc. and affiliates — Cross-platform iOS and Android UI runtime. |
| **`@noble/ed25519`** & **`@noble/hashes`** | MIT | Paul Miller — Audited TypeScript Ed25519 signing and SHA-256 hashing (`src/security/ed25519Auth.ts`). |
| **`zod`** | MIT | Colin McDonnell — Runtime response schema validation (`src/api/schemas.ts`). |
| **`zustand`** | MIT | Paul Henschel and contributors — Client state store (`src/store/companionStore.ts`). |
| **`@tanstack/react-query`** | MIT | Tanner Linsley and contributors — Async request state management. |
| **`lucide-react-native`** | ISC | Lucide Contributors — UI vector icons. |
| **`react-native-mmkv`**, **`react-native-screens`**, **`react-native-safe-area-context`**, **`react-native-svg`**, **`@react-native-community/netinfo`** | MIT | Local state caching, navigation containers, safe-area layout, SVG rendering, and network reachability detection. |
| **`com.squareup.okhttp3:okhttp`** *(Android native module)* | Apache-2.0 | Square, Inc. — Android HTTPS client configured with custom `X509TrustManager` TOFU SPKI SHA-256 certificate verification (`mobile/modules/ally-tls/android`). |

---

## 3. Optional User-Installed External Handheld Applications (Never Bundled or Linked)

Ally Companion App **never** bundles, links against, modifies, or redistributes third-party handheld applications. When already installed on a user's Windows handheld (or when installed on demand by the user from official Microsoft `winget` manifests or official GitHub Releases), Ally Companion interacts with them strictly at arm's length as separate operating-system executables:

| External Application | Upstream License | Upstream Project | Interaction Model |
| :--- | :--- | :--- | :--- |
| **Ludusavi** (`mtkennerly.ludusavi`) | MIT | `https://github.com/mtkennerly/ludusavi` | Invoked as a separate CLI process for game save discovery and backup archives. |
| **Moonlight PC** (`MoonlightGameStreamingProject.Moonlight`) | GPL-3.0-or-later | `https://github.com/moonlight-stream/moonlight-qt` | Detected on disk and optionally launched as a separate interactive Windows desktop application. |
| **RetroArch** (`Libretro.RetroArch`) | GPL-3.0-or-later | `https://github.com/libretro/RetroArch` | Detected on disk for read-only emulation directory audits; optionally installed via official `winget` package ID. |
| **chiaki-ng** (`StreetPea.chiaki-ng`) | AGPL-3.0-only | `https://github.com/streetpea/chiaki-ng` | Detected on disk and optionally launched as a separate interactive Windows desktop application. |
| **Tailscale** (`Tailscale.Tailscale`) | BSD-3-Clause | `https://github.com/tailscale/tailscale` | Queried read-only via `tailscale status --json` when installed by the user for optional private mesh connectivity. |
