# Getting Started

You put the same free app on your computer and on your handheld. Then the two find each other over your home Wi-Fi. You don't have to type an address or a password.

Allow about 20 minutes. If you like to see one step at a time, use the [interactive guide](https://ally-companion.readthedocs.io) instead. Otherwise, choose the part that fits you:

- **I have a Windows PC and a handheld:** start with [step 1](#step-1-install-it-on-your-windows-pc) below.
- **I have a Mac and a handheld:** start with [Set It Up on a Mac](SETUP_ON_A_MAC.md). It is slightly harder and takes a little longer.
- **I only want to use the handheld:** go to [Use only the handheld](#use-only-the-handheld).

It works with Windows 11 handhelds: ROG Ally and ROG Ally X, ROG Xbox Ally and Ally X, Legion Go and Legion Go S, MSI Claw, and a Steam Deck that runs Windows.

## Step 1: Install it on your Windows PC

1. On your PC, click [Ally-Companion-Setup.exe](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-Setup.exe) to download it.
2. Your browser may say that the file **isn't commonly downloaded**. In Edge, point at the file in the list of downloads, click **⋯**, choose **Keep**, then **Show more** and **Keep anyway**.
3. Open your **Downloads** folder and double-click **Ally-Companion-Setup**.
4. Windows will probably show a blue window that says **Windows protected your PC**. Click **More info**, then **Run anyway**. [Why does it say that?](#why-windows-and-macos-warn-you)
5. The installer opens. Read the first page and click **Next**. On the second page, click **Install**.
6. At the end, leave **Open Ally Companion now** ticked and click **Finish**.
7. Ally Companion opens and asks **Which device is this?** Click **This is my computer**.

Your PC now looks for your handheld. Leave this window open and take your handheld.

## Step 2: Install it on your handheld

It is the same file as on the PC.

1. Plug in the charger and turn the handheld on. If it starts in the full-screen Xbox view, hold the **Xbox button** and choose **Windows Desktop**.
2. Connect it to your home Wi-Fi, the same one your computer uses. Don't use a guest network.
3. Open a browser on the handheld, such as **Edge**. Tap the address line at the top and type `ally-companion.readthedocs.io`. If no keyboard appears, tap the keyboard icon near the clock.
4. On that page, tap **Download for Windows**.
5. Open the downloaded file and go through the installer, as in steps 2 to 6 on the PC. Tap **More info** and **Run anyway** if the blue window appears.
6. Ally Companion opens and asks **Which device is this?** Tap **This is my handheld**.

## Step 3: Connect the two

**On the handheld:**

1. Tap **Connect It to My Computer**.
2. It may ask **Are you at home?** If you are, tap **Yes, This Is My Home**. In a hotel, a café, at school or at work, tap **No** and do this at home instead.
3. Windows asks whether **Windows PowerShell** may make changes. That is the part of Windows that sets up the connection. Tap **Yes**. If you don't see the question, tap the blinking shield at the bottom of the screen.
4. It now says **Waiting for your computer**. Leave it like this.

   ![The Setup Wizard on the handheld says: Waiting for your computer](../.github/images/connect-waiting.png)

**On your computer:**

5. After a moment, the name of your handheld appears. Click **Connect** next to it.

   ![The Setup Wizard on the computer shows ROG-ALLY with a Connect button next to it](../.github/images/connect-found.png)

6. Your computer shows a code, such as `K7QM-3XFP`.

   ![The computer shows the code K7QM-3XFP](../.github/images/connect-code.png)

**On the handheld:**

7. A window shows three codes. Tap the one that is **exactly the same** as on your computer. If none is the same, tap **None of these**. You have three minutes, and both screens count down. For a new code, click **New Code** on the computer. You can do that at any time, for example if the time is too short.

   ![The window on the handheld with three codes to choose from, and a button None of these](../.github/images/connect-tap.png)

**On your computer:**

8. Click **I Tapped It**. The first time, Windows on the handheld may have to download a part, which can take several minutes. Leave both devices on.
9. You see **Paired with** and the name of your handheld. Click **Next Step**.

If your handheld doesn't appear or it doesn't connect, see [Troubleshooting](TROUBLESHOOTING.md#my-computer-doesnt-find-the-handheld).

## Step 4: Back up your saves

You can skip this, but it's worth doing before you change anything else.

1. On your computer, click **Find My Saves**.
2. If the app offers to install **Ludusavi**, click that first. It's a free tool that finds the saves of thousands of games.
3. Tick the games you want and click **Back Up**.

That's it. Next time, wake the handheld and open **Ally Companion** on your computer. You find it in the Start menu.

## Use only the handheld

You need no computer for this, and nothing on your network can connect to the handheld.

1. Follow [step 2](#step-2-install-it-on-your-handheld) on the handheld.
2. Tap **Use It on Its Own** and wait until the test is finished.
3. Tap **Next Step**. Then you can back up your saves, as in [step 4](#step-4-back-up-your-saves).
4. Next time, open **Ally Companion** from the Start menu. You can also add it to the full-screen Xbox view. Turn on **Gamepad Nav** at the top of the app to use it with the controller.

You can still connect a computer later. Open **Setup Wizard** on the handheld and choose **This is my handheld** again.

## Optional extras

- **Another computer:** install Ally Companion there too, and do [step 3](#step-3-connect-the-two) again. The first computer stays connected. You see them all under **Health & Settings**, in **Your Computers**.
- **Another handheld:** open **Setup Wizard** on your computer and do [step 2](#step-2-install-it-on-your-handheld) and [step 3](#step-3-connect-the-two) with it. You see them all under **Health & Settings**, in **Your Handhelds**.
- **Away from home:** open **Health & Settings** and look for **Use It Away From Home**. It uses Tailscale, a free app that connects your own devices.
- **Phone:** choose **Pair Mobile Phone** at the top, then **Turn On Phone Pairing**, and scan the code with the phone app. The phone app isn't in an app store, so someone has to [build and install it](../mobile/README.md) first.

Next: [Using Ally Companion](USING_ALLY_COMPANION.md).

## Why Windows and macOS warn you

Both warn about every app whose maker hasn't paid for a certificate. This app is free and has none yet, so the warning says nothing about what is in the file. It does mean that you decide whether to trust it, so download it only from [this app's own page](https://github.com/tylerbarna/ally-companion-app/releases/latest). Everything in it can be read there.

- **Windows Smart App Control:** some newer PCs block every app without a certificate and offer no **Run anyway**. You can't allow just one app. We don't recommend turning that protection off for this. Use Ally Companion from another computer instead. If it is the handheld that blocks it, try [the pairing file](#other-ways-to-connect-the-handheld).
- **A work or school computer:** the choice may be missing, because someone else manages it.
- **macOS 14 or older:** hold Control, click the app, choose **Open**, then **Open** again.

---

## For advanced users

Most people don't need anything below.

### Other ways to connect the handheld

The Setup Wizard on your computer still has the earlier ways, under **Other ways to connect**. The pairing file installs a copy of the app on the handheld, and Python, a free program that this copy needs.

<details>
<summary><strong>Type the address yourself</strong></summary>

Use this if your router doesn't let your devices find each other. While the handheld says **Waiting for your computer**, it also shows its address, such as `192.168.1.45`. On your computer, open **Other ways to connect**, then **Type the address of the handheld**. Type it there and choose **Connect**.

</details>

<details>
<summary><strong>Use the pairing file with a PIN</strong></summary>

1. On the handheld, download **Pair-This-Handheld.zip** from [the download page](https://github.com/tylerbarna/ally-companion-app/releases/latest).
2. Right-click the file (or press and hold it) and choose **Extract All...** In the folder that opens, double-click **1-Double-Click-To-Pair-Handheld** and choose **Yes** when Windows asks. The first time can take several minutes.
3. The handheld shows a **Handheld address** and a **PIN**. On your computer, open **Other ways to connect**, then **Type the address of the handheld**. Type both and choose **Connect**.
4. Both screens show the same code. Choose **Codes Match** on the computer. On the handheld, type **yes**, press Enter, and choose **Yes** when Windows asks once more. If the codes differ, cancel.

</details>

<details>
<summary><strong>Use a USB drive, without internet on the handheld</strong></summary>

1. On your computer, open **Other ways to connect**, then **No internet on the handheld, or connected before? Use a USB drive**. Download the pairing file made for your computer.
2. Copy it to the handheld with a USB drive. Extract it there and double-click **1-Double-Click-To-Pair-Handheld**.
3. Type the address and the account name that it shows into the Setup Wizard, and choose **Connect**.

</details>

### Install and check it differently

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
