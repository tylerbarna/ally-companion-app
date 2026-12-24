# Getting Started

You run Ally Companion on your computer, and it looks after your handheld over your home Wi-Fi. The handheld gets its own copy of the app too. You can also use it on the handheld alone.

Allow about 20 minutes. If you like to tick off each step, use the [interactive guide](https://ally-companion.readthedocs.io) instead. Otherwise, choose the part that fits you:

- [Use it from a Windows PC](#use-it-from-a-windows-pc)
- [Use it from a Mac](#use-it-from-a-mac)
- [Use only the handheld](#use-only-the-handheld)

It works with Windows 11 handhelds: ROG Ally and ROG Ally X, ROG Xbox Ally and Ally X, Legion Go and Legion Go S, MSI Claw, and a Steam Deck that runs Windows.

## Get the handheld ready

Do this first if you use a computer.

1. Plug in the charger and turn the handheld on. If it starts in the full-screen Xbox view, hold the Xbox button and choose **Windows Desktop**.
2. Connect it to the same Wi-Fi as your computer. Use your home Wi-Fi, not a guest network.
3. Open **Settings > Network & internet > Wi-Fi**, then the properties of that network. Under **Network profile type**, choose **Private network**. On hotel or café Wi-Fi, keep it on Public.

## Use it from a Windows PC

1. Download [Ally-Companion-Setup.exe](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe). If your browser says it isn't commonly downloaded, choose to keep it. In Edge, that is **⋯** next to the file, then **Keep**.
2. Open the file. Windows will probably say **Windows protected your PC**. Choose **More info**, then **Run anyway**. [Why does it say that?](#why-windows-and-macos-warn-you)
3. Follow the installer and leave the last box ticked.
4. Ally Companion opens with the **Setup Wizard**. Go on with [Pair the handheld](#pair-the-handheld).

## Use it from a Mac

1. Install Python from [python.org](https://www.python.org/downloads/). It's the free software the app runs on, and the version that comes with macOS is too old.
2. Download [Ally-Companion-macOS.app.zip](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-macOS.app.zip). If you only see the `.zip` in your Downloads folder, double-click it.
3. Drag **Ally Companion** into your **Applications** folder, then open it from there.
4. Your Mac will refuse the first time. Choose **Done**. Open **System Settings > Privacy & Security**, scroll down, choose **Open Anyway** and confirm. [Why does it say that?](#why-windows-and-macos-warn-you)
5. The first time, the app asks to download a few parts. Choose **Download**. It usually takes less than a minute. If your Mac then asks to find devices on your local network, choose **Allow**.
6. If the **Setup Wizard** doesn't open by itself, choose it at the top of the page. Go on with the next part.

## Pair the handheld

1. In the **Setup Wizard**, leave the first choice selected and choose **Next Step**.
2. On the handheld, open a browser and go to [github.com/tylerbarna/ally-companion-app/releases/latest](https://github.com/tylerbarna/ally-companion-app/releases/latest). Download **Pair-This-Handheld.zip**.
3. Right-click the file (or press and hold it) and choose **Extract All...** In the folder that opens, double-click **1-Double-Click-To-Pair-Handheld** and choose **Yes** when Windows asks for permission. The first time can take several minutes.
4. The handheld shows a **Handheld address** and a **PIN**. Type both into the Setup Wizard on your computer and choose **Connect**.
5. Both screens now show the same code. Choose **Codes Match** on the computer. On the handheld, type **yes**, press Enter, and choose **Yes** when Windows asks once more. If the codes differ, cancel.
6. Choose **Find My Saves**. If the app offers to install Ludusavi, the free tool that finds them, choose that first. Then tick the games you want and choose **Back Up**.

No internet on the handheld? In the Setup Wizard, open **Use a USB drive** and download the pairing file made for your computer. Copy it to the handheld with a USB drive, extract it and open it the same way. Then type the address and the account name that it shows.

If it doesn't connect, see [Troubleshooting](TROUBLESHOOTING.md#the-app-cant-connect-to-the-handheld).

## Use only the handheld

1. On the handheld, follow steps 1 to 3 of [Use it from a Windows PC](#use-it-from-a-windows-pc). If it starts in the full-screen Xbox view, hold the Xbox button and choose **Windows Desktop** first.
2. In the **Setup Wizard**, choose **Right on This Windows Handheld** and then **Next Step**. Nothing on your network can connect to the handheld this way.
3. Next time, open **Ally Companion** from the Start menu. You can also add it to the full-screen Xbox view. Turn on **Gamepad Nav** at the top of the app to use it with the controller.

## Optional extras

- **Phone:** choose **Pair Mobile Phone** at the top, then **Turn On Phone Pairing**, and scan the code with the phone app. The phone app isn't in an app store, so someone has to [build and install it](../mobile/README.md) first.
- **Away from home:** open **Health & Settings** and look for **Use It Away From Home**. It uses Tailscale, a free app that connects your own devices.
- **More than one computer:** install Ally Companion on the other computer too, and [pair the handheld](#pair-the-handheld) there in the same way. The first computer stays connected. You see them all under **Health & Settings**, in **Your Computers**.
- **More than one handheld:** add each one under **Health & Settings**, in **Your Handhelds**.

Next: [Using Ally Companion](USING_ALLY_COMPANION.md).

## Why Windows and macOS warn you

Both warn about every app whose maker hasn't paid for a certificate. This app is free and has none yet, so the warning says nothing about what is in the file. It does mean that you decide whether to trust it, so download it only from [this app's own page](https://github.com/tylerbarna/ally-companion-app/releases/latest). Everything in it can be read there.

- **Windows Smart App Control:** some newer PCs block every app without a certificate and offer no **Run anyway**. You can't allow just one app. We don't recommend turning that protection off for this. Use Ally Companion from another computer instead.
- **A work or school computer:** the choice may be missing, because someone else manages it.
- **macOS 14 or older:** hold Control, click the app, choose **Open**, then **Open** again.

---

## For advanced users

<details>
<summary><strong>Use it on Windows without installing it</strong></summary>

Download [Ally-Companion-Windows-Portable-x64.zip](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Windows-Portable-x64.zip). Before you extract it, right-click it, choose **Properties**, tick **Unblock** if it is there, and choose **OK**. Extract it to a folder you can keep, such as `C:\AllyCompanion`, and open `AllyCompanion.exe`. Your settings are kept in your user folder, not in this one.

</details>

<details>
<summary><strong>Check where a download was built</strong></summary>

Every file is built on GitHub's own computers from the public source code, and GitHub signs a record of that. With the [GitHub command line](https://cli.github.com) installed:

```bash
gh attestation verify Ally-Companion-Setup.exe --repo tylerbarna/ally-companion-app
```

`SHA256SUMS.txt` on the same page lists the checksum of every file.

</details>

<details>
<summary><strong>Run it from the source code</strong></summary>

You need Python 3.10 or newer. On the app's GitHub page, choose **Code**, then **Download ZIP**, and extract it. In the `launchers` folder:

- **Windows:** double-click **Launch Ally Companion**. For a shortcut on the desktop and in the Start menu, right-click **install_windows_shortcut** and choose **Run with PowerShell**.
- **Mac:** double-click **Install Mac App**. It puts the app in the Applications folder inside your home folder.

</details>

<details>
<summary><strong>Run the pairing script yourself</strong></summary>

In PowerShell as an administrator on the handheld, in the folder you extracted:

```powershell
powershell -ExecutionPolicy Bypass -File ".\setup\Setup-Handheld-Remote.ps1" -InstallPython -AuthorizedPublicKey "PASTE_YOUR_PUBLIC_KEY_HERE"
```

What the script changes, and how it is undone, is in [Safety & Security](SAFETY_AND_SECURITY.md).

</details>

<details>
<summary><strong>Start the app from WSL</strong></summary>

Run `PYTHONPATH=src python3 -m ally_companion web` in the extracted folder and use the **Setup Wizard** as usual. If connections over Tailscale time out in WSL2, use the handheld's address on your home Wi-Fi, or start the app from Windows.

</details>
