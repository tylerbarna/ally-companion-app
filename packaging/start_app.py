"""Where the packaged Windows app starts. PyInstaller cannot follow the relative imports of a package's __main__."""

import sys

from ally_companion.python_mode import is_python_command, run_like_python


def start() -> int:
    # A computer asks the handheld many small things this way, and none of them needs the whole app loaded first.
    argv = ["-I", "-"] if sys.argv[1:] == ["--internal-exec-stdin"] else sys.argv[1:]
    if is_python_command(argv):
        return run_like_python(argv)
    from ally_companion.__main__ import main

    return main()


if __name__ == "__main__":
    raise SystemExit(start())
