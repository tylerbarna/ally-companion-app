"""Where the packaged Windows app starts. PyInstaller cannot follow the relative imports of a package's __main__."""

from ally_companion.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
