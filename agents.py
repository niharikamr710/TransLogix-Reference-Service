import logging
import re
from functools import lru_cache
from time import monotonic
from datetime import timedelta

from contracts import Finding, Report, Snapshot, Source, Triage, Vehicle

LOG = logging.getLogger("uvicorn.error")
COOLING = re.compile(
    r"overheat|(?:engine|motor).{0,30}(?:hot|heated|heating)|"
    r"(?:engine temperature).{0,25}high|(?:temperature indicator).{0,30}red|"
    r"coolant.{0,20}boil|engine garam", re.I
)
ELECTRICAL = re.compile(r"battery.{0,12}(?:dead|flat)|alternator|low battery voltage", re.I)
AMBIGUOUS = re.compile(r"\b(?:no|not|never|without|previously|fixed|resolved)\b", re.I)


@lru_cache(maxsize=1)
def encoder():
    import os
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(os.environ["EMBEDDING_MODEL_PATH"], local_files_only=True)


def vector(text, prefix):
    result = encoder().encode(f"{prefix}: {text}", normalize_embeddings=True)
    if result.shape != (384,):
        raise ValueError("Expected a 384-dimensional E5 embedding")
    return "[" + ",".join(map(str, result.tolist())) + "]"


def retrieve(db, tenant, report, profile, snapshot, kind, embedding, fault=None):
    rows = db.execute("""
        WITH eligible AS MATERIALIZED (
          SELECT * FROM sources WHERE tenant=%s AND data->>'kind'=%s
            AND data->>'platform'=%s
            AND (data->>'hub' IS NULL OR data->>'hub'=%s)
            AND (data->>'cargo' IS NULL OR data->>'cargo'=%s)
            AND (data->>'vehicle_id' IS NULL OR data->>'vehicle_id'=%s)
            AND (data->>'observed' IS NULL OR (data->>'observed')::timestamptz <= %s)
            AND (%s::text IS NULL OR data->>'fault'=%s)
        ), dense AS (
          SELECT id, row_number() OVER (ORDER BY embedding <=> %s::vector,id) AS rank
          FROM eligible WHERE embedding <=> %s::vector <= 0.20
          ORDER BY rank LIMIT 20
        ), lexical AS (
          SELECT id, row_number() OVER (
            ORDER BY ts_rank_cd(lex, plainto_tsquery('simple',%s)) DESC,id
          ) AS rank FROM eligible WHERE lex @@ plainto_tsquery('simple',%s)
          ORDER BY rank LIMIT 20
        )
        SELECT e.data FROM eligible e JOIN (
          SELECT coalesce(d.id,l.id) AS id,
            coalesce(1.0/(60+d.rank),0)+coalesce(1.0/(60+l.rank),0) AS score
          FROM dense d FULL JOIN lexical l USING(id)
        ) ranked USING(id) ORDER BY ranked.score DESC,e.id LIMIT 5
    """, (tenant, kind, profile.platform, profile.hub, snapshot.cargo if snapshot else None,
          report.vehicle_id, report.occurred, fault, fault, embedding, embedding,
          report.text, report.text)).fetchall()
    return [Source.model_validate(row["data"]) for row in rows]


def resolve(report, history):
    cooling, electrical = COOLING.search(report.text), ELECTRICAL.search(report.text)
    if AMBIGUOUS.search(report.text) or (cooling and electrical):
        return "unknown", []
    if cooling or electrical:
        return ("cooling" if cooling else "electrical"), [f"report/{report.event_id}"]
    if len(history) >= 2 and len({source.fault for source in history}) == 1:
        return history[0].fault, [f"history/{source.id}" for source in history]
    return "unknown", []


def correlate(report, profile, snapshots):
    snapshot = snapshots[0] if snapshots else None
    findings, missing, actions = [], [], []
    if not snapshot or report.occurred - snapshot.captured > timedelta(minutes=15):
        return None, findings, ["fresh telemetry and trip context"], actions, False
    ref = f"telemetry/{report.vehicle_id}/{snapshot.captured.isoformat()}"
    historical = [row.coolant_c for row in snapshots[1:]
                  if row.trip_id == snapshot.trip_id and row.coolant_c is not None]
    hot = snapshot.coolant_c is not None and snapshot.coolant_c >= profile.coolant_limit
    if snapshot.coolant_c is None:
        missing.append("coolant reading")
    if hot:
        baseline = f" Prior same-trip mean {sum(historical)/len(historical):.1f} °C." if historical else ""
        findings.append(Finding(observation=(
            f"Coolant measured {snapshot.coolant_c} °C at or above the configured "
            f"{profile.coolant_limit} °C limit.{baseline}"
        ), refs=[ref, f"vehicle-policy/{report.vehicle_id}"] + [
            f"telemetry/{report.vehicle_id}/{row.captured.isoformat()}" for row in snapshots[1:]
            if row.trip_id == snapshot.trip_id and row.coolant_c is not None
        ]))
        actions.extend(["review_vehicle_grounding", "review_roadside_assistance"])
    if snapshot.cargo == "pharma":
        if None in (snapshot.cargo_c, snapshot.cargo_min_c, snapshot.cargo_max_c):
            missing.append("cargo temperature or shipment temperature bounds")
        elif not snapshot.cargo_min_c <= snapshot.cargo_c <= snapshot.cargo_max_c:
            findings.append(Finding(observation="Cargo temperature excursion observed.", refs=[ref]))
            actions.append("review_cargo_transfer")
    if snapshot.cargo == "ecommerce":
        if snapshot.eta is None or snapshot.deadline is None:
            missing.append("delivery ETA or deadline")
        elif snapshot.eta > snapshot.deadline:
            findings.append(Finding(observation="Estimated arrival exceeds delivery deadline.", refs=[ref]))
            actions.append("review_delivery_replan")
    return snapshot, findings, missing, actions, hot


def run(db, job):
    tenant = job["tenant"]
    trace = job["trace"]
    started = monotonic()
    report = Report.model_validate(job["data"])
    profile = Vehicle.model_validate(job["vehicle_context"])
    LOG.info("trace=%s stage=normalized", trace)
    snapshots = [Snapshot.model_validate(row["data"]) for row in db.execute("""
        SELECT data FROM telemetry WHERE tenant=%s AND vehicle=%s
          AND captured BETWEEN %s AND %s ORDER BY captured DESC LIMIT 32
    """, (tenant, report.vehicle_id, report.occurred - timedelta(hours=2), report.occurred)).fetchall()]
    embedding = vector(report.text, "query")
    history = retrieve(db, tenant, report, profile, snapshots[0] if snapshots else None,
                       "history", embedding)
    fault, refs = resolve(report, history)
    LOG.info("trace=%s stage=resolved elapsed_ms=%.0f", trace, (monotonic()-started)*1000)
    snapshot, findings, missing, actions, hot = correlate(report, profile, snapshots)
    LOG.info("trace=%s stage=correlated elapsed_ms=%.0f", trace, (monotonic()-started)*1000)
    if refs:
        findings.append(Finding(observation=f"Candidate symptom cluster: {fault}.", refs=refs))
    else:
        missing.append("unambiguous symptom cluster")
    manuals = []
    if fault != "unknown":
        manuals = retrieve(db, tenant, report, profile, snapshot, "manual", embedding, fault)
    if not manuals:
        missing.append("matching approved manual section")
    LOG.info("trace=%s stage=grounded elapsed_ms=%.0f", trace, (monotonic()-started)*1000)
    critical = hot or "review_cargo_transfer" in actions
    urgent = bool(actions) or fault == "cooling" or report.kind == "incident" or (
        snapshot is not None and snapshot.cargo == "pharma" and bool(missing)
    )
    return Triage(
        event_id=report.event_id, vehicle_id=report.vehicle_id, hub=profile.hub,
        cargo=snapshot.cargo if snapshot else None, fault=fault,
        confidence="corroborated" if fault == "cooling" and hot else "moderate" if refs else "low",
        priority="critical" if critical else "urgent" if urgent else "routine",
        findings=findings, related_records=[source.id for source in history],
        manual_sections=manuals, missing=missing, dispatch_alert=critical or urgent,
        maintenance_queue={"cooling": "cooling_inspection", "electrical": "electrical_inspection",
                           "unknown": "technician_triage"}[fault], approval_actions=actions,
    )
