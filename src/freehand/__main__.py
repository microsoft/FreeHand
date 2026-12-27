"""Where the `freehand` command and `python -m freehand` start."""
import sys


def main() -> int:
    # Before any other import: an automatic update can be replacing every file but the few needed to get here.
    from freehand import installation
    installation.use()
    from freehand import cli
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
