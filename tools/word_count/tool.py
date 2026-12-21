"""Example tool: count words in a string. No I/O, no network, no secrets."""


def run(text: str) -> int:
    """Return the number of whitespace-separated words in text."""
    return len(text.split())
