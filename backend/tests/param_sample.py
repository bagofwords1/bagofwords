"""Thin out large parametrize matrices for pull-request runs (``--sample-params``).

A test parametrized over the product of two or more lists (every denied
function in every spelling, every statement in every dialect) grows to
hundreds of cases that mostly repeat one another. With ``--sample-params``
such a test keeps only the cases needed for every value of every parameter to
appear at least once; the rest are deselected. Without the flag, and on pushes
to main, every case runs.

Only tests with at least ``MIN_CASES`` cases and two or more parameters are
touched. A parameter value that is not plain data (an object, a callable)
cannot be compared between cases, so a case holding one is always kept.
"""
import collections

MIN_CASES = 50
_PLAIN = (str, bytes, int, float, bool, type(None))


def _key(value):
    if isinstance(value, _PLAIN):
        return (type(value).__name__, value)
    if isinstance(value, (tuple, list, frozenset)):
        parts = [_key(v) for v in value]
        if any(p is None for p in parts):
            return None
        if isinstance(value, frozenset):
            parts = sorted(parts, key=repr)
        return (type(value).__name__, tuple(parts))
    return None


def sample(items):
    """Split ``items`` into (kept, dropped), keeping collection order."""
    by_function = collections.defaultdict(list)
    for item in items:
        if getattr(item, "callspec", None) is not None:
            by_function[item.nodeid.split("[", 1)[0]].append(item)

    dropped = set()
    for cases in by_function.values():
        if len(cases) < MIN_CASES or len(cases[0].callspec.params) < 2:
            continue
        seen = set()
        for item in cases:
            adds = False
            for name, value in item.callspec.params.items():
                key = _key(value)
                if key is None:
                    adds = True
                elif (name, key) not in seen:
                    seen.add((name, key))
                    adds = True
            if not adds:
                dropped.add(id(item))
    return ([i for i in items if id(i) not in dropped],
            [i for i in items if id(i) in dropped])
