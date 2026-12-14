from app.csv_import import parse_csv
from app.message_templates import build_components, get_slots, render_preview, resolve_values
from app.phones import guess_phone_column, normalize_phone
from app.whatsapp import DEMO_TEMPLATES


def test_normalize_phone():
    assert normalize_phone("+54 9 11 2345-6789", "54") == ("5491123456789", None)
    assert normalize_phone("0054 9 11 2345 6789", "54") == ("5491123456789", None)
    assert normalize_phone("9 11 2345 6789", "54") == ("5491123456789", None)
    assert normalize_phone("5491123456789", "54") == ("5491123456789", None)
    assert normalize_phone("5491123456789.0", "54") == ("5491123456789", None)
    assert normalize_phone("+1 (415) 555-0100", "54") == ("14155550100", None)
    # Argentina: se agrega el 9 y se sacan el 0 y el 15
    assert normalize_phone("11 2345 6789", "54") == ("5491123456789", None)
    assert normalize_phone("011 15 2345-6789", "54") == ("5491123456789", None)
    assert normalize_phone("0351 15 234-5678", "54") == ("5493512345678", None)
    assert normalize_phone("+54 11 2345 6789", "54") == ("5491123456789", None)
    assert normalize_phone("+54 9 2964 12-3456", "54") == ("5492964123456", None)
    assert normalize_phone("+34 612 345 678", "54") == ("34612345678", None)
    assert normalize_phone("", "54")[1]
    assert normalize_phone("123", "54")[1]
    assert normalize_phone("5.49112E+12", "54")[1]


def test_parse_csv_semicolon_latin1():
    data = "nombre;teléfono\nAna;+54 9 11 1111 1111\n;\nJosé;1122223333\n".encode("cp1252")
    columns, rows, delimiter = parse_csv(data)
    assert delimiter == ";"
    assert columns == ["nombre", "teléfono"]
    assert len(rows) == 2 and rows[1]["nombre"] == "José"
    assert guess_phone_column(columns) == "teléfono"


def test_named_template_components():
    tpl = next(t for t in DEMO_TEMPLATES if t["name"] == "promo_mensual")
    slots = get_slots(tpl)
    assert [s["id"] for s in slots] == ["header_media", "body:nombre", "body:descuento", "button:0:1"]
    mapping = {
        "header_media": {"type": "fixed", "value": "https://x.com/a.jpg"},
        "body:nombre": {"type": "column", "value": "nombre"},
        "body:descuento": {"type": "fixed", "value": "20%"},
        "button:0:1": {"type": "column", "value": "codigo"},
    }
    values, errors = resolve_values(slots, mapping, {"nombre": "Ana\nMaría", "codigo": "ABC"})
    assert not errors
    comps = build_components(tpl, slots, values)
    assert comps[0] == {"type": "header", "parameters": [{"type": "image", "image": {"link": "https://x.com/a.jpg"}}]}
    assert comps[1]["parameters"][0] == {"type": "text", "text": "Ana María", "parameter_name": "nombre"}
    assert comps[2] == {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": "ABC"}]}
    assert "¡Hola Ana María!" in render_preview(tpl, values)["body"]


def test_missing_value_is_error():
    tpl = DEMO_TEMPLATES[0]
    slots = get_slots(tpl)
    _, errors = resolve_values(slots, {"body:1": {"type": "column", "value": "nombre"}}, {"nombre": ""})
    assert len(errors) == 3
