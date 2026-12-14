"""Preparación de contactos y envío en segundo plano con control de velocidad."""
import asyncio
import logging

import httpx

from . import db
from .config import settings
from .message_templates import build_components, get_slots, resolve_values
from .phones import normalize_phone
from .whatsapp import WhatsAppError, send_template

log = logging.getLogger("whatsapp_sender")

MAX_RETRIES = 3
_running: dict[int, asyncio.Task] = {}


def prepare_contacts(campaign: dict) -> dict:
    """Valida teléfonos y variables de cada fila. Marca como 'skipped' las que no se pueden enviar."""
    template = campaign["template"]
    slots = get_slots(template)
    optouts = db.optout_set()
    seen: set[str] = set()
    updates = []
    for contact in db.all_contacts(campaign["id"]):
        if contact["status"] in ("sent", "delivered", "read"):
            seen.add(contact["phone"])
            continue  # nunca re-preparar lo que ya se envió
        phone, error = normalize_phone(contact["data"].get(campaign["phone_column"], ""), settings.default_country_code)
        if not error and phone in seen:
            error = "Número duplicado en el archivo"
        if not error and phone in optouts:
            error = "El número pidió la baja"
        if not error:
            _, var_errors = resolve_values(slots, campaign["mapping"], contact["data"])
            if var_errors:
                error = "; ".join(var_errors)
        if phone and not error:
            seen.add(phone)
        updates.append((phone, "skipped" if error else "pending", error, contact["id"]))
    db.save_prepared_contacts(updates)
    return db.campaign_counts(campaign["id"])


def is_running(campaign_id: int) -> bool:
    task = _running.get(campaign_id)
    return task is not None and not task.done()


def start_campaign(campaign_id: int) -> bool:
    if is_running(campaign_id):
        return False
    db.update_campaign(campaign_id, status="sending", last_error=None, started_at=db.now(), finished_at=None)
    _running[campaign_id] = asyncio.create_task(_run(campaign_id))
    return True


def pause_campaign(campaign_id: int) -> None:
    db.update_campaign(campaign_id, status="paused")


async def _send_with_retries(client, phone, template, components) -> str:
    delay = 2.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            return await send_template(client, phone, template["name"], template["language"], components)
        except WhatsAppError as exc:
            if not exc.retryable or attempt == MAX_RETRIES:
                raise
        except httpx.HTTPError as exc:
            if attempt == MAX_RETRIES:
                raise WhatsAppError(f"Error de red: {exc}") from exc
        await asyncio.sleep(delay)
        delay *= 2
    raise WhatsAppError("No se pudo enviar")


async def send_one(client: httpx.AsyncClient, template: dict, mapping: dict, data: dict, phone: str) -> str:
    slots = get_slots(template)
    values, errors = resolve_values(slots, mapping, data)
    if errors:
        raise WhatsAppError("; ".join(errors))
    components = build_components(template, slots, values)
    return await _send_with_retries(client, phone, template, components)


async def _run(campaign_id: int) -> None:
    campaign = db.get_campaign(campaign_id)
    template, mapping = campaign["template"], campaign["mapping"]
    interval = 1.0 / settings.send_rate_per_second
    loop = asyncio.get_running_loop()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            while True:
                batch = db.pending_contacts(campaign_id, limit=50)
                if not batch:
                    db.update_campaign(campaign_id, status="done", finished_at=db.now())
                    return
                for contact in batch:
                    if db.get_status(campaign_id) != "sending":
                        return  # pausada o borrada
                    started = loop.time()
                    try:
                        wamid = await send_one(client, template, mapping, contact["data"], contact["phone"])
                        db.mark_sent(contact["id"], wamid)
                    except WhatsAppError as exc:
                        if exc.fatal:
                            db.update_campaign(campaign_id, status="paused",
                                               last_error=f"Envío pausado por un error general: {exc}")
                            return
                        db.mark_failed(contact["id"], str(exc))
                    wait = interval - (loop.time() - started)
                    if wait > 0:
                        await asyncio.sleep(wait)
    except Exception as exc:  # noqa: BLE001 — nunca dejar la campaña "colgada" en sending
        log.exception("Error inesperado enviando la campaña %s", campaign_id)
        db.update_campaign(campaign_id, status="paused", last_error=f"Error inesperado: {exc}")
    finally:
        _running.pop(campaign_id, None)
