import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import settings

CSV = (
    "nombre;telefono;fecha;hora\n"
    "Ana;+54 9 11 1111-1111;15/12;10:00\n"
    "Beto;91122222222;16/12;11:00\n"
    "Duplicado;5491111111111;15/12;10:00\n"
    "SinFecha;5491133333333;;12:00\n"
    "Malo;123;15/12;10:00\n"
    "Baja;5491144444444;15/12;10:00\n"
).encode()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "access_token", "")
    monkeypatch.setattr(settings, "default_country_code", "54")
    monkeypatch.setattr(settings, "send_rate_per_second", 100.0)
    monkeypatch.setattr(settings, "app_password", "")
    monkeypatch.setattr(settings, "app_secret", "")
    monkeypatch.setattr(settings, "webhook_verify_token", "secreto")
    with TestClient(app_instance()) as c:
        yield c


def app_instance():
    from app.main import app
    return app


def _create_and_configure(client):
    db.add_optout("5491144444444", "test")
    r = client.post("/campaigns", data={"name": "Prueba"}, files={"file": ("lista.csv", CSV, "text/csv")},
                    follow_redirects=False)
    assert r.status_code == 303
    cid = int(r.headers["location"].split("/")[2])
    page = client.get(f"/campaigns/{cid}/configure?template=recordatorio_turno::es_AR")
    assert page.status_code == 200 and "Mensaje {{1}}" in page.text
    r = client.post(f"/campaigns/{cid}/configure", data={
        "template_key": "recordatorio_turno::es_AR", "phone_column": "telefono",
        "src__body:1": "nombre", "src__body:2": "fecha", "src__body:3": "hora",
    }, follow_redirects=False)
    assert r.status_code == 303
    return cid


def test_full_flow(client):
    cid = _create_and_configure(client)
    counts = db.campaign_counts(cid)
    assert counts["total"] == 6 and counts["pending"] == 2 and counts["skipped"] == 4
    errors = {c["data"]["nombre"]: c["error"] for c in db.all_contacts(cid)}
    assert "duplicado" in errors["Duplicado"]
    assert "Falta valor" in errors["SinFecha"]
    assert "corto" in errors["Malo"]
    assert "baja" in errors["Baja"]

    page = client.get(f"/campaigns/{cid}")
    assert "Hola Ana, te recordamos tu turno del 15/12 a las 10:00" in page.text

    # sin consentimiento no envía
    r = client.post(f"/campaigns/{cid}/send", data={}, follow_redirects=False)
    assert "err=" in r.headers["location"]

    client.post(f"/campaigns/{cid}/send", data={"consent": "1"})
    for _ in range(100):
        if db.get_status(cid) == "done":
            break
        time.sleep(0.05)
    assert db.get_status(cid) == "done"
    sent = [c for c in db.all_contacts(cid) if c["status"] == "sent"]
    assert len(sent) == 2

    # webhook: entregado, leído y fallido; y una respuesta "BAJA"
    wamid_ok, wamid_bad = sent[0]["wamid"], sent[1]["wamid"]
    payload = {"entry": [{"changes": [{"value": {
        "statuses": [
            {"id": wamid_ok, "status": "read"},
            {"id": wamid_ok, "status": "delivered"},  # llega tarde: no debe volver atrás
            {"id": wamid_bad, "status": "failed", "errors": [{"code": 131026, "title": "Message undeliverable"}]},
        ],
        "messages": [{"from": "5491199999999", "type": "text", "text": {"body": "  Baja! "}}],
    }}]}]}
    assert client.post("/webhook", json=payload).status_code == 200
    by_wamid = {c["wamid"]: c for c in db.all_contacts(cid)}
    assert by_wamid[wamid_ok]["status"] == "read"
    assert by_wamid[wamid_bad]["status"] == "failed" and "131026" in by_wamid[wamid_bad]["error"]
    assert "5491199999999" in db.optout_set()

    csv_out = client.get(f"/campaigns/{cid}/export.csv")
    assert csv_out.status_code == 200 and "Leído" in csv_out.content.decode("utf-8-sig")

    # reintentar fallidos
    client.post(f"/campaigns/{cid}/retry-failed")
    assert db.campaign_counts(cid)["pending"] == 1
    assert client.get("/").status_code == 200


def test_test_message(client):
    cid = _create_and_configure(client)
    r = client.post(f"/campaigns/{cid}/test", data={"phone": "11 5555 5555"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]


def test_webhook_verify_and_signature(client, monkeypatch):
    ok = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "secreto", "hub.challenge": "123"})
    assert ok.status_code == 200 and ok.text == "123"
    assert client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "1"}).status_code == 403

    monkeypatch.setattr(settings, "app_secret", "appsecret")
    body = json.dumps({"entry": []}).encode()
    assert client.post("/webhook", content=body, headers={"x-hub-signature-256": "sha256=mal"}).status_code == 403
    sig = "sha256=" + hmac.new(b"appsecret", body, hashlib.sha256).hexdigest()
    assert client.post("/webhook", content=body, headers={"x-hub-signature-256": sig}).status_code == 200


def test_basic_auth(client, monkeypatch):
    monkeypatch.setattr(settings, "app_password", "clave")
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("admin", "clave")).status_code == 200
    assert client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "secreto", "hub.challenge": "1"}).status_code == 200


def test_bad_csv(client):
    r = client.post("/campaigns", files={"file": ("x.csv", b"", "text/csv")}, follow_redirects=False)
    assert "err=" in r.headers["location"]
