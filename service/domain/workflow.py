"""Transaction entry points for the online business service."""
from ..codec import payload_hash
from ..errors import ServiceError
from . import batches, corrections, decisions, gates, intake, observations, releases

PRIMARY = "compose-font-fallback"
BATCH = "compose-batch"
ORDER = "issue-pack-order"


def configure(db):
    for module in (releases, intake, gates, decisions, observations, corrections, batches):
        module.configure(db)
    db.execute("""
        CREATE TABLE IF NOT EXISTS seed_history (
            seed TEXT PRIMARY KEY,
            generation INTEGER NOT NULL REFERENCES releases(generation),
            fixture_hash TEXT NOT NULL
        )
    """)


def stage(db, body):
    return intake.stage(db, body, releases.current(db))


def block(db, body):
    return gates.transition(db, body, releases.current(db), True)


def unblock(db, body):
    return gates.transition(db, body, releases.current(db), False)


def reconcile(db, body):
    return gates.reconcile(db, body, releases.current(db))


def decide(db, body):
    if "labels" in body:
        return batches.trial(db, body)
    save = body.get("save_receipt", False)
    if type(save) is not bool:
        raise ValueError("save_receipt must be a boolean")
    decision = decisions.evaluate(db, body)
    result = decision.response()
    result["observation"] = observations.record(db, decision)
    if save:
        result["receipt"] = decisions.issue(db, decision)
    return result


def issue_pack_order(db, body):
    return batches.issue(db, body)


def coverage(db, body):
    if "batch" in body:
        return batches.batch_coverage(db, body)
    return observations.coverage(db, body)


def seed(db, body):
    name = intake.identifier(body.get("seed"), "seed")
    source = "seed:" + name
    intake.identifier(source, "internal seed draft")
    rows = body.get("rows")
    digest = payload_hash(rows)
    prior = db.execute("SELECT generation,fixture_hash FROM seed_history WHERE seed=?", (name,)).fetchone()
    if prior:
        if prior["fixture_hash"] != digest:
            raise ServiceError(409, "seed_conflict", "The same seed name was used for different rows")
        return {"seed": name, "generation": prior["generation"], "changed": False}
    head = releases.current(db)
    if head != 0:
        raise ServiceError(409, "seed_nonempty", "Seed is for an uninitialized database")
    staged = intake.stage(db, {"draft": source, "rows": rows}, head)
    release = releases.publish(db, {"draft": source, "expected_generation": head})
    db.execute("INSERT INTO seed_history VALUES(?,?,?)", (name, release["generation"], digest))
    return {"seed": name, "generation": release["generation"], "changed": True,
            "rejected": staged["rejected"], "item_count": release["item_count"]}


def status(db, body):
    return {"release": releases.metadata(db, releases.current(db)), "gate_epoch": gates.epoch(db),
            "correction_epoch": corrections.epoch(db), "policy_hash": decisions.POLICY_HASH}


REPLAY_ACTIONS = frozenset({"stage-rows", "publish", "rollback", "exclude", "restore",
                            "reconcile-exclusions", "correct-glyph"})
ACTIONS = {
    "stage-rows": stage,
    "inspect-draft": intake.inspect,
    "publish": releases.publish,
    "rollback": releases.rollback,
    "release-history": releases.history,
    "exclude": block,
    "restore": unblock,
    "reconcile-exclusions": reconcile,
    "exclusion-history": gates.changes,
    "explain-exclusion": gates.explain,
    "correct-glyph": corrections.withdraw,
    "correction-history": corrections.history,
    PRIMARY: decide,
    BATCH: batches.trial,
    ORDER: issue_pack_order,
    "pick-up-packs": batches.pickup,
    "reissue-pack-order": batches.reorder,
    "review-receipt": decisions.review,
    "recent-receipts": decisions.recent,
    "coverage": coverage,
    "compare-coverage": observations.compare,
    "trace-lookups": observations.trace,
    "status": status,
    "seed": seed,
}
