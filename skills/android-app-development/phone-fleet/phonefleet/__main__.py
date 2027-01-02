"""Runs as `python -m phonefleet`, and as a plain file, which works from any folder with `python -I`."""
import sys


def _run() -> int:
    if sys.version_info < (3, 12):
        print(f"`phone` needs Python 3.12 or newer; this is {sys.version.split()[0]}, {sys.executable}. Install it with: winget install Python.Python.3.12", file=sys.stderr)
        return 2
    if not __package__:
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    try:
        from phonefleet.cli import main
        return main()
    except KeyboardInterrupt:
        return 130
    except Exception as error:      # Python would end with 1, which means that the app's tests failed
        print(f"`phone` could not run: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(_run())
