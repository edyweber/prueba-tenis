"""Modo real contra una API de Meta simulada (httpx.MockTransport)."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import settings
from app.whatsapp import DEMO_TEMPLATES

CSV = "nombre,cel\nAna,5491111111111\nBeto,5491122222222\nCarla,5491133333333\n".encode()


@pytest.fixture()
def meta(tmp_path, monkeypatch):
    for k, v in {"database_path": str(tmp_path / "t.db"), "access_token": "TOKEN", "phone_number_id": "PNID",
                 "waba_id": "WABA", "demo_flag": False, "send_rate_per_second": 100.0, "app_password": "",
                 "default_country_code": "54"}.items():
        monkeypatch.setattr(settings, k, v)
    calls = []

    def handler(request: httpx.Request):
        assert request.headers["authorization"] == "Bearer TOKEN"
        if request.url.path.endswith("/WABA/message_templates"):
            return httpx.Response(200, json={"data": DEMO_TEMPLATES + [{"name": "x", "language": "es", "status": "REJECTED", "components": []}]})
        if request.url.path.endswith("/PNID/messages"):
            body = json.loads(request.content)
            calls.append(body)
            if body["to"] == "5491122222222":
                return httpx.Response(400, json={"error": {"code": 131026, "message": "Message Undeliverable"}})
            if body["to"] == "5491133333333" and meta_state["fatal"]:
                return httpx.Response(400, json={"error": {"code": 132001, "message": "Template name does not exist"}})
            return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(calls)}"}]})
        if request.url.path.endswith("/PNID"):
            return httpx.Response(200, json={"display_phone_number": "+54 11", "verified_name": "Mi negocio",
                                             "quality_rating": "GREEN", "messaging_limit_tier": "TIER_1K"})
        return httpx.Response(404, json={"error": {"code": 100, "message": "no"}})

    meta_state = {"fatal": False}
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler), **kw))
    from app.main import _phone_cache, app
    _phone_cache["at"] = 0.0
    with TestClient(app) as client:
        yield client, calls, meta_state


def _wait(cid, status):
    for _ in range(100):
        if db.get_status(cid) == status:
            return
        time.sleep(0.05)
    raise AssertionError(db.get_status(cid))


def _setup(client):
    r = client.post("/campaigns", files={"file": ("l.csv", CSV, "text/csv")}, follow_redirects=False)
    cid = int(r.headers["location"].split("/")[2])
    page = client.get(f"/campaigns/{cid}/configure")
    assert "recordatorio_turno" in page.text and ">x (" not in page.text  # solo aprobadas
    client.post(f"/campaigns/{cid}/configure", data={
        "template_key": "recordatorio_turno::es_AR", "phone_column": "cel",
        "src__body:1": "nombre", "src__body:2": "__fixed__", "fixed__body:2": "20/12",
        "src__body:3": "__fixed__", "fixed__body:3": "9 hs"})
    return cid


def test_payload_and_per_contact_failure(meta):
    client, calls, _ = meta
    assert "Mi negocio" in client.get("/").text
    cid = _setup(client)
    client.post(f"/campaigns/{cid}/send", data={"consent": "1"})
    _wait(cid, "done")
    assert calls[0] == {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": "5491111111111", "type": "template",
        "template": {"name": "recordatorio_turno", "language": {"code": "es_AR"}, "components": [
            {"type": "body", "parameters": [{"type": "text", "text": "Ana"}, {"type": "text", "text": "20/12"},
                                            {"type": "text", "text": "9 hs"}]}]},
    }
    status = {c["phone"]: (c["status"], c["error"]) for c in db.all_contacts(cid)}
    assert status["5491111111111"][0] == "sent"
    assert status["5491122222222"][0] == "failed" and "no tiene WhatsApp" in status["5491122222222"][1]
    assert status["5491133333333"][0] == "sent"


def test_fatal_error_pauses_campaign(meta):
    client, calls, state = meta
    state["fatal"] = True
    cid = _setup(client)
    client.post(f"/campaigns/{cid}/send", data={"consent": "1"})
    _wait(cid, "paused")
    camp = db.get_campaign(cid)
    assert "132001" in camp["last_error"]
    assert db.campaign_counts(cid)["pending"] == 1  # Carla queda pendiente para reanudar
