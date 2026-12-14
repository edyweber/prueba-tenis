"""Plataforma web para enviar mensajes de WhatsApp (plantillas) a una lista de un CSV."""
import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import secrets
import time
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, sender
from .config import settings
from .csv_import import CsvError, parse_csv
from .message_templates import get_slots, render_preview, resolve_values, template_key
from .phones import guess_phone_column, normalize_phone
from .whatsapp import WhatsAppError, list_templates, phone_info

logging.basicConfig(level=logging.INFO)
WEB_DIR = Path(__file__).parent / "web"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Envíos de WhatsApp", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
templates = Jinja2Templates(directory=WEB_DIR / "templates")

STATUS_LABELS = {
    "draft": "Borrador", "ready": "Lista para enviar", "sending": "Enviando…", "paused": "Pausada", "done": "Terminada",
    "pending": "Pendiente", "skipped": "Descartado", "sent": "Enviado", "delivered": "Entregado",
    "read": "Leído", "failed": "Falló",
}
templates.env.globals.update(settings=settings, status_labels=STATUS_LABELS)


# ---------------------------------------------------------------- acceso

@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Si APP_PASSWORD está configurada, pide usuario y contraseña (excepto al webhook de Meta)."""
    if settings.app_password and not request.url.path.startswith(("/webhook", "/static", "/health")):
        header = request.headers.get("authorization", "")
        ok = False
        if header.lower().startswith("basic "):
            try:
                user, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                ok = secrets.compare_digest(user, settings.app_user) and secrets.compare_digest(password, settings.app_password)
            except (ValueError, UnicodeDecodeError):
                ok = False
        if not ok:
            return Response("Acceso restringido", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="WhatsApp", charset="UTF-8"'})
    return await call_next(request)


def redirect(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    if msg:
        url += f"{sep}msg={quote(msg)}"
        sep = "&"
    if err:
        url += f"{sep}err={quote(err)}"
    return RedirectResponse(url, status_code=303)


def get_campaign_or_404(campaign_id: int) -> dict:
    campaign = db.get_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaña no encontrada")
    return campaign


_phone_cache: dict = {"at": 0.0, "data": None, "error": None}


async def cached_phone_info() -> tuple[dict | None, str | None]:
    if time.monotonic() - _phone_cache["at"] > 300:
        try:
            _phone_cache.update(data=await phone_info(), error=None)
        except (WhatsAppError, httpx.HTTPError) as exc:
            _phone_cache.update(data=None, error=str(exc))
        _phone_cache["at"] = time.monotonic()
    return _phone_cache["data"], _phone_cache["error"]


def tier_limit(info: dict | None) -> int | None:
    tier = (info or {}).get("messaging_limit_tier", "")
    digits = "".join(ch for ch in tier if ch.isdigit())
    if "UNLIMITED" in tier.upper():
        return None
    if digits:
        return int(digits) * (1000 if tier.upper().endswith("K") else 1)
    return None


# ---------------------------------------------------------------- páginas

@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    info, info_error = await cached_phone_info()
    return templates.TemplateResponse(request, "index.html", {
        "campaigns": db.list_campaigns(), "phone": info, "phone_error": info_error,
        "optout_count": len(db.optout_set()),
    })


@app.post("/campaigns")
async def create_campaign(name: str = Form(""), file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return redirect("/", err="El archivo supera los 20 MB")
    try:
        columns, rows, delimiter = parse_csv(data)
    except CsvError as exc:
        return redirect("/", err=str(exc))
    name = name.strip() or (file.filename or "Campaña").rsplit(".", 1)[0]
    campaign_id = db.create_campaign(name, columns, rows, delimiter, guess_phone_column(columns))
    return redirect(f"/campaigns/{campaign_id}/configure", msg=f"Se cargaron {len(rows)} filas")


@app.get("/campaigns/{campaign_id}/configure", response_class=HTMLResponse)
async def configure_form(request: Request, campaign_id: int, template: str | None = None):
    campaign = get_campaign_or_404(campaign_id)
    if campaign["status"] in ("sending",):
        return redirect(f"/campaigns/{campaign_id}", err="Pausá el envío antes de cambiar la configuración")
    try:
        tpls = await list_templates()
        tpl_error = None
    except (WhatsAppError, httpx.HTTPError) as exc:
        tpls, tpl_error = [], str(exc)

    selected_key = template or (template_key(campaign["template"]) if campaign["template"] else None)
    selected = next((t for t in tpls if template_key(t) == selected_key), None)
    if selected is None and campaign["template"] and selected_key == template_key(campaign["template"]):
        selected = campaign["template"]
    slots = get_slots(selected) if selected else []

    # Propuesta automática: si una variable se llama igual que una columna, se usa esa columna.
    mapping = dict(campaign["mapping"]) if selected and campaign["template"] and template_key(campaign["template"]) == template_key(selected) else {}
    lower_cols = {c.lower(): c for c in campaign["columns"]}
    for slot in slots:
        if slot["id"] not in mapping and slot["key"].lower() in lower_cols:
            mapping[slot["id"]] = {"type": "column", "value": lower_cols[slot["key"].lower()]}

    sample = db.list_contacts(campaign_id, limit=3)
    return templates.TemplateResponse(request, "configure.html", {
        "campaign": campaign, "templates": tpls, "tpl_error": tpl_error, "selected": selected,
        "selected_key": selected_key, "slots": slots, "mapping": mapping, "sample": sample,
        "template_key": template_key,
    })


@app.post("/campaigns/{campaign_id}/configure")
async def configure_save(request: Request, campaign_id: int):
    campaign = get_campaign_or_404(campaign_id)
    if sender.is_running(campaign_id):
        return redirect(f"/campaigns/{campaign_id}", err="Pausá el envío antes de cambiar la configuración")
    form = await request.form()
    phone_column = str(form.get("phone_column", ""))
    key = str(form.get("template_key", ""))
    if phone_column not in campaign["columns"]:
        return redirect(f"/campaigns/{campaign_id}/configure", err="Elegí la columna del teléfono")
    try:
        tpls = await list_templates()
    except (WhatsAppError, httpx.HTTPError) as exc:
        return redirect(f"/campaigns/{campaign_id}/configure", err=f"No se pudieron leer las plantillas: {exc}")
    template = next((t for t in tpls if template_key(t) == key), None)
    if template is None:
        return redirect(f"/campaigns/{campaign_id}/configure", err="Elegí una plantilla aprobada")

    mapping = {}
    for slot in get_slots(template):
        source = str(form.get(f"src__{slot['id']}", "__fixed__"))
        if source == "__fixed__":
            mapping[slot["id"]] = {"type": "fixed", "value": str(form.get(f"fixed__{slot['id']}", ""))}
        else:
            mapping[slot["id"]] = {"type": "column", "value": source}

    db.update_campaign(campaign_id, phone_column=phone_column, template_json=json.dumps(template, ensure_ascii=False),
                       mapping_json=json.dumps(mapping, ensure_ascii=False), last_error=None)
    campaign = db.get_campaign(campaign_id)
    counts = sender.prepare_contacts(campaign)
    db.update_campaign(campaign_id, status="ready")
    return redirect(f"/campaigns/{campaign_id}",
                    msg=f"Listo: {counts['pending']} para enviar, {counts['skipped']} descartados")


@app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
async def campaign_detail(request: Request, campaign_id: int, status: str | None = None, page: int = 1):
    campaign = get_campaign_or_404(campaign_id)
    counts = db.campaign_counts(campaign_id)
    previews = []
    if campaign["template"]:
        slots = get_slots(campaign["template"])
        sample = db.list_contacts(campaign_id, "pending", limit=3) or [
            c for c in db.list_contacts(campaign_id, limit=50) if c["status"] != "skipped"][:3]
        for contact in sample:
            values, _ = resolve_values(slots, campaign["mapping"], contact["data"])
            previews.append({"phone": contact["phone"], "msg": render_preview(campaign["template"], values)})
    per_page = 100
    page = max(1, page)
    contacts = db.list_contacts(campaign_id, status or None, limit=per_page, offset=(page - 1) * per_page)
    info, _ = await cached_phone_info()
    return templates.TemplateResponse(request, "campaign.html", {
        "campaign": campaign, "counts": counts, "previews": previews, "contacts": contacts,
        "filter_status": status or "", "page": page, "per_page": per_page,
        "running": sender.is_running(campaign_id), "limit": tier_limit(info),
        "phone_column": campaign["phone_column"],
    })


@app.get("/campaigns/{campaign_id}/progress")
async def campaign_progress(campaign_id: int):
    campaign = get_campaign_or_404(campaign_id)
    return JSONResponse({"status": campaign["status"], "counts": db.campaign_counts(campaign_id),
                         "last_error": campaign["last_error"]})


@app.post("/campaigns/{campaign_id}/send")
async def campaign_send(campaign_id: int, consent: str = Form("")):
    campaign = get_campaign_or_404(campaign_id)
    if not campaign["template"]:
        return redirect(f"/campaigns/{campaign_id}/configure", err="Primero configurá la plantilla")
    if not consent:
        return redirect(f"/campaigns/{campaign_id}", err="Tenés que confirmar que los destinatarios aceptaron recibir mensajes")
    if not db.campaign_counts(campaign_id)["pending"]:
        return redirect(f"/campaigns/{campaign_id}", err="No hay contactos pendientes para enviar")
    if not sender.start_campaign(campaign_id):
        return redirect(f"/campaigns/{campaign_id}", err="La campaña ya se está enviando")
    return redirect(f"/campaigns/{campaign_id}", msg="Envío iniciado")


@app.post("/campaigns/{campaign_id}/pause")
async def campaign_pause(campaign_id: int):
    get_campaign_or_404(campaign_id)
    sender.pause_campaign(campaign_id)
    return redirect(f"/campaigns/{campaign_id}", msg="Envío pausado")


@app.post("/campaigns/{campaign_id}/retry-failed")
async def campaign_retry_failed(campaign_id: int):
    get_campaign_or_404(campaign_id)
    if sender.is_running(campaign_id):
        return redirect(f"/campaigns/{campaign_id}", err="Esperá a que termine o pausá el envío")
    n = db.retry_failed(campaign_id)
    if n:
        db.update_campaign(campaign_id, status="ready")
    return redirect(f"/campaigns/{campaign_id}", msg=f"{n} contactos volvieron a pendientes. Tocá «Enviar» para reintentar.")


@app.post("/campaigns/{campaign_id}/test")
async def campaign_test(campaign_id: int, phone: str = Form(...)):
    campaign = get_campaign_or_404(campaign_id)
    if not campaign["template"]:
        return redirect(f"/campaigns/{campaign_id}/configure", err="Primero configurá la plantilla")
    normalized, error = normalize_phone(phone, settings.default_country_code)
    if error:
        return redirect(f"/campaigns/{campaign_id}", err=f"Número de prueba inválido: {error}")
    sample = (db.list_contacts(campaign_id, "pending", limit=1) or db.list_contacts(campaign_id, limit=1))
    data = sample[0]["data"] if sample else {}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            wamid = await sender.send_one(client, campaign["template"], campaign["mapping"], data, normalized)
    except (WhatsAppError, httpx.HTTPError) as exc:
        return redirect(f"/campaigns/{campaign_id}", err=f"No se pudo enviar la prueba: {exc}")
    return redirect(f"/campaigns/{campaign_id}", msg=f"Mensaje de prueba enviado a {normalized} (id {wamid[:24]}…)")


@app.post("/campaigns/{campaign_id}/delete")
async def campaign_delete(campaign_id: int):
    get_campaign_or_404(campaign_id)
    sender.pause_campaign(campaign_id)
    db.delete_campaign(campaign_id)
    return redirect("/", msg="Campaña borrada")


@app.get("/campaigns/{campaign_id}/export.csv")
async def campaign_export(campaign_id: int):
    campaign = get_campaign_or_404(campaign_id)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=campaign["delimiter"] or ",")
    extra = ["telefono_normalizado", "estado", "detalle", "id_mensaje", "enviado_utc", "actualizado_utc"]
    writer.writerow(campaign["columns"] + extra)
    for c in db.all_contacts(campaign_id):
        writer.writerow([c["data"].get(col, "") for col in campaign["columns"]] +
                        [c["phone"] or "", STATUS_LABELS.get(c["status"], c["status"]), c["error"] or "",
                         c["wamid"] or "", c["sent_at"] or "", c["updated_at"] or ""])
    filename = f"resultado_campania_{campaign_id}.csv"
    return Response(("﻿" + out.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------------------------------------------------------- bajas

@app.get("/optouts", response_class=HTMLResponse)
async def optouts_page(request: Request):
    return templates.TemplateResponse(request, "optouts.html", {"optouts": db.list_optouts()})


@app.post("/optouts")
async def optouts_add(phones: str = Form("")):
    added, invalid = 0, []
    for raw in phones.replace(",", "\n").replace(";", "\n").splitlines():
        if not raw.strip():
            continue
        phone, error = normalize_phone(raw, settings.default_country_code)
        if error:
            invalid.append(raw.strip())
        else:
            db.add_optout(phone, "Cargado a mano")
            added += 1
    return redirect("/optouts", msg=f"{added} números agregados",
                    err=f"Números inválidos: {', '.join(invalid[:10])}" if invalid else None)


@app.post("/optouts/delete")
async def optouts_delete(phone: str = Form(...)):
    db.remove_optout(phone)
    return redirect("/optouts", msg=f"{phone} puede volver a recibir mensajes")


# ---------------------------------------------------------------- webhook de Meta

OPTOUT_WORDS = {"baja", "stop", "parar", "cancelar", "desuscribir", "desuscribirme", "no enviar", "no quiero",
                "no me escriban", "unsubscribe", "darme de baja", "dar de baja", "basta"}


def _normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join("".join(ch if ch.isalnum() or ch == " " else " " for ch in text).split())


@app.get("/webhook")
async def webhook_verify(request: Request):
    params = request.query_params
    if (params.get("hub.mode") == "subscribe" and settings.webhook_verify_token
            and secrets.compare_digest(params.get("hub.verify_token", ""), settings.webhook_verify_token)):
        return PlainTextResponse(params.get("hub.challenge", ""))
    raise HTTPException(403, "Token de verificación incorrecto")


@app.post("/webhook")
async def webhook_receive(request: Request):
    body = await request.body()
    if settings.app_secret:
        expected = "sha256=" + hmac.new(settings.app_secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request.headers.get("x-hub-signature-256", ""), expected):
            raise HTTPException(403, "Firma inválida")
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(400, "JSON inválido")

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for st in value.get("statuses", []):
                error = None
                if st.get("errors"):
                    e = st["errors"][0]
                    details = (e.get("error_data") or {}).get("details") or e.get("message") or ""
                    error = str(WhatsAppError(f"{e.get('title', 'Error')}. {details}".strip(), code=e.get("code")))
                db.apply_status_update(st.get("id", ""), st.get("status", ""), error)
            for msg in value.get("messages", []):
                text = ""
                if msg.get("type") == "text":
                    text = msg.get("text", {}).get("body", "")
                elif msg.get("type") == "button":
                    text = msg.get("button", {}).get("text", "")
                elif msg.get("type") == "interactive":
                    inter = msg.get("interactive", {})
                    text = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title", "")
                if _normalize_text(text) in OPTOUT_WORDS and msg.get("from"):
                    db.add_optout(msg["from"], f"Respondió «{text.strip()[:50]}»")
    return {"ok": True}
