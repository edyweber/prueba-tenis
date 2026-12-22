"use strict";

const $ = (id) => document.getElementById(id);
const body = document.body;

let state = { status: "idle", track: null, position: null, duration: null, sent_at: 0, searching: false };
let shownKey = null;
let bgFront = $("bg");
let bgBack = $("bg2");

function fmt(sec) {
  if (sec == null || !isFinite(sec) || sec < 0) return "0:00";
  const s = Math.floor(sec);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function ago(ts) {
  const d = Date.now() / 1000 - ts;
  if (d < 90) return "recién";
  if (d < 3600) return `hace ${Math.round(d / 60)} min`;
  if (d < 86400) return `hace ${Math.round(d / 3600)} h`;
  return new Date(ts * 1000).toLocaleDateString("es", { day: "numeric", month: "short" });
}

// Para leer de lejos: sacar agregados como "(2007 Remaster)" o "- Remastered".
function tidy(s) {
  return (s || "")
    .replace(/\s*[([][^)\]]*(remaster|deluxe|edition|edición|version|versión|mono|stereo)[^)\]]*[)\]]/gi, "")
    .replace(/\s+-\s+[^-]*remaster[^-]*$/i, "")
    .trim();
}

function preload(url) {
  return new Promise((resolve) => {
    if (!url) return resolve(false);
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(false);
    img.src = url;
  });
}

async function showTrack(t) {
  if (!t) return;
  const changed = t.key !== shownKey;
  if (changed) {
    shownKey = t.key;
    const ok = await preload(t.cover_url);
    if (shownKey !== t.key) return; // llegó otro tema mientras cargaba
    body.classList.toggle("no-art", !ok);
    if (ok) {
      $("art").src = t.cover_url;
      bgBack.style.backgroundImage = `url("${t.cover_url}")`;
      bgBack.classList.add("on");
      bgFront.classList.remove("on");
      [bgFront, bgBack] = [bgBack, bgFront];
    }
  }
  $("title").textContent = tidy(t.title);
  $("artist").textContent = t.artist || "";
  $("album").textContent = [tidy(t.album), t.year].filter(Boolean).join(" · ");
}

function render() {
  const s = state;
  // Sin tema todavía (o en reposo): reloj + últimos temas.
  body.classList.toggle("idle", s.status === "idle" || !s.track);
  body.classList.toggle("playing", s.status === "playing");
  body.classList.toggle("searching", !!s.searching);
  renderStatus();
  if (s.track && s.status !== "idle") showTrack(s.track);
  if (s.history) renderHistory(s.history);
}

// Texto del indicador de abajo: qué está haciendo y qué respondió Shazam.
function statusText(s) {
  const z = s.shazam || {};
  const recent = (secs) => z.ago != null && z.ago < secs;
  const missed = z.result === "miss" || z.result === "doubtful";
  if (z.retry_in > 0) {
    if (s.status === "playing" && z.source === "audd") return ["Identificado con AudD", ""];
    // Sin búsqueda en curso no se consulta a nadie: no mostrar respuestas
    // viejas de AudD como si estuviera preguntando.
    if (!s.searching) {
      return [s.status === "playing" ? "Identificado · Shazam bloqueado" : "En reposo · Shazam bloqueado", ""];
    }
    const fb = {
      asking: " · preguntando a AudD",
      miss: " · AudD no lo reconoce",
      match: " · AudD lo reconoció",
      off: " · AudD no disponible",
    }[z.fallback] || "";
    return [`Shazam bloqueado${fb}`, "warn"];
  }
  if (z.result === "error" && recent(30)) return ["Sin conexión con Shazam", "error"];
  if (s.searching) {
    if (z.result === "doubtful" && recent(5)) return ["Coincidencia dudosa descartada", "warn"];
    if (missed && z.misses > 0) return [`Shazam no lo reconoce · intento ${z.attempts}`, "warn"];
    return [s.status === "playing" ? "Escuchando cambio de tema" : "Escuchando", ""];
  }
  if (s.status === "playing") {
    // Las verificaciones periódicas a veces fallan en pasajes suaves: avisar
    // solo si fallan varias seguidas.
    if (missed && z.misses >= 2) return ["Identificado · Shazam no lo vuelve a reconocer", "warn"];
    return ["Identificado", ""];
  }
  if (z.in_sound && missed && recent(90)) return ["Shazam no reconoce lo que suena", "warn"];
  return ["En reposo", ""];
}

// Lo que oye el detector local (YAMNet): alterna con el estado cada 4 s.
function hearText(s) {
  const h = (s.shazam || {}).hear;
  if (!h) return null;
  const pct = h.score != null ? ` · ${Math.round(h.score * 100)}%` : "";
  return [`Oigo: ${h.text}${h.music ? pct : ""}`, ""];
}

function renderStatus() {
  let [txt, tone] = statusText(state);
  const hear = hearText(state);
  if (hear && Math.floor(Date.now() / 4000) % 2 === 1) [txt, tone] = hear;
  const el = $("status");
  if ($("status-text").textContent !== txt) $("status-text").textContent = txt;
  el.classList.toggle("warn", tone === "warn");
  el.classList.toggle("error", tone === "error");
}

function renderHistory(items) {
  const ol = $("recent-list");
  ol.innerHTML = "";
  for (const t of items.slice(0, 2)) { // 2: con letra grande no entran más
    const li = document.createElement("li");
    const img = document.createElement("img");
    if (t.cover_url) img.src = t.cover_url;
    const txt = document.createElement("span");
    const b = document.createElement("b");
    b.textContent = tidy(t.title);
    txt.append(b, ` — ${t.artist}`);
    const when = document.createElement("span");
    when.className = "when";
    when.textContent = ago(t.ts);
    li.append(img, txt, when);
    ol.append(li);
  }
  $("recent").hidden = items.length === 0;
}

// Barra de progreso interpolada localmente (no depende de eventos).
function tickProgress() {
  const s = state;
  const dur = s.duration;
  const show = s.status === "playing" && s.position != null && dur;
  $("progress").hidden = !show;
  if (show) {
    const pos = Math.min(dur, s.position + (Date.now() / 1000 - s.sent_at));
    $("bar-fill").style.width = `${(100 * pos) / dur}%`;
    $("t-pos").textContent = fmt(pos);
    $("t-dur").textContent = fmt(dur);
  }
}

function tickClock() {
  const now = new Date();
  $("clock").textContent = now.toLocaleTimeString("es", { hour: "2-digit", minute: "2-digit" });
  const d = now.toLocaleDateString("es", { weekday: "long", day: "numeric", month: "long" });
  $("date").textContent = d.charAt(0).toUpperCase() + d.slice(1);
}

function setLevel(db) {
  // -70 dB → nada, -10 dB → lleno
  const v = Math.max(0, Math.min(1, (db + 70) / 60));
  const bars = document.querySelectorAll(".meter i");
  bars.forEach((el, i) => {
    const wobble = 0.75 + 0.25 * Math.sin(Date.now() / 90 + i * 1.7);
    el.style.height = `${Math.max(15, Math.min(100, v * 100 * wobble * (0.6 + 0.4 * ((i % 3) / 2))))}%`;
  });
}

function connect() {
  const es = new EventSource("/events");
  const apply = (e) => {
    const d = JSON.parse(e.data);
    state = { ...state, ...d };
    render();
  };
  for (const kind of ["state", "track", "searching", "gap", "idle"]) es.addEventListener(kind, apply);
  es.addEventListener("level", (e) => {
    const d = JSON.parse(e.data);
    setLevel(d.level_db);
    const changed = d.status !== state.status || d.searching !== state.searching;
    state.status = d.status;
    state.searching = d.searching;
    state.shazam = d.shazam;
    if (changed) render();
    else renderStatus(); // cuenta regresiva y respuestas de Shazam
  });
  es.onopen = () => ($("offline").hidden = true);
  es.onerror = () => ($("offline").hidden = false); // EventSource reconecta solo
}

// ---------- Fotos de reposo ----------
let photos = [];
let captions = [];
let photoIdx = -1;
let photoTimer = null;
// Cada foto va con su copia difuminada de fondo (para "contain").
let photoFront = [$("ph1"), $("phb1")];
let photoBack = [$("ph2"), $("phb2")];

async function nextPhoto() {
  if (!photos.length) return;
  photoIdx = (photoIdx + 1) % photos.length;
  const url = photos[photoIdx];
  const img = await preload(url);
  if (!img) return;
  // Pinturas: si la forma se parece a la de la pantalla, llenarla (recorta
  // un poco) en vez de dejar franjas arriba y abajo; si es muy distinta
  // (p.ej. un retrato vertical), se ve entera sobre el fondo difuminado.
  const r = img.naturalWidth / img.naturalHeight;
  const sr = window.innerWidth / window.innerHeight;
  photoBack[0].classList.toggle("fill", Math.max(r / sr, sr / r) < 1.35);
  for (const el of photoBack) { el.src = url; el.classList.add("on"); }
  for (const el of photoFront) el.classList.remove("on");
  [photoFront, photoBack] = [photoBack, photoFront];
  $("caption").textContent = captions[photoIdx] || "";
}

async function loadDisplay() {
  try {
    const d = await (await fetch("/api/display")).json();
    body.classList.toggle("no-recent", !d.show_recent);
    const changed = JSON.stringify(d.images) !== JSON.stringify(photos);
    photos = d.images;
    captions = d.captions || [];
    body.classList.toggle("has-photos", photos.length > 0);
    body.classList.toggle("fit-contain", d.fit === "contain");
    if (changed) {
      photoIdx = -1;
      clearInterval(photoTimer);
      if (photos.length) {
        nextPhoto();
        if (photos.length > 1) photoTimer = setInterval(nextPhoto, Math.max(5, d.slide_seconds) * 1000);
      }
    }
  } catch (e) {
    /* servicio reiniciando: se reintenta en la próxima vuelta */
  }
}

loadDisplay();
setInterval(loadDisplay, 5 * 60 * 1000); // ver fotos nuevas en la carpeta

tickClock();
setInterval(tickClock, 1000);
setInterval(renderStatus, 1000); // alternar estado / lo que oye
setInterval(tickProgress, 500);
connect();
