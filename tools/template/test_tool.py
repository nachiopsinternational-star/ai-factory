"""Template test script: exit 0 = pass, non-zero = fail."""
import sys

from tool import run


def main() -> int:
    assert run("  hi  ") == "hi"
    print("template tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
