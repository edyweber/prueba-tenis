"""Manejo de plantillas de WhatsApp: detectar variables, armar los parámetros y la vista previa."""
import re

VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
MEDIA_FORMATS = {"IMAGE": "imagen", "VIDEO": "video", "DOCUMENT": "documento"}


def _vars(text: str) -> list[str]:
    seen: list[str] = []
    for key in VAR_RE.findall(text or ""):
        if key not in seen:
            seen.append(key)
    return seen


def _ordered(keys: list[str]) -> list[str]:
    """Variables numeradas ({{1}}, {{2}}) en orden numérico; las con nombre, en el orden en que aparecen."""
    if keys and all(k.isdigit() for k in keys):
        return sorted(keys, key=int)
    return keys


def is_named(template: dict) -> bool:
    return str(template.get("parameter_format", "POSITIONAL")).upper() == "NAMED"


def get_slots(template: dict) -> list[dict]:
    """Lista de "huecos" a completar: variables del encabezado, cuerpo, botones URL y archivos de encabezado."""
    slots: list[dict] = []
    for comp in template.get("components", []):
        ctype = str(comp.get("type", "")).upper()
        if ctype == "HEADER":
            fmt = str(comp.get("format", "TEXT")).upper()
            if fmt == "TEXT":
                for key in _ordered(_vars(comp.get("text", ""))):
                    slots.append({"id": f"header:{key}", "kind": "header", "key": key,
                                  "label": f"Encabezado {{{{{key}}}}}"})
            elif fmt in MEDIA_FORMATS:
                slots.append({"id": "header_media", "kind": "header_media", "key": fmt.lower(),
                              "label": f"Encabezado: link público al {MEDIA_FORMATS[fmt]}"})
        elif ctype == "BODY":
            for key in _ordered(_vars(comp.get("text", ""))):
                slots.append({"id": f"body:{key}", "kind": "body", "key": key,
                              "label": f"Mensaje {{{{{key}}}}}"})
        elif ctype == "BUTTONS":
            for index, button in enumerate(comp.get("buttons", [])):
                if str(button.get("type", "")).upper() == "URL":
                    for key in _vars(button.get("url", "")):
                        slots.append({"id": f"button:{index}:{key}", "kind": "button", "key": key,
                                      "index": index,
                                      "label": f"Botón \"{button.get('text', index + 1)}\" (final de la URL)"})
    return slots


def clean_param(value: str) -> str:
    """WhatsApp rechaza parámetros con saltos de línea, tabs o más de 4 espacios seguidos."""
    value = re.sub(r"[\r\n\t]+", " ", value or "")
    value = re.sub(r" {4,}", "   ", value)
    return value.strip()


def resolve_values(slots: list[dict], mapping: dict, row: dict) -> tuple[dict[str, str], list[str]]:
    values: dict[str, str] = {}
    errors: list[str] = []
    for slot in slots:
        source = mapping.get(slot["id"]) or {}
        if source.get("type") == "column":
            value = row.get(source.get("value", ""), "")
        else:
            value = source.get("value", "")
        value = clean_param(value)
        if not value:
            errors.append(f"Falta valor para {slot['label']}")
        values[slot["id"]] = value
    return values, errors


def build_components(template: dict, slots: list[dict], values: dict[str, str]) -> list[dict]:
    named = is_named(template)

    def text_param(key: str, value: str) -> dict:
        param = {"type": "text", "text": value}
        if named:
            param["parameter_name"] = key
        return param

    components: list[dict] = []
    header_params = []
    body_params = []
    buttons: dict[int, list[dict]] = {}
    for slot in slots:
        value = values.get(slot["id"], "")
        if slot["kind"] == "header":
            header_params.append(text_param(slot["key"], value))
        elif slot["kind"] == "header_media":
            media = slot["key"]
            header_params.append({"type": media, media: {"link": value}})
        elif slot["kind"] == "body":
            body_params.append(text_param(slot["key"], value))
        elif slot["kind"] == "button":
            buttons.setdefault(slot["index"], []).append({"type": "text", "text": value})
    if header_params:
        components.append({"type": "header", "parameters": header_params})
    if body_params:
        components.append({"type": "body", "parameters": body_params})
    for index in sorted(buttons):
        components.append({"type": "button", "sub_type": "url", "index": str(index),
                           "parameters": buttons[index]})
    return components


def render_preview(template: dict, values: dict[str, str]) -> dict:
    """Texto final aproximado de cómo le llega el mensaje al usuario."""

    def fill(text: str, prefix: str) -> str:
        return VAR_RE.sub(lambda m: values.get(f"{prefix}:{m.group(1)}", m.group(0)), text or "")

    preview = {"header": "", "header_media": "", "body": "", "footer": "", "buttons": []}
    for comp in template.get("components", []):
        ctype = str(comp.get("type", "")).upper()
        if ctype == "HEADER":
            fmt = str(comp.get("format", "TEXT")).upper()
            if fmt == "TEXT":
                preview["header"] = fill(comp.get("text", ""), "header")
            elif fmt in MEDIA_FORMATS:
                preview["header_media"] = f"[{MEDIA_FORMATS[fmt]}] {values.get('header_media', '')}"
        elif ctype == "BODY":
            preview["body"] = fill(comp.get("text", ""), "body")
        elif ctype == "FOOTER":
            preview["footer"] = comp.get("text", "")
        elif ctype == "BUTTONS":
            for button in comp.get("buttons", []):
                preview["buttons"].append(button.get("text", ""))
    return preview


def template_key(template: dict) -> str:
    return f"{template.get('name')}::{template.get('language')}"
