"""Whole-batch label trials, glyph packing orders and pickup records.

The batch entry runs every numbered title through the ordinary single-title
policy under one shared set of trial terms, so authorization, quotation and
per-glyph assignment stay identical to an individual trial.  A budget applies
to each title separately; two titles that happen to be equal still count as
two labels.

A packing order covers the complete labels of the latest trial.  Packs carry
glyphs of one face; a label claims whole packs, at most two, and only packs
whose face it selected.  The order respects the cabinet slot count, the total
number of stored glyph copies and the per-visitor fetch limit.  When no layout
fits, nothing is issued.  A later order in the same batch supersedes the old
one for labels that were never picked up; picked packs keep their slot.
"""
import json
import uuid

from .. import packing, policy
from ..codec import payload_hash
from ..errors import ServiceError
from . import corrections, gates, releases
from .intake import identifier

MAX_LABELS = 8
SLOTS = packing.MAX_SLOTS
ORDER_PREFIX = "ord-"


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS batches (
            batch TEXT PRIMARY KEY,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            latest_trial INTEGER,
            latest_order TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS batch_trials (
            trial INTEGER PRIMARY KEY,
            batch TEXT NOT NULL REFERENCES batches(batch),
            kind TEXT NOT NULL CHECK(kind IN ('trial','reorder')),
            terms TEXT NOT NULL,
            generation INTEGER NOT NULL,
            gate_epoch INTEGER NOT NULL,
            correction_epoch INTEGER NOT NULL,
            total INTEGER NOT NULL,
            complete INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS batch_trial_labels (
            trial INTEGER NOT NULL REFERENCES batch_trials(trial),
            label TEXT NOT NULL,
            title TEXT NOT NULL,
            complete INTEGER NOT NULL,
            quoted_cents INTEGER,
            missing TEXT NOT NULL,
            faces TEXT NOT NULL,
            assigned TEXT NOT NULL,
            terms TEXT NOT NULL,
            budget_cents INTEGER NOT NULL,
            PRIMARY KEY(trial,label)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pack_orders (
            id TEXT PRIMARY KEY,
            batch TEXT NOT NULL REFERENCES batches(batch),
            trial INTEGER NOT NULL REFERENCES batch_trials(trial),
            storage INTEGER NOT NULL,
            max_fetch INTEGER NOT NULL,
            capacity INTEGER NOT NULL,
            visitor INTEGER NOT NULL,
            slots INTEGER NOT NULL,
            superseded INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pack_order_packs (
            id TEXT NOT NULL REFERENCES pack_orders(id),
            pack TEXT NOT NULL,
            face TEXT NOT NULL,
            glyphs TEXT NOT NULL,
            PRIMARY KEY(id,pack)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pack_order_claims (
            id TEXT NOT NULL REFERENCES pack_orders(id),
            label TEXT NOT NULL,
            packs TEXT NOT NULL,
            faces TEXT NOT NULL,
            terms TEXT NOT NULL,
            budget_cents INTEGER NOT NULL,
            PRIMARY KEY(id,label)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pack_pickups (
            sequence INTEGER PRIMARY KEY,
            id TEXT NOT NULL REFERENCES pack_orders(id),
            label TEXT NOT NULL,
            packs TEXT NOT NULL,
            faces TEXT NOT NULL,
            glyphs TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(id,label)
        )
    """)


def identifier_for(value, field="batch"):
    if value is None:
        return "batch-" + uuid.uuid4().hex[:12]
    return identifier(value, field)


def label_ids(entry, position):
    """Label ids stay printable; numbered labels may reuse the title."""
    value = entry.get("id")
    if value is None:
        return f"label-{position}"
    if not isinstance(value, str) or not 1 <= len(value) <= 96 or not value.isprintable():
        raise ValueError("label id must use 1–96 printable characters")
    return value


def parse_labels(body):
    labels = body.get("labels")
    if not isinstance(labels, list) or not 1 <= len(labels) <= MAX_LABELS:
        raise ValueError(f"labels needs 1–{MAX_LABELS} entries")
    parsed, seen = [], set()
    for position, entry in enumerate(labels, 1):
        if not isinstance(entry, dict):
            raise ValueError("Each label must be an object with an id and a title")
        label = label_ids(entry, position)
        if label in seen:
            raise ValueError("Label ids must be unique inside a batch")
        seen.add(label)
        title = entry.get("title")
        if not isinstance(title, str):
            raise ValueError("Each label needs a title string")
        parsed.append((label, title))
    return parsed


def terms_for(body):
    terms = body.get("query")
    if not isinstance(terms, dict):
        raise ValueError("query must be a JSON object")
    shared = {key: value for key, value in terms.items() if key != "text"}
    policy.query({**shared, "text": "A"})
    return shared


def active_documents(db):
    generation = releases.current(db)
    overlay = gates.snapshot(db)
    rows = releases.rows_for(db, generation)
    active = overlay.select(rows)
    documents = [releases.payload(row) for row in active.values()]
    withdrawn = corrections.revoked(db)
    return {"generation": generation, "gate_epoch": overlay.epoch,
            "correction_epoch": corrections.epoch(db),
            "documents": corrections.apply(documents, withdrawn), "active": set(active)}


def evaluate(shared, labels, state):
    results = []
    for label, title in labels:
        request = policy.query({**shared, "text": title})
        decision = policy.decide(state["documents"], request)
        faces = [entry["face"] for entry in decision["chain"]]
        results.append({"id": label, "title": title, "decision": decision,
                        "faces": faces,
                        "terms": {**shared, "text": title}, "budget_cents": request["budget_cents"]})
    return results


def glyphs_used(results):
    """Distinct glyphs the batch assigns, one per face and codepoint."""
    used = set()
    for item in results:
        for entry in item["decision"]["chain"]:
            for code in entry["assigned"]:
                used.add((entry["face"], code))
    return used


def trial(db, body):
    """Run and record a whole-batch trial from the ordinary trial entry."""
    labels = parse_labels(body)
    shared = terms_for(body)
    batch = identifier_for(body.get("batch"))
    state = active_documents(db)
    results = evaluate(shared, labels, state)
    if len(glyphs_used(results)) > packing.MAX_GLYPHS:
        raise ValueError(f"A batch may use at most {packing.MAX_GLYPHS} distinct glyphs")
    trial_id = _record_trial(db, batch, "trial", shared, state, results, [])
    return _trial_report(db, batch, trial_id)


def _record_trial(db, batch, kind, shared, state, results, picked):
    db.execute("INSERT OR IGNORE INTO batches(batch) VALUES (?)", (batch,))
    cursor = db.execute("""
        INSERT INTO batch_trials(batch,kind,terms,generation,gate_epoch,correction_epoch,total,complete)
        VALUES (?,?,?,?,?,?,?,?)
    """, (batch, kind, payload_hash(shared), state["generation"], state["gate_epoch"],
          state["correction_epoch"], len(results),
          sum(item["id"] in picked or item["decision"]["license_plan"] == "complete"
              for item in results)))
    trial_id = cursor.lastrowid
    for item in results:
        complete = item["id"] in picked or item["decision"]["license_plan"] == "complete"
        db.execute("""
            INSERT INTO batch_trial_labels(trial,label,title,complete,quoted_cents,missing,
                 faces,assigned,terms,budget_cents) VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (trial_id, item["id"], item["title"], int(complete), item["decision"]["quoted_cents"],
              json.dumps(item["decision"]["missing"]), json.dumps(item["faces"]),
              json.dumps({entry["face"]: entry["assigned"] for entry in item["decision"]["chain"]}),
              json.dumps(item["terms"]), item["budget_cents"]))
    db.execute("UPDATE batches SET latest_trial=? WHERE batch=?", (trial_id, batch))
    return trial_id


def _trial_report(db, batch, trial_id=None):
    row = _latest_trial(db, batch, trial_id)
    labels = [dict(item) for item in db.execute(
        "SELECT * FROM batch_trial_labels WHERE trial=? ORDER BY rowid", (row["trial"],))]
    report = []
    for item in labels:
        report.append({"id": item["label"], "title": item["title"], "complete": bool(item["complete"]),
                       "quoted_cents": item["quoted_cents"], "faces": json.loads(item["faces"]),
                       "missing": json.loads(item["missing"]),
                       "assigned": json.loads(item["assigned"]), "budget_cents": item["budget_cents"]})
    complete = sum(1 for item in labels if item["complete"])
    return {"batch": batch, "trial": row["trial"], "kind": row["kind"],
            "labels": report, "total": len(labels), "complete": complete,
            "ready_rate": round(complete / len(labels), 6) if labels else None,
            "missing": [item["id"] for item in report if not item["complete"]],
            "generation": row["generation"], "gate_epoch": row["gate_epoch"],
            "correction_epoch": row["correction_epoch"]}


def _latest_trial(db, batch, trial_id=None):
    if trial_id is None:
        row = db.execute("""
            SELECT * FROM batch_trials WHERE batch=? ORDER BY trial DESC LIMIT 1
        """, (batch,)).fetchone()
    else:
        row = db.execute("SELECT * FROM batch_trials WHERE trial=? AND batch=?",
                         (trial_id, batch)).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_batch", "No trial was recorded for this batch")
    return row


def batch_coverage(db, body):
    """Latest recorded trial of one batch, as requested by the coverage query."""
    batch = identifier(body.get("batch"), "batch")
    row = _latest_trial(db, batch)
    labels = [dict(item) for item in db.execute(
        "SELECT label,complete,missing FROM batch_trial_labels WHERE trial=? ORDER BY rowid",
        (row["trial"],))]
    complete = sum(1 for item in labels if item["complete"])
    return {"batch": batch, "trial": row["trial"], "kind": row["kind"],
            "total": row["total"], "complete": complete,
            "ready_rate": round(complete / row["total"], 6) if row["total"] else None,
            "missing": [item["label"] for item in labels if not item["complete"]],
            "generation": row["generation"], "gate_epoch": row["gate_epoch"],
            "correction_epoch": row["correction_epoch"],
            "created_at": row["created_at"]}


def issue(db, body):
    """Build a packing order for the complete labels of the latest trial."""
    batch = identifier(body.get("batch"), "batch")
    trial_row = _latest_trial(db, batch)
    capacity = _limit(body, ("capacity", "copies"), "capacity")
    visitor = _limit(body, ("visitor", "visits"), "visitor")
    labels = [dict(item) for item in db.execute(
        "SELECT * FROM batch_trial_labels WHERE trial=? ORDER BY rowid", (trial_row["trial"],))]
    complete = [item for item in labels if item["complete"]]
    if not complete:
        raise ServiceError(409, "no_complete_labels", "No label in the batch is fully composed")
    carried, served = _picked_in_batch(db, batch)
    picked = set(served)
    pending = [{"id": item["label"], "glyphs": _assigned(item)}
               for item in complete if item["label"] not in picked]
    if not pending:
        raise ServiceError(409, "no_pending_labels",
                           "Every complete label in this batch was already picked up")
    result = packing.plan(pending, {"slots": SLOTS, "copies": capacity, "visitor": visitor},
                          carried, served)
    if result is None:
        raise ServiceError(409, "cabinet_full",
                           "No pack layout fits the cabinet and visitor limits")
    db.execute("UPDATE pack_orders SET superseded=1 WHERE batch=? AND superseded=0", (batch,))
    unpicked = [item for item in complete if item["label"] not in picked]
    order = _write_order(db, batch, trial_row["trial"], result, capacity, visitor, unpicked)
    return _order_report(db, order)


def _picked_in_batch(db, batch):
    """Packs and copy counts of labels already picked up anywhere in a batch."""
    picked = [dict(row) for row in db.execute("""
        SELECT pickup.* FROM pack_pickups AS pickup
        JOIN pack_orders AS orders ON orders.id=pickup.id
        WHERE orders.batch=? ORDER BY pickup.sequence
    """, (batch,))]
    carried, served, known = [], {}, set()
    for item in picked:
        for pack in _carried_packs(db, item["id"], [item]):
            if pack["pack"] not in known:
                known.add(pack["pack"])
                carried.append(pack)
        served[item["label"]] = _served_copies(db, item["id"], [item])[item["label"]]
    return carried, served


def _limit(body, names, field):
    cabinet = body.get("cabinet")
    if cabinet is not None and not isinstance(cabinet, dict):
        raise ValueError("cabinet must be an object")
    for name in names:
        if isinstance(cabinet, dict) and name in cabinet:
            value = cabinet[name]
            return policy.integer(value, field, 0, 1000000)
        if name in body:
            return policy.integer(body[name], field, 0, 1000000)
    raise ValueError(f"{field} is required")


def _assigned(row):
    assigned = json.loads(row["assigned"])
    return {face: [policy.parse_scalar(code) for code in codes]
            for face, codes in assigned.items()}


def _write_order(db, batch, trial_id, plan, capacity, visitor, labels):
    order = ORDER_PREFIX + uuid.uuid4().hex[:16]
    label_by_id = {item["label"]: item for item in labels}
    identifiers = {}
    for number, pack in enumerate(plan.packs, 1):
        identifiers[number - 1] = _pack_identifier(pack, number)
    db.execute("""
        INSERT INTO pack_orders(id,batch,trial,storage,max_fetch,capacity,visitor,slots,reason)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (order, batch, trial_id, plan.storage, plan.max_fetch, capacity, visitor, SLOTS,
          _reason(plan)))
    for index, pack in enumerate(plan.packs):
        db.execute("INSERT INTO pack_order_packs(id,pack,face,glyphs) VALUES (?,?,?,?)",
                   (order, identifiers[index], pack.face,
                    json.dumps([policy.point_code(point) for point in pack.glyphs])))
    for label, claim in plan.claims.items():
        item = label_by_id[label]
        db.execute("INSERT INTO pack_order_claims(id,label,packs,faces,terms,budget_cents) "
                   "VALUES (?,?,?,?,?,?)",
                   (order, label, json.dumps([identifiers[index] for index in claim]),
                    json.dumps(sorted({plan.packs[index].face for index in claim})),
                    json.dumps(json.loads(item["terms"])), item["budget_cents"]))
    db.execute("UPDATE batches SET latest_order=? WHERE batch=?", (order, batch))
    return order


def _requested_label(body):
    return label_ids({"id": body.get("label")}, 0)


def _pack_identifier(pack, position):
    return pack.pack or f"p{position}"


def _reason(plan):
    return ("fewest stored glyph copies first, then the smallest heaviest fetch: "
            f"{plan.storage} copies stored, heaviest fetch {plan.max_fetch}")


def _order_report(db, order):
    row = db.execute("SELECT * FROM pack_orders WHERE id=?", (order,)).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_order", "The packing order does not exist")
    packs = [{"pack": item["pack"], "face": item["face"], "glyphs": json.loads(item["glyphs"])}
             for item in db.execute(
                 "SELECT * FROM pack_order_packs WHERE id=? ORDER BY rowid", (order,))]
    claims = {item["label"]: json.loads(item["packs"]) for item in db.execute(
        "SELECT label,packs FROM pack_order_claims WHERE id=? ORDER BY rowid", (order,))}
    return {"order": row["id"], "batch": row["batch"], "trial": row["trial"],
            "packs": packs, "claims": claims,
            "occupancy": row["storage"], "max_fetch": row["max_fetch"],
            "cabinet": {"slots": row["slots"], "used_slots": len(packs),
                        "capacity": row["capacity"], "visitor": row["visitor"]},
            "reason": row["reason"], "created_at": row["created_at"]}


def pickup(db, body):
    """Confirm one label's packs, or read back the record of an earlier pickup."""
    order = identifier(body.get("order"), "order")
    label = _requested_label(body)
    claim = db.execute("SELECT * FROM pack_order_claims WHERE id=? AND label=?",
                       (order, label)).fetchone()
    if claim is None:
        raise ServiceError(404, "label_not_in_order", "The order does not cover this label")
    existing = db.execute("SELECT * FROM pack_pickups WHERE id=? AND label=?",
                          (order, label)).fetchone()
    if existing is not None:
        return _pickup_report(existing, replayed=True)
    if db.execute("SELECT superseded FROM pack_orders WHERE id=?", (order,)).fetchone()[0]:
        raise ServiceError(409, "order_superseded",
                           "A later packing order replaced this one; claim through the new order")
    packs = json.loads(claim["packs"])
    faces = json.loads(claim["faces"])
    state = active_documents(db)
    rows = {payload["id"]: payload for payload in state["documents"]}
    request = policy.query(json.loads(claim["terms"]))
    reasons = []
    licensed = []
    for face in faces:
        row = rows.get(face)
        if row is None or not policy.eligible(row, request):
            reasons.append(f"{face}:not_licensed")
        else:
            licensed.append(row)
    if faces and sum(row["fee_cents"] for row in licensed) > claim["budget_cents"]:
        reasons.append("over_budget")
    glyphs = []
    for pack_id in packs:
        pack = db.execute("SELECT * FROM pack_order_packs WHERE id=? AND pack=?",
                          (order, pack_id)).fetchone()
        if pack is None:
            reasons.append(f"{pack_id}:missing")
            continue
        row = rows.get(pack["face"])
        for code in json.loads(pack["glyphs"]):
            point = policy.parse_scalar(code)
            if row is None or not _covers(row["ranges"], point):
                reasons.append(f"{pack_id}:{code}:revoked")
            else:
                glyphs.append(code)
    if reasons:
        raise ServiceError(409, "packs_unavailable",
                           "The original packs can no longer be handed out: " + ", ".join(
                               sorted(set(reasons))))
    cursor = db.execute("INSERT INTO pack_pickups(id,label,packs,faces,glyphs) VALUES (?,?,?,?,?)",
                        (order, label, json.dumps(packs), json.dumps(faces),
                         json.dumps(sorted(set(glyphs)))))
    row = db.execute("SELECT * FROM pack_pickups WHERE sequence=?", (cursor.lastrowid,)).fetchone()
    return _pickup_report(row, replayed=False)


def _pickup_report(row, replayed):
    return {"order": row["id"], "label": row["label"], "picked": True,
            "faces": json.loads(row["faces"]), "packs": json.loads(row["packs"]),
            "glyphs": json.loads(row["glyphs"]), "sequence": row["sequence"],
            "picked_at": row["created_at"], "replayed": replayed}


def _covers(ranges, point):
    for start, end in ranges:
        if start <= point <= end:
            return True
    return False


def reorder(db, body):
    """Re-plan the unpicked labels while picked packs keep their slots."""
    batch = identifier(body.get("batch"), "batch")
    order_row = db.execute("SELECT * FROM pack_orders WHERE batch=? AND id=(SELECT latest_order "
                           "FROM batches WHERE batch=?)", (batch, batch)).fetchone()
    if order_row is None:
        raise ServiceError(404, "unknown_order", "The batch has no packing order")
    trial_row = db.execute("SELECT * FROM batch_trials WHERE trial=?",
                           (order_row["trial"],)).fetchone()
    labels = [dict(item) for item in db.execute(
        "SELECT * FROM batch_trial_labels WHERE trial=? ORDER BY rowid", (trial_row["trial"],))]
    shared = {key: value for key, value in json.loads(labels[0]["terms"]).items()
              if key not in {"text", "budget_cents"}}
    state = active_documents(db)
    carried, served = _picked_in_batch(db, batch)
    picked = set(served)
    results = []
    for item in labels:
        if item["label"] in picked:
            results.append({"id": item["label"], "title": item["title"],
                            "decision": {"license_plan": "complete", "quoted_cents": None,
                                         "chain": [], "missing": []},
                            "faces": json.loads(item["faces"]), "terms": json.loads(item["terms"]),
                            "budget_cents": item["budget_cents"]})
        else:
            request = policy.query(json.loads(item["terms"]))
            decision = policy.decide(state["documents"], request)
            results.append({"id": item["label"], "title": item["title"], "decision": decision,
                            "faces": [entry["face"] for entry in decision["chain"]],
                            "terms": json.loads(item["terms"]), "budget_cents": item["budget_cents"]})
    trial_id = _record_trial(db, batch, "reorder", shared, state, results, picked)
    pending = [item for item in results
               if item["id"] not in picked and item["decision"]["license_plan"] == "complete"]
    if not pending:
        return {"batch": batch, "changed": False, "trial": trial_id,
                "reason": "no unpicked label is fully composed", "order": order_row["id"],
                "complete": sum(1 for item in results
                                if item["id"] in picked
                                or item["decision"]["license_plan"] == "complete")}
    plan = packing.plan([{"id": item["id"], "glyphs": _assigned_from_decision(item["decision"])}
                         for item in pending],
                        {"slots": order_row["slots"], "copies": order_row["capacity"],
                         "visitor": order_row["visitor"]},
                        carried, served)
    if plan is None:
        return {"batch": batch, "changed": False, "trial": trial_id,
                "reason": "the cabinet cannot hold the remaining packs", "order": order_row["id"],
                "complete": sum(1 for item in results
                                if item["id"] in picked
                                or item["decision"]["license_plan"] == "complete")}
    db.execute("UPDATE pack_orders SET superseded=1 WHERE id=?", (order_row["id"],))
    unpicked = [item for item in labels if item["label"] not in picked]
    new_order = _write_order(db, batch, trial_id, plan, order_row["capacity"],
                             order_row["visitor"], unpicked)
    report = _order_report(db, new_order)
    report.update({"changed": True, "complete": sum(
        1 for item in results if item["id"] in picked
        or item["decision"]["license_plan"] == "complete"),
        "total": len(results)})
    return report


def _served_copies(db, order, picked_rows):
    """Copies each picked label took: every copy of every claimed pack."""
    sizes = {}
    for item in picked_rows:
        pack_ids = json.loads(item["packs"])
        for pack_id in pack_ids:
            if pack_id not in sizes:
                pack = db.execute("SELECT glyphs FROM pack_order_packs WHERE id=? AND pack=?",
                                  (order, pack_id)).fetchone()
                sizes[pack_id] = len(json.loads(pack["glyphs"]))
        sizes[item["label"]] = sum(sizes[pack_id] for pack_id in pack_ids)
    return {item["label"]: sizes[item["label"]] for item in picked_rows}


def _assigned_from_decision(decision):
    return {entry["face"]: [policy.parse_scalar(code) for code in entry["assigned"]]
            for entry in decision["chain"]}


def _carried_packs(db, order, picked_rows):
    """Picked packs keep their slot and copies; shareable ones stay licensed."""
    documents = {payload["id"]: payload for payload in active_documents(db)["documents"]}
    carried = {}
    for item in picked_rows:
        for pack_id in json.loads(item["packs"]):
            if pack_id in carried:
                continue
            pack = db.execute("SELECT * FROM pack_order_packs WHERE id=? AND pack=?",
                              (order, pack_id)).fetchone()
            glyphs = [policy.parse_scalar(code) for code in json.loads(pack["glyphs"])]
            row = documents.get(pack["face"])
            shareable = row is not None and all(_covers(row["ranges"], point)
                                                for point in glyphs)
            carried[pack_id] = {"pack": pack_id, "face": pack["face"],
                                "glyphs": glyphs, "shareable": shareable}
    return list(carried.values())
