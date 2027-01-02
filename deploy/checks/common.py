"""What every check shares: refusals, and capped reading of ASCII lines."""

LIST_CAP = 4_000_000
# what parsing untrusted JSON raises: bad UTF-8 or syntax, or nesting too deep
JSON_ERRORS = (ValueError, RecursionError)


class Reject(Exception):
    """An input is refused. The message, if not None, goes to stderr."""


def read_capped(path: str, cap: int, what: str) -> bytes:
    """Return a file's bytes, refusing one over the cap."""
    with open(path, "rb") as file:
        data = file.read(cap + 1)
    if len(data) > cap:
        raise Reject(f"{what}: over {cap:,} bytes")
    return data


def lines(data: bytes, what: str) -> list[str]:
    """Return the lines of strict ASCII text, split on newlines only."""
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise Reject(f"{what}: a byte isn't ASCII") from None
    rows = text.split("\n")
    if rows[-1] == "":
        rows.pop()
    return rows
