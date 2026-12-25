# Troubleshooting & How to Undo Anything

## How to undo anything

| What you changed | How to put it back |
| :--- | :--- |
| Power settings, such as the power button or waking in a bag | **Health & Settings**, then **Restore Saved Power Settings** |
| Apps that open with Windows | **Health & Settings**, then **Restore Original Startup Apps** |
| A mod you added, removed or switched | **Mods**, choose the game, then **Profiles & Undo**, then **Undo** |
| Game saves | **Saves**, then **Restore** next to a backup. Your current saves are copied first |
| A tab you hid | **Health & Settings**, then **Tabs & Features** |
| Phone pairing | **Pair Mobile Phone**, then **Turn Off** |

The app only puts back what it changed itself. Settings you changed since then stay as they are.

### Remove remote access from the handheld

After this, none of the computers you paired can connect to the handheld. If you only want to remove one of several, such as a computer you sold, choose **Health & Settings**, then **Remove** next to it in **Your Computers**.

1. On the handheld, press and hold the **Start** button (or right-click it) and choose **Terminal (Admin)**.
2. Copy this line, paste it there and press Enter. If you read this on another device, open Ally Companion on the handheld. The same line is in **Health & Settings**, under **Technical details and removing remote access**.

```powershell
foreach ($f in "AllyCompanion\app", "Programs\Ally Companion\_internal") { $s = "$env:LOCALAPPDATA\$f\setup\Undo-Handheld-Remote.ps1"; if (Test-Path $s) { powershell -ExecutionPolicy Bypass -File $s; break } }
```

This removes the keys Ally Companion added and puts the earlier remote-access settings back. It leaves Python in place, and any power or startup changes. Undo those in the app first.

### Remove Ally Companion

> **Your save backups:** the `.ally-companion` folder below also holds the save backups that **Sync Now** copied to this computer, in `synced`. Move them somewhere safe first if you want to keep them.

If you turned on **Playtime**, turn it off first, on its page. Otherwise its small helper goes on counting on the handheld.

- **Windows:** remove it under **Settings > Apps > Installed apps**. If you used the version without an installer, delete its folder instead. Then delete `.ally-companion` in your user folder.
- **Mac:** delete **Ally Companion** from your Applications folder. If it isn't there, look in the Applications folder inside your home folder. Then delete `.ally-companion` and `.local/share/ally-companion` there. Press Command + Shift + . in Finder to see these folders.
- **Handheld:** remove remote access first, as above. If you installed the app with **Ally-Companion-Setup.exe**, remove it under **Settings > Apps > Installed apps**. Then delete `%LOCALAPPDATA%\AllyCompanion` and the shortcuts on the desktop and in the Start menu.

Backups on the handheld stay in its `AllyCompanion` folder until you delete them.

## Common problems

### My computer doesn't find the handheld

This is about the first connection, while your computer says **Looking for your handheld**. Check these in order:

1. The handheld says **Waiting for your computer**. If not, open Ally Companion there, choose **Setup Wizard**, **This is my handheld**, and then **Connect It to My Computer**.
2. Both devices are on the same Wi-Fi, and neither is on a guest network.
3. A VPN is turned off on both devices.
4. **On a Mac:** open **System Settings > Privacy & Security > Local Network** and turn on **Ally Companion**.
5. On the handheld, open **Settings > Network & internet**, choose your network, and pick **Private network**.
6. Some routers keep devices apart. On your computer, open **Other ways to connect**, then **Type the address of the handheld**. The handheld shows its address while it waits.

### The handheld doesn't show the code from my computer

Tap **None of these** on the handheld and choose **Cancel** on the computer. Then try again. If it happens again, stop. Something else on your network answered instead of your handheld.

### Windows on the handheld asks nothing

After **Connect It to My Computer**, Windows asks for your permission. Sometimes the question waits behind the window. Tap the blinking shield at the bottom of the screen. If Windows asks for a password, this account isn't an administrator. Sign in with the account you set the handheld up with.

### The app can't connect to the handheld

Check these in order, then choose **Refresh**:

1. The handheld is awake. It can't be reached while it sleeps. Until then, the app shows what it last saw.
2. Both devices are on the same Wi-Fi, and neither is on a guest network.
3. The handheld's Wi-Fi is set to **Private network**. On the handheld, open **Settings > Network & internet > Wi-Fi**, then the properties of your network.
4. The address is still right. Your router may have given the handheld a new one. It's called **IPv4 address** on that same page. Connect the two again with the **Setup Wizard** on both, or type the new address under **Other ways to connect**.
5. A VPN is turned off on both devices.

### A game froze and nothing responds

On your computer, open **Overview** and choose **Unstick Frozen Game**. Try **Close Gracefully** first. **Force Close** loses anything you haven't saved. Windows itself can't be closed from here.

### The handheld was warm in its bag

Something woke it up. Open **Health & Settings**, then **Check Battery** to see what it was. Choose **Stop It Waking in a Bag** so that timers no longer wake it on battery. Before you pack it, open **Travel & Flight Check** on the **Overview** page and choose **Hibernate Now**. A hibernating handheld uses almost no battery.

### Windows says "Windows protected your PC"

Choose **More info**, then **Run anyway**. Only do this for a file you downloaded yourself from [this app's own page](https://github.com/tylerbarna/ally-companion-app/releases/latest). [Why Windows and macOS warn you](GETTING_STARTED.md#why-windows-and-macos-warn-you) explains it, and what to do if there is no **Run anyway**.

If it happens with the pairing file on the handheld: right-click `Pair-This-Handheld.zip` before you extract it, choose **Properties**, tick **Unblock** and choose **OK**.

### My Mac won't open the file

Choose **Done**, not Move to Trash. Open **System Settings > Privacy & Security**, scroll down and choose **Open Anyway**. The button only appears for about an hour after your Mac blocks the file.

### The Mac app opens in a browser window

It could not get the parts for its own window. Close it, check your internet connection and open it again. When it asks, choose **Download**.

### It says files are missing, or Python was not found

- **Files are missing:** the `.zip` was opened but not extracted. Right-click it and choose **Extract All...**
- **Python, on Windows:** you only need it if you run the app from the source code. Press **Y** when the black window offers to install it. That window only stays open if Python is missing. If that doesn't work, get it from [python.org](https://www.python.org/downloads/) and tick **Add python.exe to PATH** on the first screen.
- **Python, on a Mac:** install it from [python.org](https://www.python.org/downloads/), then open Ally Companion again. The version that comes with macOS is too old.
- **"The handheld is missing a part":** install Ally Companion on the handheld again with **Ally-Companion-Setup.exe**. If you connected it with the pairing file, you can also run that file again. It installs Python if it's missing.
- **The icons on the handheld do nothing:** this can happen after Python was removed or replaced. Press the Windows key and **R**, type `%LOCALAPPDATA%\AllyCompanion\app\launchers` and press Enter. Open `Launch Ally Companion` there once. That repairs both icons.

### Armoury Crate doesn't list Ally Companion

On a ROG Ally, you can add Ally Companion to the game library in Armoury Crate SE. Right after an install or update it can be missing from the list of apps to add, because Armoury Crate first shows the list it saved the last time.

1. Open Ally Companion on the handheld once.
2. Open the list of apps to add in Armoury Crate, and wait about half a minute. Armoury Crate looks for new apps in the background.
3. Close the list and open it again. Ally Companion is there now.

### "Steam is currently running"

Steam must be closed before a game is moved or archived. On the **Storage & Captures** page, choose **Close Steam**, wait a few seconds and try again.

### An Xbox game won't move to the memory card

Xbox games need a card in NTFS format, and most cards come as exFAT. Keep the game on the main drive, or use **Convert a Memory Card to NTFS** on the **Storage & Captures** page. It copies your files off the card, erases it, and puts them back. Keep the charger plugged in.

If that stopped partway, your files are still on the handheld, in the `AllyCompanion\sd_staging` folder. Don't delete it. Choose **Finish Restoring Card** in the same place.

### The controls act like a mouse

Open the handheld's own quick menu, such as Armoury Crate Command Center, Legion Space or MSI Quick Settings. Change **Control Mode** from **Auto** or **Desktop** to **Gamepad**.

### Mods do nothing, or the game won't start

- Look at the **Installed** page for that game. It says when a mod loader is missing, or when Steam needs one more line.
- Turn off the mods you added last, then start the game again.
- After a game update, mods often need an update too. See the [Mod Manager Guide](MOD_MANAGER.md).

### For WSL users: Tailscale stops answering

Inside WSL2, connections over Tailscale can time out although they work in Windows. Use the Windows app instead, or use the handheld's address on your home Wi-Fi.

## Your problem isn't here

In the app, open **Guides & Help** and choose **Details for a Problem Report**. It puts together what helps to find the cause, takes out names, addresses and keys, and sends nothing. Look the text over, then choose **Open the Form**: it opens a form on GitHub with the text filled in. Say there what happened, and submit it. You can also copy the text and [open the form yourself](https://github.com/tylerbarna/ally-companion-app/issues/new/choose). You need a free GitHub account, and everyone can read what you write. So leave out names, passwords, keys and your home address, and look at a screenshot before you add it.

If you think you found a way to attack someone through the app, [report it privately](https://github.com/tylerbarna/ally-companion-app/security/advisories/new) instead.
