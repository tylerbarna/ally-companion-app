# Code signing policy

**The downloads are not signed yet.** Windows and macOS therefore warn you when you open them for the first time. We would like to have the Windows app signed for free as an open-source project, and this page says what already applies.

## Who does what

| Role | Who | What it means |
| :--- | :--- | :--- |
| Committers and reviewers | [The owner of this repository](https://github.com/tylerbarna/ally-companion-app) | May change the source code, and reads every change that others suggest before it is taken in |
| Approver | [The owner of this repository](https://github.com/tylerbarna/ally-companion-app) | Decides for each release by hand whether it may be signed |

The rule for everyone with one of these roles: no file is signed before two-factor sign-in is on, both on GitHub and at the signing service.

## What is signed, and what is not

- **Only our own files:** the program `AllyCompanion.exe` and the installer `Ally-Companion-Setup.exe`. Both name the product and the version in their details.
- **Not the parts made by others,** such as Python and its libraries. They stay as their makers published them. [Third-Party Notices](https://github.com/tylerbarna/ally-companion-app/blob/main/THIRD_PARTY_NOTICES.md) lists them with their licenses, which are all open source.

## Where the files come from

Every release is built from the public source code by [a script that everyone can read](https://github.com/tylerbarna/ally-companion-app/blob/main/.github/workflows/release.yml), on GitHub's own computers. Nobody builds a release at home. It is published only after all tests have passed for exactly that source code.

You can check this today, without a signature: each release has a list of checksums and a proof of where it was built. With [GitHub's command-line tool](https://cli.github.com):

```bash
gh attestation verify Ally-Companion-Setup.exe --repo tylerbarna/ally-companion-app
```

**Get Updates** in the app checks new versions in the same way before it uses them.

## Privacy, changes and removal

- [Privacy policy](PRIVACY.md): what the app sends, and how to turn it off
- [Safety & Security](SAFETY_AND_SECURITY.md): what the app changes, and what it never touches
- [Troubleshooting](TROUBLESHOOTING.md): how to remove the app and undo what it changed

If a signed file ever does something it should not, please [tell us privately](https://github.com/tylerbarna/ally-companion-app/security/advisories/new).
