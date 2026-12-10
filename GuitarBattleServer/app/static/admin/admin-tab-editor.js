/* GuitarBattle admin: Guitar Pro-style song chart / tablature editor.
 *
 * Vanilla JS + SVG, no framework: the editor is a Bootstrap modal built at
 * runtime and loaded only when an administrator opens a song.
 *
 * The chart is the source of truth for tabs, techniques and scoring
 * (docs/SONG_CHART.md). The glyphs follow docs/TAB_NOTATION.md exactly, so a
 * technique looks the same here and in the game:
 *
 *   H / P   letter above the target note, 0.65x the fret digit height
 *   slide   diagonal line between the two note heads (short slash if open)
 *   dead    X instead of the fret number
 *   bend    arrow with the interval
 *
 * A dead note is never a scoring target: it stays in the tablature and in the
 * MIDI backing, but the game skips it (no miss, no combo break).
 */
(function () {
  "use strict";

  const API_BASE = "/api/v1";
  const TOKEN_KEY = "guitarbattle.admin.token";

  // Grid. Everything is expressed in quarter-note beats like the chart.
  const SNAP = 0.25;          // 16th-note editing grid
  const BASE_PX_PER_BEAT = 88;
  const STRING_GAP = 30;
  const LEFT = 58;
  const TOP = 54;
  const BOTTOM = 46;
  const NOTE_RADIUS = 11;
  const MIN_BEATS = 32;

  const TECHNIQUES = [
    { id: "none", label: "NONE", title: "Обычная нота" },
    { id: "hammer_on", label: "H", title: "Hammer-on (H над целевой нотой)" },
    { id: "pull_off", label: "P", title: "Pull-off (P над целевой нотой)" },
    { id: "slide_up", label: "SLIDE /", title: "Слайд вверх" },
    { id: "slide_down", label: "SLIDE \\", title: "Слайд вниз" },
    { id: "dead", label: "X", title: "Dead note: X, не участвует в скоринге" },
  ];

  const DURATIONS = [
    { value: 0.25, label: "1/16" },
    { value: 0.5, label: "1/8" },
    { value: 1, label: "1/4" },
    { value: 1.5, label: "1/4." },
    { value: 2, label: "1/2" },
    { value: 4, label: "1/1" },
  ];

  const STRING_NAMES = ["e", "B", "G", "D", "A", "E"];

  const state = {
    songId: null,
    songTitle: "",
    chart: null,
    revision: 0,
    songVersion: 0,
    readinessText: "",
    selectedId: null,
    dirty: false,
    busy: false,
    drag: null,
    zoom: 1,
    modal: null,
    elements: {},
  };

  function token() {
    return sessionStorage.getItem(TOKEN_KEY) || "";
  }

  function authHeaders(extra) {
    const headers = Object.assign({}, extra || {});
    if (token()) headers.Authorization = `Bearer ${token()}`;
    return headers;
  }

  function toast(message, kind) {
    if (window.FFAdmin && typeof window.FFAdmin.showToast === "function") {
      window.FFAdmin.showToast(message, kind);
    } else {
      console.log(message);
    }
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  async function api(path, options) {
    const response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: authHeaders(options && options.headers),
    });
    if (response.status === 401) {
      if (window.FFAdmin && typeof window.FFAdmin.handleUnauthorized === "function") {
        window.FFAdmin.handleUnauthorized();
      }
      throw new Error("Сессия истекла, войдите заново");
    }
    return response;
  }

  // -------------------------------------------------------------------------
  // Modal
  // -------------------------------------------------------------------------
  function buildModal() {
    const wrapper = document.createElement("div");
    wrapper.className = "modal fade";
    wrapper.id = "tabEditorModal";
    wrapper.tabIndex = -1;
    wrapper.setAttribute("aria-hidden", "true");
    wrapper.innerHTML = `
      <div class="modal-dialog modal-fullscreen">
        <div class="modal-content tab-editor">
          <div class="modal-header">
            <div>
              <h2 class="modal-title fs-5 mb-0">Редактор табов</h2>
              <div class="text-secondary small" id="tabEditorSubtitle"></div>
            </div>
            <div class="d-flex align-items-center gap-2 ms-auto">
              <span class="badge-soft" id="tabEditorRevision"></span>
              <button type="button" class="btn btn-close" data-bs-dismiss="modal" aria-label="Закрыть"></button>
            </div>
          </div>
          <div class="modal-body">
            <div id="tabEditorAlert" class="alert alert-danger" role="alert" hidden></div>

            <div id="tabEditorSeed" class="tab-editor-seed" hidden>
              <div>
                <div class="fw-semibold">У песни ещё нет чарта</div>
                <p class="small text-secondary mb-0">
                  Загрузите файл Guitar Pro — струны, лады и техники (H/P,
                  слайд, dead note, bend) перенесутся из него. Если есть только
                  MIDI, создайте базовый чарт из него: струны и лады
                  проставятся автоматически, ноты не потеряются.
                </p>
              </div>
              <div class="d-flex flex-wrap gap-2">
                <button type="button" class="btn btn-outline-light" id="tabEditorSeedGpButton">
                  <i class="bi bi-file-earmark-music me-1"></i>Из Guitar Pro
                </button>
                <button type="button" class="btn btn-warning" id="tabEditorSeedButton">
                  <i class="bi bi-magic me-1"></i>Создать из MIDI
                </button>
              </div>
            </div>

            <input type="file" id="tabEditorGpInput" accept=".gp3,.gp4,.gp5,.gp,.gp7"
                   class="d-none" aria-hidden="true">

            <div class="tab-editor-toolbar">
              <div class="tab-editor-group">
                <span class="tab-editor-label">Нота</span>
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorFretDown" title="Лад -1">−</button>
                <input type="number" min="0" max="36" step="1" class="form-control form-control-sm tab-editor-fret"
                       id="tabEditorFret" aria-label="Лад" value="0">
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorFretUp" title="Лад +1">+</button>
                <select class="form-select form-select-sm tab-editor-duration" id="tabEditorDuration" aria-label="Длительность"></select>
              </div>
              <div class="tab-editor-group">
                <span class="tab-editor-label">Техника</span>
                <div class="btn-group btn-group-sm" role="group" id="tabEditorTechniques"></div>
              </div>
              <div class="tab-editor-group">
                <span class="tab-editor-label">Струна</span>
                <select class="form-select form-select-sm tab-editor-string" id="tabEditorString" aria-label="Струна"></select>
              </div>
              <div class="tab-editor-group">
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorGpButton"
                        title="Заменить чарт файлом Guitar Pro">
                  <i class="bi bi-file-earmark-music me-1"></i>Guitar Pro
                </button>
                <button type="button" class="btn btn-outline-danger btn-sm" id="tabEditorDelete" title="Удалить ноту">
                  <i class="bi bi-trash3"></i>
                </button>
              </div>
              <div class="tab-editor-group ms-auto">
                <span class="small text-secondary" id="tabEditorStats"></span>
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorPreview"
                        title="Слушать Preview Song (если загружен)">
                  <i class="bi bi-play-fill"></i>
                </button>
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorZoomOut" title="Уменьшить">−</button>
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorZoomIn" title="Увеличить">+</button>
                <button type="button" class="btn btn-warning btn-sm" id="tabEditorSave">
                  <i class="bi bi-save me-1"></i>Сохранить
                </button>
              </div>
            </div>

            <div class="tab-editor-hint small text-secondary">
              Клик по строке — добавить ноту, перетаскивание ноты — сдвинуть по сетке
              1/16. Клик по ноте — выбрать. Dead note (X) звучит в бэкенге, но не
              участвует в скоринге. Звук здесь — Preview MP3 песни (если загружен);
              браузерного сэмплера банка гитары пока нет.
            </div>

            <div class="tab-editor-scroll" id="tabEditorScroll">
              <svg id="tabEditorSvg" xmlns="http://www.w3.org/2000/svg" role="img"
                   aria-label="Табулатура песни"></svg>
            </div>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(wrapper);

    const byId = (id) => wrapper.querySelector(`#${id}`);
    state.elements = {
      wrapper,
      subtitle: byId("tabEditorSubtitle"),
      revision: byId("tabEditorRevision"),
      alert: byId("tabEditorAlert"),
      seed: byId("tabEditorSeed"),
      seedButton: byId("tabEditorSeedButton"),
      seedGpButton: byId("tabEditorSeedGpButton"),
      gpInput: byId("tabEditorGpInput"),
      gpButton: byId("tabEditorGpButton"),
      fret: byId("tabEditorFret"),
      fretUp: byId("tabEditorFretUp"),
      fretDown: byId("tabEditorFretDown"),
      duration: byId("tabEditorDuration"),
      techniqueGroup: byId("tabEditorTechniques"),
      string: byId("tabEditorString"),
      deleteButton: byId("tabEditorDelete"),
      stats: byId("tabEditorStats"),
      preview: byId("tabEditorPreview"),
      zoomIn: byId("tabEditorZoomIn"),
      zoomOut: byId("tabEditorZoomOut"),
      save: byId("tabEditorSave"),
      scroll: byId("tabEditorScroll"),
      svg: byId("tabEditorSvg"),
    };

    state.elements.duration.innerHTML = DURATIONS.map(
      (item) => `<option value="${item.value}">${item.label}</option>`
    ).join("");
    state.elements.string.innerHTML = STRING_NAMES.map(
      (name, index) =>
        `<option value="${index}">${index + 1} (${name})</option>`
    ).join("");
    state.elements.techniqueGroup.innerHTML = TECHNIQUES.map(
      (technique) =>
        `<button type="button" class="btn btn-outline-light" data-technique="${technique.id}"
                 title="${escapeHtml(technique.title)}">${escapeHtml(technique.label)}</button>`
    ).join("");

    bindEvents();
    state.modal = new bootstrap.Modal(wrapper);
    return wrapper;
  }

  function ensureModal() {
    if (!state.elements.wrapper) buildModal();
    return state.elements;
  }

  function bindEvents() {
    const el = state.elements;

    el.seedButton.addEventListener("click", () => seedChart());
    el.seedGpButton.addEventListener("click", () => pickGuitarProFile());
    el.gpButton.addEventListener("click", () => pickGuitarProFile());
    el.gpInput.addEventListener("change", () => {
      const file = el.gpInput.files && el.gpInput.files[0];
      // Reset so picking the same file twice still fires "change".
      el.gpInput.value = "";
      if (file) importGuitarPro(file);
    });
    el.save.addEventListener("click", () => saveChart());
    el.fretUp.addEventListener("click", () => bumpFret(1));
    el.fretDown.addEventListener("click", () => bumpFret(-1));
    el.fret.addEventListener("change", () => setFret(Number(el.fret.value)));
    el.duration.addEventListener("change", () => {
      const note = selectedNote();
      if (!note) return;
      note.duration_beats = Number(el.duration.value) || 1;
      markDirty();
      render();
    });
    el.string.addEventListener("change", () => {
      const note = selectedNote();
      if (!note) return;
      note.string = Number(el.string.value) || 0;
      markDirty();
      render();
    });
    el.techniqueGroup.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-technique]");
      if (!button) return;
      applyTechnique(button.dataset.technique);
    });
    el.deleteButton.addEventListener("click", () => deleteSelected());
    el.zoomIn.addEventListener("click", () => setZoom(1.2));
    el.zoomOut.addEventListener("click", () => setZoom(1 / 1.2));
    el.preview.addEventListener("click", () => togglePreview());

    el.svg.addEventListener("pointerdown", onPointerDown);
    el.svg.addEventListener("pointermove", onPointerMove);
    el.svg.addEventListener("pointerup", onPointerUp);
    el.svg.addEventListener("pointercancel", onPointerUp);

    el.wrapper.addEventListener("hidden.bs.modal", () => {
      stopPreview();
      if (state.dirty) {
        // The chart stays loaded in memory; a reopen re-fetches the saved
        // revision, so an accidental close never silently keeps edits.
        state.chart = null;
      }
    });
  }

  // -------------------------------------------------------------------------
  // Chart access
  // -------------------------------------------------------------------------
  function noteById(id) {
    if (!state.chart) return null;
    return state.chart.notes.find((note) => note.id === id) || null;
  }

  function selectedNote() {
    return noteById(state.selectedId);
  }

  function sortedNotes() {
    if (!state.chart) return [];
    return state.chart.notes.slice().sort((a, b) => {
      if (a.start_beat !== b.start_beat) return a.start_beat - b.start_beat;
      return a.string - b.string;
    });
  }

  function beatsPerMeasure() {
    const signature = (state.chart && state.chart.time_signature) || [4, 4];
    return (signature[0] * 4) / (signature[1] || 4);
  }

  function totalBeats() {
    let last = MIN_BEATS;
    for (const note of state.chart ? state.chart.notes : []) {
      last = Math.max(last, note.start_beat + note.duration_beats + 4);
    }
    const measure = beatsPerMeasure();
    return Math.ceil(last / measure) * measure;
  }

  function snapBeat(beat) {
    return Math.max(0, Math.round(beat / SNAP) * SNAP);
  }

  function markDirty() {
    state.dirty = true;
    updateFooter();
  }

  // -------------------------------------------------------------------------
  // Rendering
  // -------------------------------------------------------------------------
  function noteX(beat) {
    return LEFT + beat * pixelsPerBeat();
  }

  function pixelsPerBeat() {
    return BASE_PX_PER_BEAT * (state.zoom || 1);
  }

  function stringY(stringIndex) {
    return TOP + stringIndex * STRING_GAP;
  }

  function techniqueLetter(note) {
    if (note.technique === "hammer_on") return "H";
    if (note.technique === "pull_off") return "P";
    return "";
  }

  function bendLabel(semitones) {
    if (semitones < 1) return "1/2";
    if (semitones < 1.5) return "1";
    if (semitones < 2) return "1 1/2";
    return String(Math.round(semitones));
  }

  /** The destination note of a slide: the next note on the same string. */
  function slideDestination(note, notes) {
    for (const candidate of notes) {
      if (candidate === note) continue;
      if (candidate.string !== note.string) continue;
      if (candidate.start_beat <= note.start_beat + 0.001) continue;
      return candidate;
    }
    return null;
  }

  function render() {
    const el = state.elements;
    const chart = state.chart;
    if (!chart) {
      el.svg.innerHTML = "";
      return;
    }

    const beats = totalBeats();
    const width = noteX(beats) + 24;
    const height = TOP + 5 * STRING_GAP + BOTTOM;
    const measure = beatsPerMeasure();
    const notes = sortedNotes();

    const parts = [];
    parts.push(
      `<rect x="0" y="0" width="${width}" height="${height}" fill="transparent"></rect>`
    );

    // Bar lines and measure numbers.
    for (let beat = 0; beat <= beats + 0.001; beat += measure) {
      const x = noteX(beat);
      parts.push(
        `<line x1="${x}" y1="${TOP - 16}" x2="${x}" y2="${stringY(5) + 16}"
               stroke="rgba(255,255,255,0.28)" stroke-width="1.4"></line>`
      );
      parts.push(
        `<text x="${x + 4}" y="${TOP - 22}" fill="rgba(255,255,255,0.45)"
               font-size="10" font-family="inherit">${Math.round(beat / measure) + 1}</text>`
      );
    }
    // Beat guides.
    for (let beat = 0; beat <= beats + 0.001; beat += 1) {
      if (Math.abs(beat % measure) < 0.001) continue;
      const x = noteX(beat);
      parts.push(
        `<line x1="${x}" y1="${TOP - 6}" x2="${x}" y2="${stringY(5) + 6}"
               stroke="rgba(255,255,255,0.10)" stroke-width="1"></line>`
      );
    }
    // Snap grid inside the bar: a faint 16th line helps dragging.
    for (let beat = 0; beat <= beats + 0.001; beat += SNAP) {
      if (Math.abs(beat % 1) < 0.001) continue;
      const x = noteX(beat);
      parts.push(
        `<line x1="${x}" y1="${TOP - 2}" x2="${x}" y2="${stringY(5) + 2}"
               stroke="rgba(255,255,255,0.035)" stroke-width="1"></line>`
      );
    }

    // String lines and names (0 = high E at the top, like Guitar Pro).
    for (let string = 0; string < 6; string += 1) {
      const y = stringY(string);
      parts.push(
        `<line x1="${LEFT - 10}" y1="${y}" x2="${width - 16}" y2="${y}"
               stroke="rgba(255,255,255,${0.34 + string * 0.05})"
               stroke-width="${1 + (5 - string) * 0.16}"></line>`
      );
      parts.push(
        `<text x="${LEFT - 44}" y="${y + 4}" fill="rgba(255,255,255,0.72)"
               font-size="11" font-family="inherit">${STRING_NAMES[string]}</text>`
      );
    }
    // Standard tablature "TAB" bracket.
    parts.push(
      `<text x="8" y="${stringY(2) + 4}" fill="rgba(255,255,255,0.35)"
             font-size="10" font-family="inherit">TAB</text>`
    );

    // Notes, then the technique glyphs that must sit under them.
    for (const note of notes) {
      const x = noteX(note.start_beat);
      const y = stringY(Math.max(0, Math.min(5, note.string)));
      const selected = note.id === state.selectedId;
      const isDead = note.dead || note.technique === "dead";

      if (selected) {
        parts.push(
          `<circle cx="${x}" cy="${y}" r="${NOTE_RADIUS + 5}" fill="rgba(255,193,7,0.18)"
                   stroke="rgba(255,193,7,0.85)" stroke-width="1.6"></circle>`
        );
      }
      parts.push(
        `<circle cx="${x}" cy="${y}" r="${NOTE_RADIUS}" fill="rgba(12,16,22,0.94)"
                 stroke="rgba(255,255,255,0.42)" stroke-width="1"></circle>`
      );
      const glyph = isDead ? "X" : String(note.fret);
      parts.push(
        `<text x="${x}" y="${y + 4.2}" text-anchor="middle" fill="#ffffff"
               font-size="${isDead ? 13 : 13}" font-weight="600"
               font-family="inherit">${escapeHtml(glyph)}</text>`
      );

      // Duration tail, so long notes are readable while editing.
      if (note.duration_beats > 0.25) {
        parts.push(
          `<line x1="${x + NOTE_RADIUS}" y1="${y + 1}" x2="${noteX(note.start_beat + note.duration_beats)}" y2="${y + 1}"
                 stroke="rgba(255,255,255,0.25)" stroke-width="2"></line>`
        );
      }

      // H / P above the target note (docs/TAB_NOTATION.md).
      const letter = techniqueLetter(note);
      if (letter) {
        parts.push(
          `<text x="${x}" y="${y - NOTE_RADIUS * 1.15}" text-anchor="middle"
                 fill="#ffc107" font-size="${NOTE_RADIUS * 0.8}" font-weight="700"
                 font-family="inherit">${letter}</text>`
        );
      }

      // Slide: diagonal line to the destination note, or a short slash.
      if (note.technique === "slide") {
        const target = slideDestination(note, notes);
        const up = note.slide_direction !== "down";
        if (target && (note.slide_target_fret == null || target.fret === note.slide_target_fret)) {
          const x2 = noteX(target.start_beat);
          const y2 = stringY(Math.max(0, Math.min(5, target.string)));
          const gap = Math.max(2, NOTE_RADIUS * 0.12);
          parts.push(
            `<line x1="${x + NOTE_RADIUS + gap}" y1="${y + (up ? NOTE_RADIUS * 0.8 : -NOTE_RADIUS * 0.8)}"
                   x2="${x2 - NOTE_RADIUS - gap}" y2="${y2 + (up ? -NOTE_RADIUS * 0.8 : NOTE_RADIUS * 0.8)}"
                   stroke="#ffc107" stroke-width="${Math.max(1, NOTE_RADIUS * 0.12)}"></line>`
          );
        } else {
          const dx = NOTE_RADIUS * 1.6;
          parts.push(
            `<line x1="${x + NOTE_RADIUS + 3}" y1="${y + (up ? NOTE_RADIUS * 0.9 : -NOTE_RADIUS * 0.9)}"
                   x2="${x + NOTE_RADIUS + 3 + dx}" y2="${y + (up ? -NOTE_RADIUS * 0.9 : NOTE_RADIUS * 0.9)}"
                   stroke="#ffc107" stroke-width="${Math.max(1, NOTE_RADIUS * 0.12)}"></line>`
          );
        }
      }

      // Bend: arrow + interval above the note.
      if (note.bend_semitones >= 0.5 && !isDead) {
        const fromY = y - NOTE_RADIUS - 2;
        const toY = fromY - Math.max(10, NOTE_RADIUS * 1.2);
        parts.push(
          `<line x1="${x}" y1="${fromY}" x2="${x}" y2="${toY + 3}"
                 stroke="#ffc107" stroke-width="1.6"></line>`,
          `<polygon points="${x - 3.4},${toY + 3.4} ${x + 3.4},${toY + 3.4} ${x},${toY}"
                    fill="#ffc107"></polygon>`,
          `<text x="${x + 6}" y="${toY + 2}" fill="#ffc107" font-size="10"
                 font-family="inherit">${bendLabel(note.bend_semitones)}</text>`
        );
      }
    }

    el.svg.setAttribute("width", String(Math.round(width)));
    el.svg.setAttribute("height", String(Math.round(height)));
    el.svg.setAttribute("viewBox", `0 0 ${Math.round(width)} ${Math.round(height)}`);
    el.svg.innerHTML = parts.join("");

    syncToolbar();
    updateFooter();
  }

  function updateFooter() {
    const el = state.elements;
    if (!el.stats) return;
    const chart = state.chart;
    if (!chart) {
      el.stats.textContent = "";
      return;
    }
    const total = chart.notes.length;
    const dead = chart.notes.filter((note) => note.dead).length;
    el.stats.textContent = `${total} нот · ${total - dead} в скоринге · ${dead} dead`
      + (state.readinessText ? ` · ${state.readinessText}` : "");
    el.revision.textContent = `revision ${state.revision} · song v${state.songVersion}${state.dirty ? " · не сохранено" : ""}`;
  }

  /** Readiness of the song (MIDI + audio for its ``audio_mode``).
   * The PUT response carries only the chart, so the editor asks the song detail
   * once after a save: publishing still depends on the audio files. */
  async function refreshReadiness() {
    try {
      const response = await api(`/admin/songs/${state.songId}`);
      if (!response.ok) return;
      const body = await response.json();
      const readiness = body.readiness || {};
      const missing = Array.isArray(readiness.missing_roles)
        ? readiness.missing_roles.filter((role) => role !== "chart")
        : [];
      state.readinessText = `готовность: ${readiness.state || "—"}`
        + (missing.length ? ` (нет: ${missing.join(", ")})` : "");
    } catch (error) {
      state.readinessText = "";
    }
  }

  function syncToolbar() {
    const el = state.elements;
    const note = selectedNote();
    el.fret.value = note ? note.fret : 0;
    el.string.value = note ? note.string : 0;
    el.duration.value = String(note ? nearestDuration(note.duration_beats) : 1);
    el.fret.disabled = !note;
    el.fretUp.disabled = !note;
    el.fretDown.disabled = !note;
    el.duration.disabled = !note;
    el.string.disabled = !note;
    el.deleteButton.disabled = !note;
    const technique = !note
      ? ""
      : note.dead || note.technique === "dead"
        ? "dead"
        : note.technique === "slide"
          ? (note.slide_direction === "down" ? "slide_down" : "slide_up")
          : note.technique;
    el.techniqueGroup.querySelectorAll("button[data-technique]").forEach((button) => {
      button.classList.toggle("active", button.dataset.technique === technique);
    });
  }

  function nearestDuration(value) {
    let best = DURATIONS[2];
    let distance = Infinity;
    for (const item of DURATIONS) {
      const delta = Math.abs(item.value - value);
      if (delta < distance) {
        distance = delta;
        best = item;
      }
    }
    return best.value;
  }

  function setZoom(factor) {
    state.zoom = Math.max(0.5, Math.min(2.5, (state.zoom || 1) * factor));
    // A simple width change keeps the SVG layout readable without a second
    // layout pass: the note positions are multiplied by the zoom.
    render();
  }

  // -------------------------------------------------------------------------
  // Editing
  // -------------------------------------------------------------------------
  function offset(event) {
    const rect = state.elements.svg.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  function noteAt(x, y) {
    const notes = sortedNotes();
    let best = null;
    let bestDistance = NOTE_RADIUS * 1.6;
    for (const note of notes) {
      const nx = noteX(note.start_beat);
      const ny = stringY(Math.max(0, Math.min(5, note.string)));
      const distance = Math.hypot(nx - x, ny - y);
      if (distance < bestDistance) {
        best = note;
        bestDistance = distance;
      }
    }
    return best;
  }

  function onPointerDown(event) {
    if (!state.chart) return;
    const point = offset(event);
    const hit = noteAt(point.x, point.y);
    if (hit) {
      state.selectedId = hit.id;
      state.drag = {
        id: hit.id,
        startBeat: hit.start_beat,
        startX: point.x,
        moved: false,
      };
      state.elements.svg.setPointerCapture(event.pointerId);
      render();
      return;
    }

    // Empty staff: add a note at the snapped beat and the clicked string.
    if (point.x < LEFT - 10 || point.y < TOP - STRING_GAP / 2) return;
    const string = Math.max(
      0,
      Math.min(5, Math.round((point.y - TOP) / STRING_GAP))
    );
    const beat = snapBeat((point.x - LEFT) / pixelsPerBeat());
    addNote(string, beat);
  }

  function onPointerMove(event) {
    const drag = state.drag;
    if (!drag) return;
    const point = offset(event);
    if (Math.abs(point.x - drag.startX) < 3) return;
    const note = noteById(drag.id);
    if (!note) return;
    const beat = snapBeat((point.x - LEFT) / pixelsPerBeat());
    if (beat !== note.start_beat) {
      note.start_beat = beat;
      drag.moved = true;
      markDirty();
      render();
    }
  }

  function onPointerUp(event) {
    if (!state.drag) return;
    state.drag = null;
    try {
      state.elements.svg.releasePointerCapture(event.pointerId);
    } catch (error) {
      /* the pointer may already be released */
    }
  }

  function addNote(string, beat) {
    const chart = state.chart;
    const existing = chart.notes.find(
      (note) => note.string === string && Math.abs(note.start_beat - beat) < SNAP / 2
    );
    if (existing) {
      state.selectedId = existing.id;
      render();
      return;
    }
    const id = `n${Date.now().toString(36)}${Math.floor(Math.random() * 1000)}`;
    const note = {
      id,
      string,
      fret: 0,
      start_beat: beat,
      duration_beats: 1,
      velocity: 90,
      technique: "none",
      slide_direction: null,
      slide_target_fret: null,
      bend_semitones: 0,
      bend_reach_beats: 0,
      dead: false,
    };
    chart.notes.push(note);
    state.selectedId = id;
    markDirty();
    render();
  }

  function setFret(value) {
    const note = selectedNote();
    if (!note) return;
    const fret = Math.max(0, Math.min(36, Math.round(Number(value) || 0)));
    note.fret = fret;
    // A dead note keeps its written fret, a slide destination follows the
    // same fret interval, so an edit never invents a second gesture.
    if (note.technique === "slide" && note.slide_target_fret != null) {
      note.slide_target_fret = Math.max(0, Math.min(36, note.slide_target_fret));
    }
    markDirty();
    render();
  }

  function bumpFret(delta) {
    const note = selectedNote();
    if (!note) return;
    setFret(note.fret + delta);
  }

  function applyTechnique(techniqueId) {
    const note = selectedNote();
    if (!note) return;

    note.slide_direction = null;
    note.slide_target_fret = null;

    if (techniqueId === "dead") {
      note.dead = true;
      note.technique = "dead";
      note.bend_semitones = 0;
      note.bend_reach_beats = 0;
    } else if (techniqueId === "slide_up" || techniqueId === "slide_down") {
      note.dead = false;
      note.technique = "slide";
      note.slide_direction = techniqueId === "slide_down" ? "down" : "up";
      const target = slideDestination(note, sortedNotes());
      if (target) note.slide_target_fret = target.fret;
    } else {
      note.dead = false;
      note.technique = techniqueId;
    }

    markDirty();
    render();
  }

  function deleteSelected() {
    const note = selectedNote();
    if (!note) return;
    state.chart.notes = state.chart.notes.filter((item) => item.id !== note.id);
    state.selectedId = null;
    markDirty();
    render();
  }

  // -------------------------------------------------------------------------
  // Preview audio
  // -------------------------------------------------------------------------
  // The browser has no sampler for the in-app guitar sample bank yet, so the
  // editor plays the song's existing Preview MP3 (uploaded in "Файлы"). The
  // admin download route needs the Bearer token, hence the blob.
  let previewAudio = null;
  let previewObjectUrl = "";

  function stopPreview() {
    if (previewAudio) {
      previewAudio.pause();
      previewAudio = null;
    }
    if (previewObjectUrl) {
      URL.revokeObjectURL(previewObjectUrl);
      previewObjectUrl = "";
    }
    if (state.elements.preview) {
      state.elements.preview.classList.remove("active");
      state.elements.preview.innerHTML = '<i class="bi bi-play-fill"></i>';
    }
  }

  async function togglePreview() {
    if (state.busy) return;
    const el = state.elements;
    if (previewAudio) {
      stopPreview();
      return;
    }

    try {
      const detail = await api(`/admin/songs/${state.songId}`);
      if (!detail.ok) return;
      const body = await detail.json();
      const url = body.preview_url;
      if (!url) {
        el.alert.textContent = "Preview Song не загружен: добавьте его в „Файлах“ песни.";
        el.alert.hidden = false;
        return;
      }
      const response = await fetch(url, { headers: authHeaders() });
      if (!response.ok) {
        throw new Error(`Не удалось загрузить Preview (${response.status})`);
      }
      previewObjectUrl = URL.createObjectURL(await response.blob());
      previewAudio = new Audio(previewObjectUrl);
      previewAudio.addEventListener("ended", stopPreview, { once: true });
      await previewAudio.play();
      el.preview.classList.add("active");
      el.preview.innerHTML = '<i class="bi bi-stop-fill"></i>';
    } catch (error) {
      el.alert.textContent = error.message;
      el.alert.hidden = false;
      stopPreview();
    }
  }

  // -------------------------------------------------------------------------
  // Data
  // -------------------------------------------------------------------------
  async function loadChart() {
    const el = state.elements;
    el.alert.hidden = true;
    el.seed.hidden = true;
    const response = await api(`/admin/songs/${state.songId}/chart`);
    if (response.status === 404) {
      state.chart = null;
      state.revision = 0;
      state.songVersion = 0;
      el.seed.hidden = false;
      el.svg.innerHTML = "";
      el.revision.textContent = "чарта нет";
      el.stats.textContent = "";
      return;
    }
    if (!response.ok) {
      el.alert.textContent = `Не удалось загрузить чарт (${response.status})`;
      el.alert.hidden = false;
      return;
    }
    const payload = await response.json();
    state.chart = payload.chart;
    state.revision = payload.revision;
    state.songVersion = payload.song_version;
    state.selectedId = null;
    state.dirty = false;
    await refreshReadiness();
    render();
  }

  async function seedChart() {
    if (state.busy) return;
    state.busy = true;
    const el = state.elements;
    try {
      const response = await api(`/admin/songs/${state.songId}/chart/seed`, {
        method: "POST",
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || `Ошибка ${response.status}`);
      }
      await loadChart();
      toast("Чарт создан из MIDI", "success");
      if (window.FFAdmin && window.FFAdmin.reloadSongs) window.FFAdmin.reloadSongs();
    } catch (error) {
      el.alert.textContent = error.message;
      el.alert.hidden = false;
    } finally {
      state.busy = false;
    }
  }

  /** Guitar Pro import: the editor shortcut for the same conversion as the
   * Files modal upload. A chart is replaced, so the administrator confirms
   * first; the endpoint itself is unconditional. */
  function pickGuitarProFile() {
    if (state.busy) return;
    if (!state.chart) {
      state.elements.gpInput.click();
      return;
    }
    const confirmed = window.confirm(
      "Заменить текущий чарт файлом Guitar Pro?"
    );
    if (confirmed) state.elements.gpInput.click();
  }

  async function importGuitarPro(file) {
    if (state.busy) return;
    state.busy = true;
    const el = state.elements;
    el.alert.hidden = true;
    el.gpButton.disabled = true;
    el.seedGpButton.disabled = true;

    try {
      const form = new FormData();
      form.append("file", file);

      // No Content-Type here: the browser must add the multipart boundary.
      const response = await fetch(
        `${API_BASE}/admin/songs/${state.songId}/chart/import-guitar-pro`,
        { method: "POST", headers: authHeaders(), body: form }
      );
      if (response.status === 401) {
        if (window.FFAdmin && typeof window.FFAdmin.handleUnauthorized === "function") {
          window.FFAdmin.handleUnauthorized();
        }
        throw new Error("Сессия истекла, войдите заново");
      }
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        let detail = body.detail;
        if (Array.isArray(detail)) {
          detail = detail
            .map((item) => `${(item.loc || []).join(".")}: ${item.msg}`)
            .join("; ");
        }
        throw new Error(detail || `Ошибка ${response.status}`);
      }

      await loadChart();
      toast("Чарт и MIDI загружены из Guitar Pro", "success");
      if (window.FFAdmin && window.FFAdmin.reloadSongs) window.FFAdmin.reloadSongs();
    } catch (error) {
      el.alert.textContent = error.message;
      el.alert.hidden = false;
      // A failed first import must keep the "no chart yet" offer on screen.
      if (state.chart === null) el.seed.hidden = false;
    } finally {
      state.busy = false;
      el.gpButton.disabled = false;
      el.seedGpButton.disabled = false;
    }
  }

  async function saveChart() {
    if (state.busy || !state.chart) return;
    state.busy = true;
    const el = state.elements;
    el.save.disabled = true;
    el.alert.hidden = true;
    try {
      const body = Object.assign({}, state.chart);
      // The server owns revision/source: a stale editor must not overwrite them.
      delete body.revision;
      delete body.source;
      const response = await api(`/admin/songs/${state.songId}/chart`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        let detail = payload.detail;
        if (Array.isArray(detail)) {
          detail = detail
            .map((item) => `${(item.loc || []).join(".")}: ${item.msg}`)
            .join("; ");
        }
        throw new Error(detail || `Ошибка ${response.status}`);
      }
      const payload = await response.json();
      state.chart = payload.chart;
      state.revision = payload.revision;
      state.songVersion = payload.song_version;
      state.dirty = false;
      await refreshReadiness();
      render();
      toast("Чарт сохранён, MIDI перегенерирован", "success");
      if (window.FFAdmin && window.FFAdmin.reloadSongs) window.FFAdmin.reloadSongs();
    } catch (error) {
      el.alert.textContent = error.message;
      el.alert.hidden = false;
    } finally {
      state.busy = false;
      el.save.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------
  async function open(songId, title) {
    ensureModal();
    state.songId = songId;
    state.songTitle = title || "";
    state.chart = null;
    state.selectedId = null;
    state.dirty = false;
    state.zoom = 1;
    state.elements.subtitle.textContent = state.songTitle;
    state.elements.wrapper.querySelector(".tab-editor-scroll").scrollLeft = 0;
    state.modal.show();

    try {
      await loadChart();
    } catch (error) {
      state.elements.alert.textContent = error.message;
      state.elements.alert.hidden = false;
    }
  }

  window.AdminTabEditor = { open };
})();
