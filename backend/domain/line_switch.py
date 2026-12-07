"""Line-switch interface: blind validation and atomic switch+scoring submission.

The submission endpoint performs the line change and enqueues the two-state
scoring job in ONE database transaction. The job payload carries a snapshot of
the chosen version's cutoffs (``LineSet.snapshot``); the worker and every retry
score both states from that payload and never read the currently active line,
so retrying a job cannot silently switch the line set.
"""
from typing import Any, Sequence

from core.errors import DomainError
from core.jobs import enqueue
from domain import blind_review, seed as seed_module, synthetic
from domain.blind_review import LineSet, LineReport, evaluate_line

JOB_KIND = "score_line_switch"
PROFILE = synthetic.HULL_PROFILE
BATCH_CODE = synthetic.BATCH_CODE
OLD_VERSION = "LX-OLD"

_STATE_COLUMNS = ("empty", "loaded")


# --------------------------------------------------------------------------- #
# Scenario installation (idempotent)
# --------------------------------------------------------------------------- #
def install_blind_scenario(conn) -> dict[str, int]:
    """Seed the master-labeled blind batch and the candidate line versions."""
    # References + base inventory are the training set and hull context; the
    # seed is idempotent (ON CONFLICT DO NOTHING).
    seed_module.seed(conn)

    pads = synthetic.build_blind_batch()
    for pad in pads:
        conn.execute(
            "INSERT INTO blind_batch_pads(code,batch,profile,master_label,label_note) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (code) DO NOTHING",
            (
                pad.code, BATCH_CODE, PROFILE, pad.label,
                "师傅同艇型判定：正压" if pad.label == synthetic.LABEL_POSITIVE
                else "师傅同艇型判定：偏压（左侧异常）",
            ),
        )
        for state in _STATE_COLUMNS:
            conn.execute(
                "INSERT INTO blind_batch_maps(pad,load_state,meter_points) "
                "VALUES (%s,%s,%s) ON CONFLICT (pad,load_state) DO NOTHING",
                (pad.code, state, pad.maps[state]),
            )

    scorers = _reference_scorers(conn, PROFILE)
    lines = blind_review.default_candidate_lines(scorers, PROFILE)
    for line in lines:
        conn.execute(
            "INSERT INTO scoring_line_versions(version,profile,empty_cutoff,loaded_cutoff,"
            "policy,is_old,status,created_by) VALUES (%s,%s,%s,%s,%s,%s,'candidate','admin') "
            "ON CONFLICT (version) DO NOTHING",
            (line.version, line.profile, line.empty_cutoff, line.loaded_cutoff,
             line.policy, line.is_old),
        )

    # The model-derived incumbent is the active production line until a switch
    # order activates another version.
    conn.execute(
        "UPDATE scoring_line_versions SET status='active' "
        "WHERE version=%s AND profile=%s AND status='candidate' "
        "AND NOT EXISTS (SELECT 1 FROM scoring_line_versions "
        "                 WHERE profile=%s AND status='active')",
        (OLD_VERSION, PROFILE, PROFILE),
    )
    return {"blind_pads": len(pads), "line_versions": len(lines)}


# --------------------------------------------------------------------------- #
# Read helpers
# --------------------------------------------------------------------------- #
def _reference_maps(conn, profile: str) -> dict[str, list[list[float]]]:
    rows = conn.execute(
        "SELECT load_state, meter_points FROM pressure_references "
        "WHERE profile=%s ORDER BY load_state, ref LIMIT 160",
        (profile,),
    ).fetchall()
    references: dict[str, list[list[float]]] = {"empty": [], "loaded": []}
    for row in rows:
        references[row["load_state"]].append(list(row["meter_points"]))
    missing = [state for state in _STATE_COLUMNS if len(references[state]) < 12]
    if missing:
        raise DomainError(
            409, f"Profile {profile} needs at least twelve calibration maps per state "
                 f"(missing: {', '.join(missing)})",
        )
    return references


def _reference_scorers(conn, profile: str) -> dict[str, Any]:
    return blind_review.fit_reference_scorers(_reference_maps(conn, profile))


def _batch_pads(conn, batch: str = BATCH_CODE) -> list[synthetic.BlindPad]:
    rows = conn.execute(
        "SELECT p.code AS code, p.master_label AS label, m.load_state AS state, "
        "       m.meter_points AS points "
        "FROM blind_batch_pads p JOIN blind_batch_maps m ON m.pad = p.code "
        "WHERE p.batch=%s ORDER BY p.code, m.load_state",
        (batch,),
    ).fetchall()
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = grouped.setdefault(row["code"], {"label": row["label"], "maps": {}})
        item["maps"][row["state"]] = list(row["points"])
    if len(grouped) < 2:
        raise DomainError(409, f"Blind batch {batch} has no measured maps")
    return [
        synthetic.BlindPad(code=code, label=item["label"], maps=item["maps"])
        for code, item in sorted(grouped.items())
    ]


def list_versions(conn, profile: str | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT version,profile,empty_cutoff,loaded_cutoff,policy,is_old,status,"
           "created_by,created_at FROM scoring_line_versions")
    params: tuple = ()
    if profile:
        sql += " WHERE profile=%s"
        params = (profile,)
    sql += " ORDER BY (status='active') DESC, is_old DESC, version"
    return conn.execute(sql, params).fetchall()


def list_blind_batch(conn, batch: str = BATCH_CODE) -> list[dict[str, Any]]:
    pads = conn.execute(
        "SELECT code,batch,profile,master_label,label_note FROM blind_batch_pads "
        "WHERE batch=%s ORDER BY code", (batch,),
    ).fetchall()
    maps = conn.execute(
        "SELECT pad,load_state,meter_points FROM blind_batch_maps "
        "WHERE pad = ANY(SELECT code FROM blind_batch_pads WHERE batch=%s) "
        "ORDER BY pad, load_state", (batch,),
    ).fetchall()
    maps_by_pad: dict[str, dict[str, list[float]]] = {}
    for row in maps:
        maps_by_pad.setdefault(row["pad"], {})[row["load_state"]] = list(row["meter_points"])
    result = []
    for pad in pads:
        result.append({
            **pad,
            "label_zh": synthetic.LABEL_ZH.get(pad["master_label"], pad["master_label"]),
            "maps": maps_by_pad.get(pad["code"], {}),
        })
    return result


def _line_from_row(row: dict[str, Any]) -> LineSet:
    return LineSet(
        version=row["version"], profile=row["profile"],
        empty_cutoff=float(row["empty_cutoff"]),
        loaded_cutoff=float(row["loaded_cutoff"]),
        policy=row.get("policy") or "", is_old=bool(row.get("is_old")),
    )


# --------------------------------------------------------------------------- #
# Blind validation
# --------------------------------------------------------------------------- #
def validate(
    conn,
    *,
    profile: str = PROFILE,
    batch: str = BATCH_CODE,
    versions: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Blind-validate every registered (or selected) line set on the batch."""
    scorers = _reference_scorers(conn, profile)
    pads = _batch_pads(conn, batch)

    rows = list_versions(conn, profile)
    if versions:
        wanted = set(versions)
        rows = [row for row in rows if row["version"] in wanted]
        missing = wanted - {row["version"] for row in rows}
        if missing:
            raise DomainError(404, f"Unknown scoring line versions: {', '.join(sorted(missing))}")
    if not rows:
        raise DomainError(409, f"No scoring line versions registered for profile {profile}")

    lines = [_line_from_row(row) for row in rows]
    reports = blind_review.evaluate_all(lines, pads, scorers)
    decision = blind_review.choose_line(reports, old_version=OLD_VERSION)
    return {
        "batch": batch,
        "profile": profile,
        "training_maps": {state: len(_reference_maps(conn, profile)[state]) for state in _STATE_COLUMNS},
        "batch_pads": len(pads),
        "decision": decision.to_dict(),
        "reports": [report.to_dict() for report in reports],
    }


# --------------------------------------------------------------------------- #
# Atomic switch + scoring submission
# --------------------------------------------------------------------------- #
def submit_switch(
    conn,
    *,
    actor: str,
    version: str | None = None,
    auto: bool = False,
    profile: str = PROFILE,
    batch: str = BATCH_CODE,
) -> dict[str, Any]:
    """Activate a line version and enqueue its pinned two-state scoring job."""
    if not version and not auto:
        raise DomainError(422, "Provide version=<line> or auto=true to apply the blind-review choice")

    validation = validate(conn, profile=profile, batch=batch)
    decision = blind_review.Decision(
        action=validation["decision"]["action"],
        selected_version=validation["decision"]["selected_version"],
        reason=validation["decision"]["reason"],
        rationale=validation["decision"]["rationale"],
        frontier_versions=validation["decision"]["frontier_versions"],
        reports=[],
    )

    if auto or version is None:
        chosen_version = decision.selected_version
        if not chosen_version:
            raise DomainError(409, "Blind review produced no selectable line version")
        action = "keep_old" if decision.action == "keep_old" else "switch_and_score"
        reason = decision.reason
        rationale = decision.rationale
    else:
        chosen_version = version
        action = "switch_and_score"
        reason = "explicit_submission"
        rationale = f"主管/场员显式提交判分线 {chosen_version}，换线与两态判分同事务入队。"

    version_row = conn.execute(
        "SELECT * FROM scoring_line_versions WHERE version=%s AND profile=%s FOR UPDATE",
        (chosen_version, profile),
    ).fetchone()
    if version_row is None:
        raise DomainError(404, f"Scoring line version {chosen_version} is not registered for {profile}")
    line = _line_from_row(version_row)

    # Recompute the chosen line's counts from the same blind maps for the order
    # record; the worker persists the per-pad evidence under the pinned payload.
    scorers = _reference_scorers(conn, profile)
    pads = _batch_pads(conn, batch)
    report: LineReport = evaluate_line(line, pads, scorers)

    if action == "switch_and_score":
        # Atomic line change: retire every other active line for this profile,
        # then activate the submitted version (one partial-unique-index state).
        conn.execute(
            "UPDATE scoring_line_versions SET status='retired' "
            "WHERE profile=%s AND status='active' AND version <> %s",
            (profile, chosen_version),
        )
        conn.execute(
            "UPDATE scoring_line_versions SET status='active' WHERE version=%s",
            (chosen_version,),
        )
    else:
        # keep_old: do not retire the incumbent; make sure it is the active line.
        conn.execute(
            "UPDATE scoring_line_versions SET status='active' WHERE version=%s",
            (chosen_version,),
        )

    order = conn.execute(
        "INSERT INTO line_switch_orders(batch,profile,version,action,decision,reason,"
        "wrong_release,wrong_block,requested_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (batch, profile, chosen_version, action, reason, rationale,
         report.wrong_release, report.wrong_block, actor),
    ).fetchone()

    # Version pinning: cutoffs are snapshotted into the job payload at enqueue.
    payload: dict[str, Any] = {
        "order_id": order["id"],
        "batch": batch,
        "profile": profile,
        **line.snapshot(),
    }
    job = enqueue(conn, JOB_KIND, payload)
    conn.execute("UPDATE line_switch_orders SET job_id=%s WHERE id=%s", (job["id"], order["id"]))

    return {
        "order_id": order["id"],
        "job_id": job["id"],
        "action": action,
        "decision": reason,
        "rationale": rationale,
        "version": chosen_version,
        "cutoffs": {"empty": line.empty_cutoff, "loaded": line.loaded_cutoff},
        "wrong_release": report.wrong_release,
        "wrong_block": report.wrong_block,
        "job_status": job["status"],
        "pinned_payload": payload,
    }


# --------------------------------------------------------------------------- #
# Worker scoring (pinned version) + retry + detail
# --------------------------------------------------------------------------- #
def run_score_job(conn, payload: dict[str, Any]) -> dict[str, Any]:
    """Worker entry point: score both states with the payload-pinned line."""
    order_id = payload["order_id"]
    order = conn.execute(
        "SELECT id, batch, profile, version FROM line_switch_orders WHERE id=%s FOR UPDATE",
        (order_id,),
    ).fetchone()
    if order is None:
        raise DomainError(404, f"Line switch order {order_id} not found")

    # Deliberately build the line from the ENQUEUED snapshot, never from the
    # scoring_line_versions table: retries and later line edits keep this line.
    line = LineSet(
        version=payload["version"],
        profile=payload["profile"],
        empty_cutoff=float(payload["empty_cutoff"]),
        loaded_cutoff=float(payload["loaded_cutoff"]),
    )
    scorers = _reference_scorers(conn, line.profile)
    pads = _batch_pads(conn, payload["batch"])
    report = evaluate_line(line, pads, scorers)

    for score in report.scores:
        for state, residual, passed, cutoff in (
            ("empty", score.empty_residual, score.empty_pass, line.empty_cutoff),
            ("loaded", score.loaded_residual, score.loaded_pass, line.loaded_cutoff),
        ):
            conn.execute(
                "INSERT INTO line_switch_scores(order_id,pad,load_state,residual,cutoff,passed) "
                "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (order_id,pad,load_state) DO UPDATE "
                "SET residual=EXCLUDED.residual, cutoff=EXCLUDED.cutoff, passed=EXCLUDED.passed",
                (order_id, score.code, state, residual, cutoff, passed),
            )
        conn.execute(
            "INSERT INTO line_switch_pad_decisions(order_id,pad,master_label,"
            "empty_passed,loaded_passed,released,wrong_kind) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (order_id,pad) DO UPDATE SET "
            "master_label=EXCLUDED.master_label, empty_passed=EXCLUDED.empty_passed, "
            "loaded_passed=EXCLUDED.loaded_passed, released=EXCLUDED.released, "
            "wrong_kind=EXCLUDED.wrong_kind",
            (order_id, score.code, score.label, score.empty_pass, score.loaded_pass,
             score.released, score.wrong_kind),
        )

    conn.execute(
        "UPDATE line_switch_orders SET wrong_release=%s, wrong_block=%s, completed_at=now() "
        "WHERE id=%s",
        (report.wrong_release, report.wrong_block, order_id),
    )
    return {
        "order_id": order_id,
        "version": line.version,
        "cutoffs": {"empty": line.empty_cutoff, "loaded": line.loaded_cutoff},
        "n_positive": report.n_positive,
        "n_biased": report.n_biased,
        "wrong_release": report.wrong_release,
        "wrong_block": report.wrong_block,
        "wrong_release_pads": report.errors()["wrong_release_pads"],
        "wrong_block_pads": report.errors()["wrong_block_pads"],
        "released_pads": [s.code for s in report.scores if s.released],
    }


def retry_order(conn, order_id: int) -> dict[str, Any]:
    """Re-queue the order's scoring job with its original pinned payload."""
    order = conn.execute(
        "SELECT id, job_id, version FROM line_switch_orders WHERE id=%s", (order_id,)
    ).fetchone()
    if order is None:
        raise DomainError(404, f"Line switch order {order_id} not found")
    job = conn.execute(
        "SELECT id, kind, status, payload FROM jobs WHERE id=%s FOR UPDATE",
        (order["job_id"],),
    ).fetchone()
    if job is None:
        raise DomainError(409, "Order has no scoring job")
    if job["kind"] != JOB_KIND:
        raise DomainError(409, "Order job is not a pinned line-scoring job")
    # Reset the same job row; payload (the enqueued line snapshot) is untouched.
    conn.execute(
        "UPDATE jobs SET status='queued', error=NULL, result=NULL, completed_at=NULL "
        "WHERE id=%s", (job["id"],),
    )
    return {
        "order_id": order_id,
        "job_id": job["id"],
        "status": "queued",
        "pinned_version": job["payload"]["version"],
        "pinned_cutoffs": {
            "empty": job["payload"]["empty_cutoff"],
            "loaded": job["payload"]["loaded_cutoff"],
        },
    }


def order_detail(conn, order_id: int) -> dict[str, Any]:
    order = conn.execute(
        "SELECT * FROM line_switch_orders WHERE id=%s", (order_id,)
    ).fetchone()
    if order is None:
        raise DomainError(404, f"Line switch order {order_id} not found")
    job = conn.execute(
        "SELECT id,kind,status,result,error,created_at,completed_at FROM jobs WHERE id=%s",
        (order["job_id"],),
    ).fetchone()
    scores = conn.execute(
        "SELECT pad,load_state,residual,cutoff,passed FROM line_switch_scores "
        "WHERE order_id=%s ORDER BY pad, load_state", (order_id,),
    ).fetchall()
    decisions = conn.execute(
        "SELECT pad,master_label,empty_passed,loaded_passed,released,wrong_kind "
        "FROM line_switch_pad_decisions WHERE order_id=%s ORDER BY pad", (order_id,),
    ).fetchall()
    return {"order": order, "job": job, "scores": scores, "decisions": decisions}
