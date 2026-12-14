"""Normalización de números de teléfono al formato que pide WhatsApp (solo dígitos, con código de país)."""
import re

_NON_DIGITS = re.compile(r"\D+")


def normalize_phone(raw: str | None, default_country_code: str = "") -> tuple[str | None, str | None]:
    """Devuelve (numero_normalizado, error).

    - "+54 9 11 2345-6789"  -> "5491123456789"
    - "0054 9 11 2345 6789" -> "5491123456789"
    - "11 2345 6789" con default_country_code="54" -> "541123456789"
    """
    if raw is None:
        return None, "Teléfono vacío"
    text = str(raw).strip()
    if not text:
        return None, "Teléfono vacío"
    # Excel a veces exporta números como 5.49112345678E+12 o 5491123456789.0
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".")[0]
    if re.search(r"[eE]\+?\d+$", text) and re.fullmatch(r"[\d.,]+[eE]\+?\d+", text):
        return None, "Número en notación científica (formateá la columna como texto en Excel)"

    has_plus = text.startswith("+")
    digits = _NON_DIGITS.sub("", text)
    if not digits:
        return None, "El teléfono no tiene dígitos"

    if has_plus:
        international = True
    elif digits.startswith("00"):
        digits = digits[2:]
        international = True
    else:
        international = False

    cc = default_country_code
    if not international and cc and not digits.startswith(cc):
        digits = cc + digits.lstrip("0")

    if cc == "54" or (not cc and digits.startswith("54")):
        digits = _fix_argentina(digits)

    if len(digits) < 8:
        return None, "Número demasiado corto"
    if len(digits) > 15:
        return None, "Número demasiado largo (máx. 15 dígitos)"
    return digits, None


def _fix_argentina(digits: str) -> str:
    """WhatsApp usa para Argentina el formato 54 9 + área + número (sin el 0 ni el 15).

    - 54 11 2345 6789        -> 54 9 11 2345 6789
    - 54 11 15 2345 6789     -> 54 9 11 2345 6789
    - 54 351 15 234 5678     -> 54 9 351 234 5678
    """
    if not digits.startswith("54"):
        return digits
    national = digits[2:]
    if national.startswith("9") and len(national) == 11:
        return digits
    if national.startswith("0"):
        national = national[1:]
    if len(national) == 12:  # trae el "15" después del código de área (2, 3 o 4 dígitos)
        for area_len in (2, 3, 4):
            if national[area_len:area_len + 2] == "15":
                national = national[:area_len] + national[area_len + 2:]
                break
    if len(national) == 10:
        national = "9" + national
    return "54" + national


PHONE_COLUMN_HINTS = ("whatsapp", "wpp", "wapp", "celular", "telefono", "teléfono", "phone", "movil", "móvil", "cel", "tel", "numero", "número")


def guess_phone_column(columns: list[str]) -> str | None:
    lowered = [(c, c.lower()) for c in columns]
    for hint in PHONE_COLUMN_HINTS:
        for original, low in lowered:
            if hint in low:
                return original
    return columns[0] if columns else None
