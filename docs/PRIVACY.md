# Privacy policy

This is about the Ally Companion app for computers and handhelds, and its phone app.

## In short

- There is no account, no advertising and no tracking. The people who make this app get no data from it.
- Your saves, games, screenshots and settings go only between your own devices.
- **By itself, the app contacts one address on the internet:** once a day it asks GitHub which version is the newest. You can turn this off.
- If you let the app look for changed saves each time it opens, or turn on automatic backups, that can load a newer list of games from GitHub too. It is off until you turn it on.
- Apart from that, this program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

## The daily look for a new version

The app asks `api.github.com` for the newest release of this project. The question holds nothing about you, your version or your games. As with every website you visit, GitHub sees your internet address and the time.

To turn it off:

- **While installing on Windows:** untick **Ask GitHub once a day whether there is a new version**.
- **In the app:** open **Health & Settings**, then **Get Updates**, and turn off the daily check.

A new version is downloaded only after you choose **Update Now**.

## What is sent when you use a feature

| When you | The app contacts | They see |
| :--- | :--- | :--- |
| Update the app | GitHub | Which files are downloaded |
| Look for saves, or back them up, also automatically, when the free program Ludusavi is installed | GitHub, by Ludusavi itself | That a newer list of games is downloaded. Not which games or saves you have |
| Look for mods, add them, or check them for updates | Nexus Mods, Thunderstore, GitHub, smapi.io | The game, your search words, or the names of the mods. Your Nexus key goes only to Nexus Mods |
| Get new mod guides, or turn on the daily check for them | GitHub | That the list of guides is downloaded. Not which games you have |
| Turn on game info and open a game | Steam's store or Wikipedia | The name of that game |
| Install a helper, such as Moonlight or Tailscale | Windows' own installer, or GitHub | Which program is downloaded |
| Set up a handheld, a phone or the Mac app | python.org, PyPI, or Windows Update | Which parts are downloaded |

Each of them also sees your internet address. Their own policies count for what they do with it: [GitHub](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement), [Nexus Mods](https://help.nexusmods.com/article/20-privacy-policy), [Steam](https://store.steampowered.com/privacy_agreement/), [Wikipedia](https://foundation.wikimedia.org/wiki/Policy:Privacy_policy), [Python and PyPI](https://policies.python.org/python.org/Privacy-Notice/), [Tailscale](https://tailscale.com/privacy-policy) and [Microsoft](https://www.microsoft.com/privacy/privacystatement).

The [install guide](https://ally-companion.readthedocs.io) is a website that Read the Docs hosts for free. It shows a small ad there and has its [own privacy policy](https://about.readthedocs.com/privacy-policy/). Your place in the guide is remembered only in your browser.

## What stays on your devices

If you turn on **Playtime**, the handheld notes the names of the games you play and when you played them. It is off until you turn it on. The list stays on the handheld, with a copy on each computer that manages it. You can delete it on the **Playtime** page: on the handheld and on that computer. Other computers keep their copy until you delete it there too. If you import play time from Playnite, the app reads only the files you choose. What you add stays on that computer until you choose **Undo** under **Import from Playnite**. Deleting the play time does not remove it.

Settings, keys for pairing, backups and lists of games are kept on your own computer and handheld. To delete them, [remove the app](TROUBLESHOOTING.md#remove-ally-companion) and then the folder `.ally-companion` in your user folder. Backups are in the folder you chose for them.

For **Last Played** and **Time Played**, the app reads Steam's own notes on the handheld. Steam also keeps your friends and other settings in that file. Only the date and the minutes of each game are taken from it.

**Details for a Problem Report** makes a text that you can read and change first. Nothing is sent until you choose **Open the Form**. That takes the text to a form on GitHub, and it becomes public only when you submit it there.

**Mod guides you make** stay on this computer. **Save and Share...** shows you the text first. **Open GitHub** takes it to a page on GitHub, and it becomes public, together with your GitHub name, when you confirm it there.

## Questions

[Ask on GitHub](https://github.com/tylerbarna/ally-companion-app/issues/new/choose). Everyone can read what you write there. For something private, use the [security form](https://github.com/tylerbarna/ally-companion-app/security/advisories/new).
