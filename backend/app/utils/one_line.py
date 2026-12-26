"""One-line previews of free text, for connector listings and confirmations."""


def one_line(text, n: int = 80) -> str:
    """Collapse all whitespace in ``text`` to single spaces and keep at most
    ``n`` characters, the last one an ellipsis when something was cut. Any
    value is accepted: it is turned into a string first, and a falsy one
    gives ``""``."""
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def snippet(text: str, n: int = 60) -> str:
    """Same clipping for a message body, with a shorter default. ``text`` must
    be a string or ``None``; unlike ``one_line`` it is not converted."""
    one = " ".join((text or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"
