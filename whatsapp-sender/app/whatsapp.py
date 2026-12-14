"""Cliente mínimo de la WhatsApp Cloud API (Graph API de Meta)."""
import uuid

import httpx

from .config import settings

# Errores temporales: conviene esperar y reintentar.
RETRYABLE_CODES = {1, 2, 4, 17, 80007, 130429, 131000, 131016, 131056, 133004}
# Errores que afectan a toda la campaña (token, cuenta, plantilla): hay que frenar.
FATAL_CODES = {0, 3, 10, 190, 200, 368, 131005, 131031, 131042, 131045, 132000, 132001,
               132005, 132007, 132012, 132015, 132016, 133010}

ERROR_HINTS = {
    131026: "El número no tiene WhatsApp o no puede recibir el mensaje",
    131047: "Pasaron más de 24 h desde la última respuesta del usuario",
    131049: "Meta no entregó el mensaje para cuidar la experiencia del usuario (límite de mensajes de marketing)",
    131050: "El usuario pidió no recibir mensajes de marketing",
    130472: "El número del usuario forma parte de un experimento de Meta",
    131021: "No podés enviarte mensajes a tu propio número",
    132001: "La plantilla no existe en ese idioma o no está aprobada",
    132000: "La cantidad de variables no coincide con la plantilla",
    131042: "Problema con el método de pago de la cuenta",
    131031: "La cuenta de WhatsApp Business está bloqueada",
    190: "El token de acceso es inválido o venció",
    130429: "Se superó el límite de velocidad de envío",
    131056: "Demasiados mensajes seguidos al mismo número",
}


class WhatsAppError(Exception):
    def __init__(self, message: str, code: int | None = None, http_status: int | None = None):
        self.code = code
        self.http_status = http_status
        hint = ERROR_HINTS.get(code or -1)
        full = f"[{code}] {message}" if code is not None else message
        if hint:
            full += f" — {hint}"
        super().__init__(full)

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE_CODES or (self.http_status or 0) >= 500

    @property
    def fatal(self) -> bool:
        return self.code in FATAL_CODES or self.http_status == 401


def _base_url() -> str:
    return f"https://graph.facebook.com/{settings.graph_api_version}"


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.access_token}"}


def _check(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code >= 400 or "error" in data:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        message = err.get("message") or response.text[:300] or "Error desconocido"
        details = (err.get("error_data") or {}).get("details")
        if details and details not in message:
            message = f"{message}: {details}"
        raise WhatsAppError(message, code=err.get("code"), http_status=response.status_code)
    return data


async def list_templates() -> list[dict]:
    """Plantillas aprobadas de la cuenta de WhatsApp Business."""
    if settings.demo_mode:
        return DEMO_TEMPLATES
    if not settings.waba_id:
        raise WhatsAppError("Falta configurar WHATSAPP_WABA_ID")
    url: str | None = f"{_base_url()}/{settings.waba_id}/message_templates"
    params: dict | None = {"fields": "name,language,status,category,components,parameter_format", "limit": 100}
    templates: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as client:
        while url:
            data = _check(await client.get(url, params=params, headers=_headers()))
            templates += [t for t in data.get("data", []) if t.get("status") == "APPROVED"]
            url = (data.get("paging") or {}).get("next")
            params = None
    return sorted(templates, key=lambda t: (t.get("name", ""), t.get("language", "")))


async def phone_info() -> dict:
    """Datos del número emisor: nombre verificado, calidad y límite de mensajes."""
    if settings.demo_mode:
        return {"display_phone_number": "+54 9 11 0000-0000 (demo)", "verified_name": "Modo demo",
                "quality_rating": "GREEN", "messaging_limit_tier": "TIER_250"}
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(
            f"{_base_url()}/{settings.phone_number_id}",
            params={"fields": "display_phone_number,verified_name,quality_rating,messaging_limit_tier"},
            headers=_headers(),
        )
        return _check(response)


async def send_template(client: httpx.AsyncClient, to: str, name: str, language: str,
                        components: list[dict]) -> str:
    """Envía un mensaje de plantilla y devuelve el id del mensaje (wamid)."""
    if settings.demo_mode:
        return f"demo.{uuid.uuid4().hex}"
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "template",
        "template": {"name": name, "language": {"code": language}, "components": components},
    }
    response = await client.post(f"{_base_url()}/{settings.phone_number_id}/messages",
                                 json=payload, headers=_headers())
    data = _check(response)
    messages = data.get("messages") or [{}]
    return messages[0].get("id", "")


DEMO_TEMPLATES: list[dict] = [
    {
        "name": "recordatorio_turno", "language": "es_AR", "status": "APPROVED", "category": "UTILITY",
        "parameter_format": "POSITIONAL",
        "components": [
            {"type": "HEADER", "format": "TEXT", "text": "Recordatorio de turno"},
            {"type": "BODY", "text": "Hola {{1}}, te recordamos tu turno del {{2}} a las {{3}}. ¡Te esperamos!"},
            {"type": "FOOTER", "text": "Respondé BAJA para no recibir más mensajes"},
        ],
    },
    {
        "name": "promo_mensual", "language": "es", "status": "APPROVED", "category": "MARKETING",
        "parameter_format": "NAMED",
        "components": [
            {"type": "HEADER", "format": "IMAGE"},
            {"type": "BODY", "text": "¡Hola {{nombre}}! Este mes tenés {{descuento}} de descuento."},
            {"type": "BUTTONS", "buttons": [
                {"type": "URL", "text": "Ver promo", "url": "https://ejemplo.com/promo/{{1}}"},
            ]},
        ],
    },
    {
        "name": "hello_world", "language": "en_US", "status": "APPROVED", "category": "UTILITY",
        "parameter_format": "POSITIONAL",
        "components": [
            {"type": "HEADER", "format": "TEXT", "text": "Hello World"},
            {"type": "BODY", "text": "Welcome and congratulations!! This message demonstrates your ability "
                                     "to send a WhatsApp message notification from the Cloud API."},
        ],
    },
]
