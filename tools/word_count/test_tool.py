"""Standalone test script: exit 0 = pass, non-zero = fail."""
import sys

from tool import run


def main() -> int:
    assert run("") == 0
    assert run("hello world") == 2
    assert run("  one\ttwo\nthree  ") == 3
    print("word_count tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
