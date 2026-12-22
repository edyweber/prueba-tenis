"""Baja pinturas famosas de dominio público para el fondo en reposo.

Fuentes (acceso abierto, sin clave):
  - The Metropolitan Museum of Art (Nueva York): obras destacadas.
  - Art Institute of Chicago: obras destacadas.

Guarda las imágenes en una carpeta y, al lado, `captions.json` con título,
autor y año de cada una (la pantalla lo muestra chiquito abajo).

    python -m nowplaying pinturas                 # ~/Pictures/pinturas, 80 obras
    python -m nowplaying pinturas --cantidad 150
"""

from __future__ import annotations

import io
import json
import logging
import random
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

UA = "now-playing-pinturas/1.0"
MAX_SIDE = 1920
CAPTIONS = "captions.json"

MET = "https://collectionapi.metmuseum.org/public/collection/v1"
MET_DEPARTMENTS = (11, 1)  # Pinturas europeas, Ala americana
AIC = "https://api.artic.edu/api/v1/artworks/search"


def _get(url: str, timeout: float = 30.0) -> bytes:
    headers = {"User-Agent": UA, "Accept": "application/json, image/*"}
    if "artic.edu" in url:
        headers["AIC-User-Agent"] = UA  # el museo de Chicago lo pide así
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _json(url: str) -> dict:
    return json.loads(_get(url))


def met_candidates(limit: int) -> list[dict]:
    ids: list[int] = []
    for dep in MET_DEPARTMENTS:
        q = urllib.parse.urlencode({"isHighlight": "true", "hasImages": "true", "departmentId": dep, "q": "painting", "limit": 200})
        try:
            ids += _json(f"{MET}.1/search?{q}").get("objectIDs") or []
        except Exception as e:  # noqa: BLE001
            log.warning("Met: no pude buscar (%s)", e)
    random.shuffle(ids)
    out = []
    for oid in ids:
        if len(out) >= limit:
            break
        try:
            o = _json(f"{MET}/objects/{oid}")
        except Exception:  # noqa: BLE001
            continue
        time.sleep(0.05)  # el Met pide no más de 80 pedidos por segundo
        if not o.get("isPublicDomain") or o.get("classification") != "Paintings":
            continue
        # Con Pillow se baja el original (varios MB) y se achica; sin Pillow,
        # la versión "web-large" (~600 px, se ve algo borrosa).
        url = (o.get("primaryImage") if _HAVE_PIL else None) or o.get("primaryImageSmall") or o.get("primaryImage")
        if not url:
            continue
        out.append({
            "id": f"met-{oid}",
            "url": url,
            "title": o.get("title") or "",
            "artist": o.get("artistDisplayName") or "",
            "date": o.get("objectDate") or "",
            "museum": "The Met",
        })
    return out


def aic_candidates(limit: int) -> list[dict]:
    query = {
        "query": {"bool": {"must": [
            {"term": {"is_public_domain": True}},
            {"term": {"is_boosted": True}},
            {"term": {"artwork_type_title.keyword": "Painting"}},
        ]}},
        "fields": ["id", "title", "artist_title", "date_display", "image_id"],
        "limit": 100,
    }
    url = f"{AIC}?params={urllib.parse.quote(json.dumps(query))}"
    try:
        data = _json(url).get("data") or []
    except Exception as e:  # noqa: BLE001
        log.warning("Chicago: no pude buscar (%s)", e)
        return []
    random.shuffle(data)
    out = []
    for a in data:
        if not a.get("image_id"):
            continue
        out.append({
            "id": f"aic-{a['id']}",
            "url": f"https://www.artic.edu/iiif/2/{a['image_id']}/full/1686,/0/default.jpg",
            "title": a.get("title") or "",
            "artist": a.get("artist_title") or "",
            "date": a.get("date_display") or "",
            "museum": "Art Institute of Chicago",
        })
        if len(out) >= limit:
            break
    return out


try:
    import PIL  # noqa: F401

    _HAVE_PIL = True
except ImportError:
    _HAVE_PIL = False


def _shrink(data: bytes) -> bytes:
    """Achica a MAX_SIDE si está Pillow (las del Met vienen enormes)."""
    try:
        from PIL import Image
    except ImportError:
        return data
    try:
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (MAX_SIDE, MAX_SIDE))  # decodifica JPEG ya reducido: rápido
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return data


def caption_text(c: dict) -> str:
    title = c.get("title") or ""
    if len(title) > 40:  # sacar subtítulos entre paréntesis para que entre el autor
        title = re.sub(r"\s*\([^)]*\)", "", title).strip() or title
    who = ", ".join(x for x in (c.get("artist"), c.get("date")) if x)
    return " · ".join(x for x in (title, who) if x)


def download(dest: str | Path, count: int = 80, echo=print) -> int:
    dest = Path(dest).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    cap_path = dest / CAPTIONS
    try:
        captions = json.loads(cap_path.read_text())
    except (OSError, ValueError):
        captions = {}
    have = {v.get("id") for v in captions.values()}

    echo("Buscando obras en el Met y en el Art Institute of Chicago...")
    aic = aic_candidates(count // 2 + 1)
    if not aic:
        echo("  (Chicago no respondió; bajo todas del Met)")
    echo("  Revisando las obras del Met (tarda uno o dos minutos)...")
    cands = aic + met_candidates(count - len(aic) + 20)
    random.shuffle(cands)
    added = 0
    for c in cands:
        if added >= count:
            break
        if c["id"] in have:
            continue
        name = re.sub(r"[^A-Za-z0-9]+", "-", f"{c['artist']}-{c['title']}").strip("-")[:60] or c["id"]
        fname = f"{c['id']}-{name}.jpg"
        try:
            data = _shrink(_get(c["url"], timeout=90))
        except Exception as e:  # noqa: BLE001
            echo(f"  (no pude bajar {c['id']}: {e})")
            continue
        if len(data) < 20_000:
            continue
        (dest / fname).write_bytes(data)
        captions[fname] = c
        cap_path.write_text(json.dumps(captions, ensure_ascii=False, indent=1))
        added += 1
        echo(f"  {added:3d}. {caption_text(c)}")
    echo(f"Listo: {added} obras nuevas en {dest} ({len(captions)} en total).")
    return added
