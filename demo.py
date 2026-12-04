"""Generate local demo credentials and send a synthetic report through the API."""
import argparse
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = Path(".demo-key.pem")
ISSUER = "translogix-local-demo"
AUDIENCE = "translogix-fleet"


def init():
    if KEY.exists() or Path(".env").exists():
        raise SystemExit("Demo initialization requires a folder without .env or .demo-key.pem.")
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    raw = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode().strip().replace("\n", "\\n")
    password = secrets.token_hex(24)
    KEY.write_bytes(raw)
    Path(".env").write_text(
        f"POSTGRES_PASSWORD={password}\nDATABASE_URL=postgresql://fleet:{password}@db:5432/fleet\n"
        f"JWT_ISSUER={ISSUER}\nJWT_AUDIENCE={AUDIENCE}\nJWT_PUBLIC_KEY=\"{public}\"\n",
        encoding="utf-8",
    )


def token(role):
    return jwt.encode({
        "sub": "demo-" + role, "tenant": "local-demo", "role": role,
        "hubs": ["BLR", "MAA", "HYD", "BOM", "PNQ", "DEL"],
        "iss": ISSUER, "aud": AUDIENCE, "exp": datetime.now(timezone.utc) + timedelta(hours=2),
    }, KEY.read_bytes(), algorithm="RS256")


def seed():
    admin = token("admin")
    dispatcher = token("dispatcher")
    now = datetime.now(timezone.utc).isoformat()

    def send(method, path, data, bearer=admin):
        request = Request("http://localhost:8080" + path, method=method,
                          data=json.dumps(data).encode(),
                          headers={"Authorization": "Bearer " + bearer,
                                   "Content-Type": "application/json"})
        with urlopen(request, timeout=180) as response:
            return json.load(response)

    send("PUT", "/vehicles/BLR-018", {"hub": "BLR", "platform": "demo", "coolant_limit": 110})
    send("POST", "/vehicles/BLR-018/telemetry", {
        "captured": now, "trip_id": "trip-demo", "route_id": "blr-demo", "cargo": "pharma",
        "coolant_c": 115, "cargo_c": 9, "cargo_min_c": 2, "cargo_max_c": 8,
    })
    result = send("POST", "/events", {
        "event_id": "demo-" + secrets.token_hex(4), "vehicle_id": "BLR-018",
        "occurred": now, "kind": "driver", "text": "Engine becomes hot after travelling 50 km",
    }, dispatcher)
    print("Queued event", result["id"])


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("command", choices=["init", "seed", "token"])
    command = args.parse_args().command
    if command == "init":
        init()
    elif command == "seed":
        seed()
    else:
        print(token("dispatcher"))
