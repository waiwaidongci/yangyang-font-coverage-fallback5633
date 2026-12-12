"""Supplier corrections that withdraw the right to use single glyphs.

A correction names one face and one codepoint.  From the moment it commits, the
face no longer covers that codepoint, so every fallback decision, every batch
trial and every packing order sees the reduced coverage.  Withdrawals are
append-only; the highest sequence is the correction epoch used by callers that
need a consistency fence.
"""
from .. import policy
from ..errors import ServiceError
from .intake import identifier, revision


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS glyph_corrections (
            sequence INTEGER PRIMARY KEY,
            face TEXT NOT NULL,
            point INTEGER NOT NULL CHECK(0 <= point AND point <= 1114111),
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(face, point)
        )
    """)


def epoch(db):
    row = db.execute("SELECT coalesce(max(sequence),0) FROM glyph_corrections").fetchone()
    return row[0]


def revoked(db):
    """Map face -> set of codepoints whose licence was withdrawn."""
    result = {}
    for row in db.execute("SELECT face,point FROM glyph_corrections ORDER BY sequence"):
        result.setdefault(row["face"], set()).add(row["point"])
    return result


def apply(documents, withdrawn):
    """Return copies of release documents with corrected coverage."""
    if not withdrawn:
        return documents
    adjusted = []
    for document in documents:
        points = withdrawn.get(document["id"])
        item = dict(document)
        if points:
            item["ranges"] = policy.withdraw(document["ranges"], points)
        adjusted.append(item)
    return adjusted


def withdraw(db, body):
    face = identifier(body.get("face"), "face")
    point = policy.parse_scalar(body.get("point"))
    reason = body.get("reason")
    if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 160 or not reason.strip().isprintable():
        raise ValueError("reason must contain 3–160 printable characters")
    known = db.execute("SELECT 1 FROM release_rows WHERE item_id=? LIMIT 1", (face,)).fetchone()
    if not known:
        raise ServiceError(404, "unknown_face", "The face has never been published")
    existing = db.execute("SELECT sequence FROM glyph_corrections WHERE face=? AND point=?",
                          (face, point)).fetchone()
    if existing is not None:
        return {"face": face, "point": policy.point_code(point), "correction": existing["sequence"],
                "epoch": epoch(db), "changed": False}
    cursor = db.execute("INSERT INTO glyph_corrections(face,point,reason) VALUES (?,?,?)",
                        (face, point, reason.strip()))
    return {"face": face, "point": policy.point_code(point), "correction": cursor.lastrowid,
            "epoch": epoch(db), "changed": True}


def history(db, body):
    limit = body.get("limit", 25)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be 1–100")
    after = revision(body.get("after", 0), "after")
    rows = [dict(row) for row in db.execute(
        "SELECT sequence,face,point,reason,created_at FROM glyph_corrections "
        "WHERE sequence>? ORDER BY sequence LIMIT ?", (after, limit))]
    for row in rows:
        row["point"] = policy.point_code(row["point"])
    return {"epoch": epoch(db), "after": rows[-1]["sequence"] if len(rows) == limit else None,
            "corrections": rows}
