import logging
import os
import time
from uuid import uuid4
from pathlib import Path

import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import FileResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from agents import encoder, run, vector
from contracts import Decision, Hub, Key, Report, Snapshot, Source, Triage, Vehicle

app = FastAPI(title="TransLogix Fleet Triage")
bearer = HTTPBearer()
log = logging.getLogger("uvicorn.error")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(Path(__file__).with_name("dashboard.html"))


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row,
                           connect_timeout=5, options="-c statement_timeout=5000")


def principal(auth: HTTPAuthorizationCredentials = Depends(bearer)):
    try:
        claims = jwt.decode(auth.credentials, os.environ["JWT_PUBLIC_KEY"].replace("\\n", "\n"),
                            algorithms=["RS256"], issuer=os.environ["JWT_ISSUER"],
                            audience=os.environ["JWT_AUDIENCE"],
                            options={"require": ["exp", "sub", "tenant", "role", "hubs"]})
        TypeAdapter(Key).validate_python(claims["tenant"])
        TypeAdapter(list[Hub]).validate_python(claims["hubs"], strict=True)
        if claims["role"] not in {"dispatcher", "technician", "manager", "admin"}:
            raise ValueError("role")
        return claims
    except (jwt.InvalidTokenError, ValueError, TypeError, ValidationError):
        raise HTTPException(401, "Invalid access token") from None


def authorize(user, roles, hub=None):
    if user["role"] not in roles or (hub and hub not in user["hubs"] and user["role"] != "admin"):
        raise HTTPException(403, "Access denied")


def document(model):
    return Jsonb(model.model_dump(mode="json"))


def vehicle(db, user, vehicle_id):
    row = db.execute("SELECT data FROM vehicles WHERE tenant=%s AND id=%s",
                     (user["tenant"], vehicle_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Vehicle unavailable")
    return Vehicle.model_validate(row["data"])


def job_for(db, user, event, lock=False):
    query = "SELECT * FROM jobs WHERE tenant=%s AND id=%s"
    row = db.execute(query + (" FOR UPDATE" if lock else ""), (user["tenant"], event)).fetchone()
    if row is None:
        raise HTTPException(404, "Event unavailable")
    authorize(user, {"dispatcher", "technician", "manager", "admin"}, row["vehicle_context"]["hub"])
    return row


@app.get("/health/live")
def live():
    return {"status": "live"}


@app.get("/health/ready")
def ready():
    try:
        for key in ("JWT_PUBLIC_KEY", "JWT_AUDIENCE", "JWT_ISSUER", "EMBEDDING_MODEL_PATH"):
            if not os.getenv(key):
                raise RuntimeError(key)
        with connect() as db:
            db.execute("SELECT 1 FROM jobs LIMIT 1")
    except (RuntimeError, KeyError, psycopg.Error):
        raise HTTPException(503, "Service unavailable") from None
    return {"status": "ready"}


@app.put("/vehicles/{vehicle_id}")
def put_vehicle(vehicle_id: Key, body: Vehicle, user=Depends(principal)):
    authorize(user, {"admin"})
    with connect() as db:
        db.execute("""INSERT INTO vehicles VALUES (%s,%s,%s)
                      ON CONFLICT (tenant,id) DO UPDATE SET data=excluded.data""",
                   (user["tenant"], vehicle_id, document(body)))
    return {"id": vehicle_id}


@app.post("/vehicles/{vehicle_id}/telemetry")
def put_snapshot(vehicle_id: Key, body: Snapshot, user=Depends(principal)):
    authorize(user, {"admin"})
    if (body.cargo_min_c is not None and body.cargo_max_c is not None
            and body.cargo_min_c > body.cargo_max_c):
        raise HTTPException(422, "Invalid cargo temperature bounds")
    with connect() as db:
        vehicle(db, user, vehicle_id)
        db.execute("INSERT INTO telemetry VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                   (user["tenant"], vehicle_id, body.captured, document(body)))
        row = db.execute("SELECT data FROM telemetry WHERE tenant=%s AND vehicle=%s AND captured=%s",
                         (user["tenant"], vehicle_id, body.captured)).fetchone()
        if Snapshot.model_validate(row["data"]) != body:
            raise HTTPException(409, "Timestamp already has a different snapshot")
    return {"captured": body.captured}


@app.post("/sources")
def index_source(body: Source, user=Depends(principal)):
    authorize(user, {"admin"})
    if body.kind == "manual" and (not body.section or not body.revision):
        raise HTTPException(422, "Manual requires a revision and section")
    if body.kind == "history" and body.observed is None:
        raise HTTPException(422, "History requires an observation timestamp")
    embedding = vector(body.text, "passage")
    with connect() as db:
        db.execute("INSERT INTO sources (tenant,id,data,embedding) VALUES (%s,%s,%s,%s::vector)"
                   " ON CONFLICT DO NOTHING", (user["tenant"], body.id, document(body), embedding))
        row = db.execute("SELECT data FROM sources WHERE tenant=%s AND id=%s",
                         (user["tenant"], body.id)).fetchone()
        if Source.model_validate(row["data"]) != body:
            raise HTTPException(409, "Source ID already has different content")
    return {"id": body.id}


@app.post("/events", status_code=202)
def submit(body: Report, user=Depends(principal)):
    with connect() as db:
        profile = vehicle(db, user, body.vehicle_id)
        authorize(user, {"dispatcher", "technician", "manager", "admin"}, profile.hub)
        db.execute("""INSERT INTO jobs (tenant,id,vehicle,data,vehicle_context,trace,submitted_by)
                      VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                   (user["tenant"], body.event_id, body.vehicle_id, document(body),
                    document(profile), uuid4(), user["sub"]))
        row = job_for(db, user, body.event_id)
        if Report.model_validate(row["data"]) != body:
            raise HTTPException(409, "Event ID already has a different payload")
    return {"id": body.event_id, "trace": row["trace"], "state": row["state"]}


@app.get("/events/{event}")
def status(event: Key, user=Depends(principal)):
    with connect() as db:
        row = job_for(db, user, event)
        decisions = db.execute("""SELECT data,decided FROM decisions
                                  WHERE tenant=%s AND event=%s ORDER BY decided""",
                               (user["tenant"], event)).fetchall()
    return {"state": row["state"], "trace": row["trace"], "result": row["result"],
            "decisions": decisions}


@app.get("/events")
def recent_events(user=Depends(principal)):
    authorize(user, {"dispatcher", "technician", "manager", "admin"})
    with connect() as db:
        return db.execute("""
            SELECT id, state, trace, result, vehicle, created,
                   vehicle_context->>'hub' AS hub
            FROM jobs WHERE tenant=%s AND (%s OR vehicle_context->>'hub'=ANY(%s))
            ORDER BY created DESC,id DESC LIMIT 100
        """, (user["tenant"], user["role"] == "admin", user["hubs"])).fetchall()


@app.put("/events/{event}/decision")
def decide(event: Key, body: Decision, user=Depends(principal)):
    authorize(user, {"manager", "admin"})
    with connect() as db:
        row = job_for(db, user, event, lock=True)
        if row["state"] != "complete" or body.action not in Triage.model_validate(
                row["result"]).approval_actions:
            raise HTTPException(409, "Action is unavailable")
        if row["submitted_by"] == user["sub"]:
            raise HTTPException(403, "A different operator must review this action")
        stored = db.execute("SELECT data FROM decisions WHERE tenant=%s AND event=%s AND action=%s",
                            (user["tenant"], event, body.action)).fetchone()
        if stored:
            if Decision.model_validate(stored["data"]) != body:
                raise HTTPException(409, "Action has already been decided")
        else:
            db.execute("INSERT INTO decisions (tenant,event,action,actor,data) VALUES (%s,%s,%s,%s,%s)",
                       (user["tenant"], event, body.action, user["sub"], document(body)))
    return body


def work_once(db):
    row = db.execute("""SELECT * FROM jobs WHERE state='queued' AND available<=now()
                        ORDER BY available,created LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
    if row is None:
        return False
    started = time.monotonic()
    try:
        with db.transaction():
            result = run(db, row)
            db.execute("UPDATE jobs SET state='complete',result=%s WHERE tenant=%s AND id=%s",
                       (document(result), row["tenant"], row["id"]))
        log.info("trace=%s state=complete elapsed_ms=%.0f embedding_calls=1 generation_tokens=0",
                 row["trace"], (time.monotonic()-started)*1000)
    except Exception as exc:
        attempts = row["attempts"] + 1
        state = "failed" if attempts >= 3 else "queued"
        log.warning("trace=%s state=%s attempt=%s error_type=%s",
                    row["trace"], state, attempts, type(exc).__name__)
        db.execute("""UPDATE jobs SET state=%s,attempts=%s,available=now()+%s*interval '1 second'
                      WHERE tenant=%s AND id=%s""",
                   (state, attempts, 2**attempts, row["tenant"], row["id"]))
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    encoder()
    while True:
        try:
            with connect() as connection:
                worked = work_once(connection)
        except psycopg.Error as exc:
            log.warning("worker_database_error=%s", type(exc).__name__)
            time.sleep(2)
            continue
        if not worked:
            time.sleep(0.5)
