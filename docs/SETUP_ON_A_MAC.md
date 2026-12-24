# Set It Up on a Mac

> **This is slightly harder than on a Windows PC.** The app itself does the same. But on a Mac you first install Python, a free program that the app needs. After that, your Mac blocks the app once until you allow it in System Settings. You need no Terminal and no typed commands. If you also have a Windows PC, [use that for the setup](GETTING_STARTED.md) if you like. You can add the Mac later.

Allow about 30 minutes for everything, including the handheld. It works on Macs with an Apple chip and on Macs with an Intel chip.

You need:

- a Mac on your home Wi-Fi, with an account that may install apps. You may be asked for the password you use to sign in to the Mac.
- your handheld, its charger, and the same home Wi-Fi.

## Step 1: Install Python on the Mac

macOS may already have a Python, but it is too old for this app. Installing the new one does no harm.

1. On your Mac, open [python.org/downloads](https://www.python.org/downloads/).
2. Click the big yellow **Download Python** button near the top. A file whose name starts with `python` and ends with `.pkg` goes to your **Downloads** folder.
3. Open the **Downloads** folder and double-click that file. An installer opens.
4. Click **Continue** until you see **Agree**, and click that. Then click **Install** and type your Mac password if it asks.
5. Wait for **The installation was successful**, then click **Close**. If your Mac asks whether to move the installer to the Trash, you can say yes.
6. A folder with Python's files may open. You can close it. You never have to open Python yourself.

## Step 2: Put Ally Companion on the Mac

1. Download [Ally-Companion-macOS.app.zip](https://github.com/tylerbarna/ally-companion-app/releases/latest/download/Ally-Companion-macOS.app.zip).
2. Open your **Downloads** folder. If you see an app named **Ally Companion**, go on with step 3. If you only see **Ally-Companion-macOS.app.zip**, double-click it, and the app appears next to it.
3. Drag **Ally Companion** onto **Applications** in the list on the left of that window. If there is no such list, choose **Go > Applications** at the top of the screen and drag the app into the window that opens.

Do this before you open it for the first time. The app can't update itself from the Downloads folder.

## Step 3: Allow it to open

Your Mac blocks every app whose maker hasn't paid Apple for a certificate. This app is free and has none yet. [What the warning means](GETTING_STARTED.md#why-windows-and-macos-warn-you)

1. Open **Applications** and double-click **Ally Companion**. A message says that Apple could not check it. Click **Done**. Don't click **Move to Trash**.
2. Click the Apple menu in the top left corner of the screen and choose **System Settings**.
3. Click **Privacy & Security** on the left, then scroll all the way down on the right.
4. Next to the message about **Ally Companion**, click **Open Anyway**.
5. Click **Open Anyway** once more and type your Mac password or use Touch ID.

You do this only once. If there is no **Open Anyway** button, open the app again as in step 1 and go straight back. The button goes away after about an hour. On macOS 14 or older, hold the **Control** key, click the app, choose **Open**, and then **Open** again.

## Step 4: Open it for the first time

1. The app says that it needs to download a few parts. Click **Download**. It usually takes less than a minute.
2. If your Mac asks whether Ally Companion may **find devices on your local network**, click **Allow**. Without this it can't find your handheld.
3. The **Setup Wizard** opens. If it doesn't, click **Setup Wizard** at the top.
4. Click **This is my computer**. The Mac now looks for your handheld. Leave this open.

Next time, press **Command + Space**, type `Ally` and press **Return**.

## Step 5: Connect your handheld

From here on, it's the same as with a Windows PC:

1. [Install the app on your handheld](GETTING_STARTED.md#step-2-install-it-on-your-handheld).
2. [Connect the two](GETTING_STARTED.md#step-3-connect-the-two).
3. [Back up your saves](GETTING_STARTED.md#step-4-back-up-your-saves).

## If something doesn't work on the Mac

- **It asks for Python again:** do step 1 once more, then open the app again.
- **I clicked Don't Allow for the local network:** open **System Settings > Privacy & Security > Local Network** and turn on **Ally Companion**. Then close the app and open it again.
- **The parts could not be downloaded:** check your internet connection, close the app and open it again.
- **It opens in the browser instead of its own window:** some of the parts are missing. Close it, check your internet connection, open it again, and click **Download** when it asks.
- **It says the app is already in Applications:** close Ally Companion, then click **Replace**. Your settings stay.
- **A work or school Mac:** the choice **Open Anyway** may be missing, because someone else manages it.

Something else? See [Troubleshooting](TROUBLESHOOTING.md).
