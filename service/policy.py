"""Select a licensed font fallback chain by exact Unicode coverage."""
from bisect import bisect_right
from datetime import date
import re


SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
SCALAR = re.compile(r"U\+([0-9A-Fa-f]{4,6})\Z")
USES = {"print", "web", "ebook", "signage"}
STATE_LIMIT = 20000


def _key(value, field):
    if not isinstance(value, str) or SLUG.fullmatch(value) is None:
        raise ValueError(f"invalid {field}")
    return value


def _integer(value, field, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{field} must be between {lower} and {upper}")
    return value


integer = _integer


def _date(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise ValueError("license date must be YYYY-MM-DD")
    return date.fromisoformat(value).isoformat()


def _keys(value, field, minimum=1):
    if not isinstance(value, list) or not minimum <= len(value) <= 16:
        raise ValueError(f"{field} must contain between {minimum} and 16 items")
    return list(dict.fromkeys(_key(item, field) for item in value))


def _scalar(value):
    matched = SCALAR.fullmatch(value) if isinstance(value, str) else None
    if matched is None:
        raise ValueError("Unicode scalar format must be U+XXXX")
    number = int(matched.group(1), 16)
    if number > 0x10FFFF or 0xD800 <= number <= 0xDFFF:
        raise ValueError("out-of-range Unicode scalar")
    return number


def _scalar_pair(pair):
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        raise ValueError("coverage range requires two Unicode scalars")
    start, end = map(_scalar, pair)
    if end < start or start <= 0xDFFF and end >= 0xD800:
        raise ValueError("reversed or surrogate-crossing range")
    return start, end


def merge_ranges(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def withdraw(ranges, points):
    """Remove single codepoints from a normalized coverage table."""
    removed = set(points)
    result = []
    for start, end in ranges:
        cursor = start
        while cursor <= end:
            if cursor in removed:
                cursor += 1
                continue
            run_end = cursor
            while run_end + 1 <= end and run_end + 1 not in removed:
                run_end += 1
            result.append([cursor, run_end])
            cursor = run_end + 1
    return result


parse_scalar = _scalar


def point_code(number):
    return f"U+{number:04X}"


def _ranges(source):
    if not isinstance(source, list) or not 1 <= len(source) <= 64:
        raise ValueError("coverage must contain one to sixty-four ranges")
    return merge_ranges([_scalar_pair(pair) for pair in source])


def validate(row):
    start = _date(row.get("valid_from"))
    end = _date(row.get("valid_to"))
    rights = _keys(row.get("uses"), "uses")
    embedded = row.get("embedding_allowed")
    if end < start or set(rights) - USES or type(embedded) is not bool:
        raise ValueError("invalid license window, grant, or embedding authorization")
    weight_min = _integer(row.get("weight_min"), "weight_min", 100, 900)
    return {
        "id": _key(row.get("id"), "id"), "family": _key(row.get("family"), "family"),
        "weight_min": weight_min, "weight_max": _integer(row.get("weight_max"), "weight_max", weight_min, 900),
        "valid_from": start, "valid_to": end, "uses": rights,
        "markets": _keys(row.get("markets"), "markets"), "embedding_allowed": embedded,
        "fee_cents": _integer(row.get("fee_cents"), "fee_cents", 0, 10000000),
        "ranges": _ranges(row.get("coverage")),
    }


def query(body):
    text = body.get("text")
    if not isinstance(text, str) or not 1 <= len(text) <= 5000:
        raise ValueError("text must contain 1 to 5000 characters")
    points = sorted(set(map(ord, text)) - {9, 10, 13})
    if not 1 <= len(points) <= 64 or any(0xD800 <= value <= 0xDFFF for value in points):
        raise ValueError("text must contain 1 to 64 distinct Unicode scalars")
    usage = _key(body.get("use"), "use")
    if usage not in USES:
        raise ValueError("unrecognized distribution channel")
    return {"points": points, "use": usage, "market": _key(body.get("market"), "market"),
            "as_of": _date(body.get("as_of")), "weight": _integer(body.get("weight", 400), "weight", 100, 900),
            "max_faces": _integer(body.get("max_faces", 3), "max_faces", 1, 5),
            "budget_cents": _integer(body.get("budget_cents"), "budget_cents", 0, 20000000),
            "preferred_families": _keys(body.get("preferred_families", []), "preferred_families", 0)}


def eligible(row, request):
    return (request["use"] in row["uses"]
            and (request["market"] in row["markets"] or "world" in row["markets"])
            and row["valid_from"] <= request["as_of"] <= row["valid_to"]
            and row["weight_min"] <= request["weight"] <= row["weight_max"]
            and (request["use"] not in {"web", "ebook"} or row["embedding_allowed"]))


def _mask(ranges, points):
    starts = [first for first, _ in ranges]
    result = 0
    for bit, point in enumerate(points):
        after = bisect_right(starts, point)
        if after and point <= ranges[after - 1][1]:
            result |= 1 << bit
    return result


def _candidates(rows, request):
    preferred = set(request["preferred_families"])
    for row in sorted(rows, key=lambda item: item["id"]):
        if not eligible(row, request) or row["fee_cents"] > request["budget_cents"]:
            continue
        covered = _mask(row["ranges"], request["points"])
        if covered:
            yield row["id"], (row, covered, int(row["family"] not in preferred))


def _assign(candidates, request):
    states = {(0, 0): (0, 0, ())}
    for ident, (row, covered, fallback) in candidates.items():
        for (mask, count), (cost, penalty, chain) in tuple(states.items()):
            new_mask = mask | covered
            new_cost = cost + row["fee_cents"]
            if new_mask == mask or new_cost > request["budget_cents"] or count >= request["max_faces"]:
                continue
            key = (new_mask, count + 1)
            choice = (new_cost, penalty + fallback, (*chain, ident))
            if key not in states or choice < states[key]:
                states[key] = choice
                if len(states) > STATE_LIMIT:
                    return None
    selection, _ = min(states.items(), key=lambda entry: (-entry[0][0].bit_count(), entry[1][0],
                                                          entry[0][1], entry[1][1], entry[1][2]))
    return states[selection]


def _point_codes(points, mask):
    return [f"U+{point:04X}" for bit, point in enumerate(points) if mask & (1 << bit)]


def decide(rows, request):
    candidates = dict(_candidates(rows, request))
    total_mask = (1 << len(request["points"])) - 1
    result = _assign(candidates, request)
    if result is None:
        return {"license_plan": "manual_review", "quoted_cents": None, "chain": [],
                "missing": _point_codes(request["points"], total_mask), "used": []}
    price, _, chain = result
    chain = sorted(chain, key=lambda key: (candidates[key][2], -candidates[key][1].bit_count(), key))
    remaining = total_mask
    manifest = []
    for key in chain:
        row, mask, _ = candidates[key]
        assigned = mask & remaining
        manifest.append({"face": key, "family": row["family"], "effective_through": row["valid_to"],
                         "assigned": _point_codes(request["points"], assigned)})
        remaining &= ~mask
    return {"license_plan": "partial" if remaining else "complete", "quoted_cents": price,
            "chain": manifest, "missing": _point_codes(request["points"], remaining), "used": chain}
