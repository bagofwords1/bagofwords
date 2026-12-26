"""A light English suffix stripper shared by keyword matching and full-text search."""
from __future__ import annotations


def stem(word: str) -> str:
    """Very light suffix stripper so morphological variants map to the same
    stem (revenues/revenue, churned/churn, cancelling/cancel, matches/match).

    Both query and document keywords go through this, so the only thing
    that matters is consistency — not linguistic correctness.
    """
    if len(word) <= 3:
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    stemmed = word
    if word.endswith("es") and len(word) - 2 >= 3 and (
        word[-3] in "sxz" or word.endswith(("ches", "shes"))
    ):
        stemmed = word[:-2]          # matches -> match, boxes -> box
    elif word.endswith("s") and not word.endswith("ss") and len(word) - 1 >= 3:
        stemmed = word[:-1]          # revenues -> revenue, sales -> sale
    else:
        for suffix in ("ing", "ed"):
            if word.endswith(suffix) and len(word) - len(suffix) >= 3:
                stemmed = word[: -len(suffix)]
                break
    # Collapse a trailing double consonant (cancell -> cancel, plann -> plan)
    if len(stemmed) >= 4 and stemmed[-1] == stemmed[-2] and stemmed[-1] not in "aeiou":
        stemmed = stemmed[:-1]
    return stemmed
