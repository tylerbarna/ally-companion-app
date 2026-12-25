# Mod guides

Each file here says how mods are added to one game: the folder, the loader, and the other steps. Ally Companion uses it to suggest the right folder in **Add Mod**.

These guides come from the community. The app's checks can tell that a guide is in the right form, but not that it works on every computer. The mod's own page has the last word.

## Share one

The app makes the file for you, so you don't have to write it by hand:

1. Open **Mods** in Ally Companion and choose the game.
2. Open **Setup Guide** and choose **Make a Guide** or **Change This Guide**.
3. Fill in the form and choose **Save and Share...** The app checks the guide and opens GitHub with it.
4. Sign in to GitHub and send it as a pull request.

## Correct one

Found a wrong folder, an old link or a missing step? Do the same with **Change This Guide**. The app then also writes down what you changed. Choose **Copy What Changed** and paste it into the pull request, so that whoever reads it sees at once what was wrong.

Without the app, change the file here on GitHub, and use the [form for corrections](../.github/PULL_REQUEST_TEMPLATE/guide_correction.md) for the text. A guide that isn't in this folder came with the app: its correction is a new file here, and the app then uses that one.

## What is checked

The app checks a guide before you can share it, and GitHub checks it again:

- It has only the entries the app knows, and none of them is too long.
- Every folder is inside the game's own folder.
- Links begin with `https://` and lead to a page, not to a download or a shortened address.
- There is a link to a page that says the same.
- The game isn't known to use anti-cheat, and the app doesn't already have its own way to add mods to it.
- There is only one guide for each game, and its file has the right name.

To run the same check yourself, in the folder with the source code:

```
PYTHONPATH=src python3 -m ally_companion.features.mods.guide_files game-guides
```

After that, someone reads the guide and compares it with its link. An accepted guide comes with the next version of the app. People who turned on **Get new and corrected guides once a day** get it sooner.
