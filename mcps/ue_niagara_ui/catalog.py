"""Search saved Niagara asset names, locations and UI references without guessing."""

import re
import unicodedata


def _words(value):
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"([a-z\d])([A-Z])", r"\1 \2", text)
    return re.findall(r"[^\W_]+", text.casefold())


def search_catalog(systems, query, aliases=None, limit=12):
    """Rank exact paths/names first. Every search term needs matching metadata."""
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    terms = _words(query)
    if not terms:
        raise ValueError("Provide an effect name, package path or search terms")
    aliases = aliases or {}
    matches = []
    for system in systems:
        package = system["package"]
        name = package.rsplit("/", 1)[-1]
        fields = {"name": name, "control": " ".join(c["control"] for c in system.get("controls", [])),
                  "folder": package.rsplit("/", 1)[0],
                  "widget_reference": " ".join(system["widgets"]),
                  "alias": " ".join(aliases.get(package, []))}
        words = {key: set(_words(value)) for key, value in fields.items()}
        exact = query.strip().casefold() in (name.casefold(), package.casefold())
        evidence = {}
        for term in terms:
            for key in fields:
                if term in words[key] or (len(term) > 2 and any(term in word for word in words[key])):
                    evidence[term] = key
                    break
        if not exact and len(evidence) != len(set(terms)):
            continue
        score = 1000 if exact else sum({"name": 8, "control": 7, "alias": 6, "folder": 3, "widget_reference": 2}[k]
                                        for k in evidence.values())
        matches.append(dict(system, score=score, matched=evidence))
    matches.sort(key=lambda item: (-item["score"], item["package"]))
    return {"status": "found" if matches else "no_match", "total": len(matches),
            "results": matches[:limit]}
