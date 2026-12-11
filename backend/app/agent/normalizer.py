import re

ANALYZER_ALIASES = {
    "AU5812": ["au5812", "au 5812", "5812", "5800", "au-5812", "au 5800", "au5800"],
    "AU680": ["au680", "au 680", "680", "au-680"],
    "DXI800": ["dxi800", "dxi 800", "dxi", "dxi-800", "unicel dxi", "unicel dxi 800", "access dxi", "access dxi 800"],
    # Point-of-care test kits (not analyzers, but scoped the same way: by source document).
    "HCG": ["hcg", "pregnancy test", "alere hcg", "chorionic gonadotropin"],
    "MONO": ["mono test", "monotest", "mononucleosis", "sure vue", "surevue", "heterophile"],
}

_LOOKUP = {}
for canonical, aliases in ANALYZER_ALIASES.items():
    _LOOKUP[canonical.lower()] = canonical
    for alias in aliases:
        _LOOKUP[alias.lower()] = canonical


def normalize_analyzer(text: str) -> str | None:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)

    if cleaned in _LOOKUP:
        return _LOOKUP[cleaned]

    for alias, canonical in sorted(_LOOKUP.items(), key=lambda x: -len(x[0])):
        # Whole-token match so "mono" doesn't fire on "monoclonal" (a trailing plural "s" is allowed).
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}s?(?![a-z0-9])", cleaned):
            return canonical

    return None
