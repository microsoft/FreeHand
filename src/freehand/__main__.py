import sys


def main() -> int:
    from freehand.pip_updates import using_installation
    with using_installation():
        from freehand.cli import main as run
        return run()


if __name__ == "__main__":
    sys.exit(main())
