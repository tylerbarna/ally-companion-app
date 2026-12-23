# Play Games From Your PC

Your gaming PC runs the game, and the handheld shows it. This works best when both are on your home network. It uses two free programs: Sunshine on the PC, and Moonlight on the handheld.

## 1. Set up the PC

1. On the gaming PC, download and install [Sunshine](https://app.lizardbyte.dev/Sunshine/).
2. On the same PC, open `https://localhost:47990` in a browser. This is Sunshine's settings page. Your browser may warn about the certificate, because the page comes from your own PC.
3. Choose a user name and a password for Sunshine.
4. If Windows asks about network access, allow it on private networks only.

To stay safe, leave these Sunshine settings as they are: **Origin Web UI Allowed** on **Only localhost (PC)**, and **UPnP** off.

## 2. Install Moonlight on the handheld

In Ally Companion, open **Streaming** and choose **Install Moonlight**. Keep the handheld awake while it installs.

## 3. Connect them

1. In Ally Companion, under **Check Your Gaming PC**, type the PC's address and choose **Check PC**. This tells you whether the handheld can reach Sunshine.
2. Choose **Open Moonlight**, then pick your PC on the handheld.
3. Moonlight shows a 4-digit PIN. On the PC, open Sunshine's settings page, choose **PIN**, and type it in.

## Good settings for a 1080p, 120 Hz handheld

In Moonlight's settings, choose 1920x1080, 120 FPS, and 25 to 40 Mbps. Use 60 FPS to make the battery last longer. Leave the video decoder on automatic.

Set the handheld's control mode to **Gamepad**. You find it in the maker's own menu, such as Armoury Crate Command Center, Legion Space or MSI Quick Settings.

## If it doesn't work

- **The PC is not found.** Check that the PC is on, Sunshine is running, and both devices are on the same network.
- **The picture stutters.** Connect the PC to the router with a cable, use 5 GHz or 6 GHz Wi-Fi on the handheld, or choose a lower number of Mbps.
- **You're away from home.** Both devices need a private connection to each other, such as the free app Tailscale.
