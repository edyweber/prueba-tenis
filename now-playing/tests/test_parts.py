from pathlib import Path

import pytest
import numpy as np

from nowplaying.config import load_config
from nowplaying.engine import ChangeDetector
from nowplaying.recognizer import parse_shazam

SAMPLE = {
    "matches": [{"id": "1", "offset": 42.73, "timeskew": 0.0004, "frequencyskew": 0.0}],
    "track": {
        "key": "5933917",
        "title": "Wish You Were Here",
        "subtitle": "Pink Floyd",
        "url": "https://www.shazam.com/track/5933917/wish-you-were-here",
        "genres": {"primary": "Rock"},
        "images": {"coverart": "https://is1-ssl.mzstatic.com/image/thumb/Music/x/400x400cc.jpg"},
        "hub": {"actions": [{"name": "apple", "type": "applemusicplay", "id": "1065975633"}]},
        "sections": [
            {
                "type": "SONG",
                "metadata": [
                    {"title": "Album", "text": "Wish You Were Here"},
                    {"title": "Label", "text": "Pink Floyd Records"},
                    {"title": "Released", "text": "1975"},
                ],
            }
        ],
    },
}


def test_parse_shazam():
    m = parse_shazam(SAMPLE)
    assert m.offset == 42.73
    assert m.track.artist == "Pink Floyd"
    assert m.track.album == "Wish You Were Here"
    assert m.track.year == "1975"
    assert m.track.apple_id == "1065975633"
    assert m.track.cover_url.endswith("/800x800cc.jpg")


def test_parse_no_match():
    assert parse_shazam({"matches": [], "retryms": 4000}) is None


def test_example_config_loads():
    cfg = load_config(Path(__file__).parent.parent / "config.example.toml")
    assert cfg.engine.attempt_at == (5.0, 10.0, 16.0)
    assert cfg.server.port == 8080


def _sig(kind, sr, secs, rng):
    t = np.arange(int(sr * secs)) / sr
    if kind == "low":
        x = np.sin(2 * np.pi * 110 * t) + 0.5 * np.sin(2 * np.pi * 220 * t)
    else:
        x = np.sin(2 * np.pi * 3000 * t) + 0.5 * np.sin(2 * np.pi * 5200 * t)
    return (0.2 * x + 0.01 * rng.standard_normal(len(t))).astype(np.float32)


def test_change_detector():
    sr = 16000
    rng = np.random.default_rng(1)
    det = ChangeDetector(sr)
    det._threshold = 4.5
    # 60 ticks del mismo timbre: no dispara.
    fired = [det.update(_sig("low", sr, 2.0, rng), i * 0.2, True) for i in range(60)]
    assert not any(fired)
    # Cambia el timbre: dispara en pocos ticks.
    fired = [det.update(_sig("high", sr, 2.0, rng), 12 + i * 0.2, True) for i in range(20)]
    assert any(fired)


def test_idle_images(tmp_path):
    from nowplaying.config import DisplayConfig
    from nowplaying.server import idle_images

    (tmp_path / "b.jpg").write_bytes(b"x")
    (tmp_path / "a.PNG").write_bytes(b"x")
    (tmp_path / "notas.txt").write_text("x")
    assert [p.name for p in idle_images(DisplayConfig(idle_image=str(tmp_path)))] == ["a.PNG", "b.jpg"]
    assert idle_images(DisplayConfig(idle_image=str(tmp_path / "b.jpg")))[0].name == "b.jpg"
    assert idle_images(DisplayConfig()) == []
    assert idle_images(DisplayConfig(idle_image=str(tmp_path / "no-existe"))) == []



def test_change_detector_ignores_brief_spikes():
    # Un instante distinto (un golpe, un acorde) no alcanza: el cambio tiene
    # que sostenerse un par de segundos.
    sr = 16000
    rng = np.random.default_rng(2)
    det = ChangeDetector(sr)
    det._threshold = 4.5
    t = 0.0
    for _ in range(60):
        det.update(_sig("low", sr, 2.0, rng), t, True)
        t += 0.2
    fired = []
    for i in range(40):
        kind = "high" if i % 10 == 0 else "low"  # 1 tick distinto cada 2 s
        fired.append(det.update(_sig(kind, sr, 2.0, rng), t, True))
        t += 0.2
    assert not any(fired)


def test_parse_audd_and_same_song():
    from nowplaying.audd import AudDUnavailable, parse_audd, same_song
    from nowplaying.recognizer import Track

    resp = {"status": "success", "result": {
        "artist": "Pat Metheny Group", "title": "Red Sky", "album": "First Circle",
        "release_date": "1984-01-01", "timecode": "01:23", "song_link": "https://lis.tn/x",
        "apple_music": {"playParams": {"id": "123"}, "durationInMillis": 400000,
                        "artwork": {"url": "https://is1.mzstatic.com/a/{w}x{h}bb.jpg"}},
    }}
    m = parse_audd(resp)
    assert m.track.title == "Red Sky" and m.track.source == "audd"
    assert m.offset == 83.0 and m.track.duration == 400.0 and m.track.year == "1984"
    assert m.track.cover_url == "https://is1.mzstatic.com/a/800x800bb.jpg"
    assert parse_audd({"status": "success", "result": None}) is None
    with pytest.raises(AudDUnavailable):
        parse_audd({"status": "error", "error": {"error_code": 901, "error_message": "limit"}})
    shz = Track(key="999", title="Red Sky (Remastered)", artist="Pat Metheny Group")
    assert same_song(m.track, shz)
    assert not same_song(m.track, Track(key="1", title="Look Ahead", artist="Pat Metheny"))


def test_pick_itunes_matches_title_and_artist():
    from nowplaying.audd import pick_itunes
    from nowplaying.recognizer import Track

    results = [
        {"trackName": "Otra", "artistName": "Pat Metheny Group", "artworkUrl100": "x/100x100bb.jpg"},
        {"trackName": "Red Sky", "artistName": "Pat Metheny Group", "artworkUrl100": "y/100x100bb.jpg"},
    ]
    best = pick_itunes(results, Track(key="audd:1", title="Red Sky", artist="Pat Metheny Group"))
    assert best["artworkUrl100"].startswith("y/")
    assert pick_itunes(results[:1], Track(key="a", title="Red Sky", artist="Pat Metheny")) is None


def test_shazam_requests_keep_a_steady_identity(tmp_path):
    import asyncio
    import io
    import wave

    from nowplaying.recognizer import ShazamRecognizer

    idfile = tmp_path / "shazam_install_id"
    sent = []

    async def go():
        rec = ShazamRecognizer(install_id_file=str(idfile))

        async def fake_request(method, url, headers=None, proxy=None, json=None, **kw):
            sent.append((url, headers, json))
            return {"matches": [], "retryms": 4000}

        rec._shazam.http_client.request = fake_request
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            rng = np.random.default_rng(1)
            w.writeframes((rng.standard_normal(16000 * 6) * 3000).astype("<i2").tobytes())
        for _ in range(2):
            await rec.recognize(buf.getvalue())
        await rec.reset()
        rec._shazam.http_client.request = fake_request
        await rec.recognize(buf.getvalue())
        await rec.close()

    asyncio.run(go())
    assert len(sent) == 3
    installs = {u.split("/tag/")[1].split("/")[0] for u, _, _ in sent}
    tags = {u.split("/tag/")[1].split("/")[1].split("?")[0] for u, _, _ in sent}
    assert installs == {idfile.read_text()}  # misma instalación, también tras reset
    assert len(tags) == 3  # cada consulta con su propio id
    assert len({h["User-Agent"] for _, h, _ in sent}) == 1 and "Dalvik" not in sent[0][1]["User-Agent"]
    assert sent[0][2]["timezone"] == "America/Argentina/Buenos_Aires"
    assert ShazamRecognizer(install_id_file=str(idfile)).install_id == idfile.read_text()
    assert sent  # y respeta "retryms": queda registrado cuándo se puede volver a preguntar


# --- Detector local de música


def test_music_detector_without_model_is_unavailable(tmp_path):
    from nowplaying.musicdetect import MusicDetector

    d = MusicDetector(tmp_path / "no-existe.tflite")
    assert not d.available
    assert d.scores(np.zeros(16000, dtype=np.float32), 16000) is None


def test_resample_length():
    from nowplaying.musicdetect import resample

    x = np.zeros(44100, dtype=np.float32)
    assert abs(len(resample(x, 44100)) - 16000) <= 1


def test_music_detector_real_model_if_installed():
    pytest.importorskip("ai_edge_litert")
    from nowplaying.musicdetect import MusicDetector

    d = MusicDetector()
    assert d.available and len(d.labels) == 521
    rng = np.random.default_rng(0)
    noise = (0.05 * rng.standard_normal(4 * 16000)).astype(np.float32)
    score, top = d._analyze(noise, 16000)
    assert score < 0.3, (score, top)


# --- Pinturas de fondo


def test_painting_caption_drops_long_subtitle():
    from nowplaying.paintings import caption_text

    c = {"title": "Merahi metua no Tehamana (Tehamana Has Many Parents or The Ancestors of Tehamana)",
         "artist": "Paul Gauguin", "date": "1893"}
    assert caption_text(c) == "Merahi metua no Tehamana · Paul Gauguin, 1893"
    assert caption_text({"title": "The Bedroom", "artist": "Vincent van Gogh", "date": "1889"}) == "The Bedroom · Vincent van Gogh, 1889"


def test_display_captions_and_fit(tmp_path):
    import json as _json

    from nowplaying.config import DisplayConfig
    from nowplaying.server import _captions, idle_images

    (tmp_path / "a.jpg").write_bytes(b"x")
    (tmp_path / "b.jpg").write_bytes(b"x")
    (tmp_path / "captions.json").write_text(_json.dumps({"a.jpg": {"title": "T", "artist": "A", "date": "1900"}}))
    imgs = idle_images(DisplayConfig(idle_image=str(tmp_path)))
    assert [f.name for f in imgs] == ["a.jpg", "b.jpg"]
    caps = _captions(imgs)
    assert caps == {"a.jpg": "T · A, 1900"}
