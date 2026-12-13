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
  //: The editor is a six-string tablature: row 0 is the highest string.
  const STRING_ROWS = 6;

  const TECHNIQUES = [
    { id: "none", label: "NONE", name: "Обычная нота",
      description: "обычная нота, извлекается щипком или медиатором." },
    { id: "hammer_on", label: "H", name: "Hammer-on",
      description: "нота извлекается ударом пальца без повторного щипка." },
    { id: "pull_off", label: "P", name: "Pull-off",
      description: "нота снимается пальцем, без щипка." },
    { id: "slide_up", label: "SLIDE /", name: "Слайд вверх",
      description: "скольжение по струне вверх до целевого лада." },
    { id: "slide_down", label: "SLIDE \\", name: "Слайд вниз",
      description: "скольжение по струне вниз до целевого лада." },
    { id: "dead", label: "X", name: "Dead note",
      description: "глухая нота (X), перкуссионный звук без высоты; вне скоринга." },
  ];

  const DURATIONS = [
    { value: 0.25, label: "1/16" },
    { value: 0.5, label: "1/8" },
    { value: 1, label: "1/4" },
    { value: 1.5, label: "1/4." },
    { value: 2, label: "1/2" },
    { value: 4, label: "1/1" },
  ];

  //: Combined Guitar Pro effects the editor can toggle on a note.
  const EFFECTS = [
    { id: "vibrato", label: "~", name: "Vibrato",
      description: "периодическое колебание высоты тона." },
    { id: "palm_mute", label: "P.M.", name: "Palm mute",
      description: "приглушение струн ладонью, короткий глухой звук." },
    { id: "let_ring", label: "L.R.", name: "Let ring",
      description: "дать ноте звучать после атаки." },
    { id: "staccato", label: ".", name: "Staccato",
      description: "короткое отрывистое звучание." },
    { id: "accent", label: ">", name: "Accent",
      description: "нота играется громче." },
    { id: "heavy_accent", label: ">>", name: "Heavy accent",
      description: "сильный акцент." },
    { id: "ghost", label: "(g)", name: "Ghost note",
      description: "призрачная, очень тихая или неопределённая нота." },
    { id: "harmonic_natural", label: "<>", name: "Natural harmonic",
      description: "натуральный флажолет, ромб вокруг цифры лада." },
    { id: "harmonic_artificial", label: "H<>", name: "Artificial harmonic",
      description: "искусственный флажолет." },
    { id: "harmonic_pinch", label: "P.H.", name: "Pinch harmonic",
      description: "медиаторный флажолет." },
    { id: "tapping", label: "T", name: "Tapping",
      description: "звук извлекается пальцем на грифе." },
    { id: "trill", label: "tr~~", name: "Trill",
      description: "быстрое чередование двух нот." },
    { id: "tremolo", label: "///", name: "Tremolo",
      description: "быстрое повторение ноты." },
    { id: "grace", label: "gr", name: "Grace note",
      description: "форшлаг, короткая нота перед основной." },
  ];

  //: Standard tuning, highest string first (chart order). This is only the
  //: fallback: the labels under the staff and in the string <select> always
  //: come from the chart's own ``tuning`` (a Drop D song ends on D, not E).
  const DEFAULT_STRING_TUNING = [64, 59, 55, 50, 45, 40];

  /** MIDI note -> "C", "C#", … (the same names the tuning badge shows). */
  function noteName(midi) {
    const value = Number(midi);
    if (!Number.isFinite(value)) return "?";
    return NOTE_NAMES[((Math.round(value) % 12) + 12) % 12];
  }

  /** Open-string notes in chart order, one per row (0 = highest string). */
  function stringTuning() {
    const tuning = state.chart && Array.isArray(state.chart.tuning)
      ? state.chart.tuning
      : [];
    const result = [];
    for (let index = 0; index < STRING_ROWS; index += 1) {
      const midi = Number(tuning[index]);
      result.push(Number.isFinite(midi) ? midi : DEFAULT_STRING_TUNING[index]);
    }
    return result;
  }

  /** Left-hand string labels, derived from the tuning the importer stored. */
  function stringLabels() {
    return stringTuning().map(noteName);
  }

  //: Initial per-role mix, mirrored from the server schema. The MIDI GTR synth
  //: is not part of this map: it is not a recorded track.
  const AUDIO_VOLUME_ROLES = ["drums", "bass", "guitar", "others", "instrumental"];
  const DEFAULT_AUDIO_VOLUMES = {
    drums: 0.45,
    bass: 0.45,
    guitar: 0.45,
    others: 0.45,
    instrumental: 1.0,
  };

  function chartVolume(role) {
    const map = (state.chart && state.chart.audio_volumes) || {};
    const value = Number(map[role]);
    if (Number.isFinite(value)) return Math.max(0, Math.min(1, value));
    const fallback = DEFAULT_AUDIO_VOLUMES[role];
    return typeof fallback === "number" ? fallback : 0.45;
  }

  function setChartVolume(role, value) {
    if (!state.chart) return;
    if (!state.chart.audio_volumes || typeof state.chart.audio_volumes !== "object") {
      state.chart.audio_volumes = {};
    }
    state.chart.audio_volumes[role] = Math.max(0, Math.min(1, Number(value) || 0));
  }

  //: Per-role start offset in beats (-64..64). Positive = the audio starts
  //: later than the chart; negative = the audio starts before beat 0, so beat 0
  //: enters the buffer at |offset| beats and the lead-in is trimmed. The
  //: chart/tabs/scoring never move with it.
  const MAX_AUDIO_OFFSET_BEATS = 64;

  function clampOffset(value) {
    return Math.max(
      -MAX_AUDIO_OFFSET_BEATS,
      Math.min(MAX_AUDIO_OFFSET_BEATS, Number(value) || 0)
    );
  }

  function chartOffset(role) {
    const map = (state.chart && state.chart.audio_offsets) || {};
    const value = Number(map[role]);
    return Number.isFinite(value) ? clampOffset(value) : 0;
  }

  function setChartOffset(role, beats) {
    if (!state.chart) return;
    if (!state.chart.audio_offsets || typeof state.chart.audio_offsets !== "object") {
      state.chart.audio_offsets = {};
    }
    state.chart.audio_offsets[role] =
      Math.round(clampOffset(beats) * 1000) / 1000;
  }

  function formatOffset(offset) {
    if (!Number.isFinite(offset) || Math.abs(offset) < 1e-6) return "0";
    const sign = offset > 0 ? "+" : "−";
    const abs = Math.abs(offset);
    const bar = beatsPerMeasure();
    const bars = abs / bar;
    if (Math.abs(bars - Math.round(bars)) < 1e-6) {
      return `${sign}${Math.round(bars)} такт.`;
    }
    return `${sign}${Math.round(abs * 100) / 100} бит`;
  }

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
    lastPlayheadBeat: null,
    //: Transport: where playback starts, where a pause stopped, and whether a
    //: left click on the staff adds a note (B) or moves the start point.
    playStartBeat: 0,
    pausedBeat: null,
    pausedKind: null,
    addMode: false,
    //: Song length from the admin detail; the tab grid extends to it even when
    //: the last note is earlier (outro of an instrumental/preview).
    songDurationSeconds: 0,
    modal: null,
    elements: {},
    // Timeline / audio state. Buffers are decoded once per file id and reused
    // across saves; stopping keeps them so replay is instant.
    timeline: {
      lanes: [],
      buffers: new Map(),
      keys: new Map(),
      transport: null,
      raf: 0,
      drag: null,
      width: 0,
      totalBeats: 0,
      audioMode: "stems",
      defaultsApplied: false,
      //: Token of the start that is still loading/decoding audio, or null.
      starting: null,
    },
    guitarVolume: 0.8,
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
              <span class="badge-soft" id="tabEditorTuning"></span>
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
                <span class="tab-editor-label">Эффекты</span>
                <div class="btn-group btn-group-sm flex-wrap" role="group" id="tabEditorEffects"></div>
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
                <button type="button" class="btn btn-outline-warning btn-sm" id="tabEditorClear"
                        title="Убрать все ноты из чарта (сохраняет песню и её файлы; запись — по кнопке «Сохранить»)">
                  <i class="bi bi-eraser me-1"></i>Очистить
                </button>
                <button type="button" class="btn btn-outline-danger btn-sm" id="tabEditorDelete" title="Удалить ноту">
                  <i class="bi bi-trash3"></i>
                </button>
              </div>
              <div class="tab-editor-group ms-auto">
                <span class="small text-secondary" id="tabEditorStats"></span>
                <button type="button" class="btn btn-outline-light btn-sm" id="tabEditorPlay"
                        title="Проиграть гитарную линию по чарту">
                  <i class="bi bi-music-note-list me-1"></i>Гитара
                </button>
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

            <details class="tab-editor-legend">
              <summary>Что означают значки</summary>
              <div id="tabEditorLegend" class="tab-editor-legend-grid"></div>
            </details>

            <div class="tab-editor-hint small text-secondary">
              Клик по ноте — выбрать и перейти к ней. Клик по пустому месту в табах — точка старта
              (с какого места играть). «B» — режим добавления нот: клик по строке
              ставит ноту, повторное «B» возвращает в режим воспроизведения.
              Space — пауза/продолжить, R — в начало, Delete — удалить выбранную
              ноту, Esc — выйти из добавления.
              Dead note (X) звучит записанным щелчком струны и не участвует в скоринге.
            </div>

            <div class="tab-editor-scroll" id="tabEditorScroll">
              <svg id="tabEditorSvg" xmlns="http://www.w3.org/2000/svg" role="img"
                   aria-label="Табулатура песни"></svg>
            </div>

            <div class="tab-editor-timeline">
              <div class="tl-header">
                <span class="tab-editor-label">Таймлайн</span>
                <button type="button" class="btn btn-outline-light btn-sm" id="tlPlay"
                        title="Играть аудио и гитару с начала чарта">
                  <i class="bi bi-play-fill me-1"></i>Играть
                </button>
                <button type="button" class="btn btn-outline-light btn-sm" id="tlStop" disabled
                        title="Остановить">
                  <i class="bi bi-stop-fill me-1"></i>Стоп
                </button>
                <label class="tl-check" title="Подмешать гитарную линию из семплов">
                  <input type="checkbox" id="tlGuitar"> гитара
                </label>
                <button type="button" class="btn btn-outline-light btn-sm" id="tlMetronome"
                        aria-pressed="false"
                        title="Метроном только для редактора; в чарт и игру не сохраняется">
                  <i class="bi bi-stopwatch me-1"></i>Метроном
                </button>
                <input type="range" id="tlMetronomeVolume" min="0" max="100" value="50"
                       class="tl-volume" aria-label="Громкость метронома"
                       title="Громкость метронома (не влияет на микс)">
                <span class="tl-label">Громкость</span>
                <input type="range" id="tlVolume" min="0" max="100" value="80"
                       class="tl-volume" aria-label="Громкость таймлайна">
                <span class="small text-secondary" id="tlStatus">звук не загружен</span>
                <span class="badge-soft" id="tabEditorMode">РЕЖИМ: ВОСПРОИЗВЕДЕНИЕ</span>
                <span class="badge-soft" id="tlStart">Старт: такт 1 • доля 1</span>
              </div>
              <div class="tl-body">
                <div class="tl-labels" id="tlLabels"></div>
                <div class="tl-scroll" id="tlScroll">
                  <svg id="tlSvg" xmlns="http://www.w3.org/2000/svg" role="img"
                       aria-label="Таймлайн стемов и чарта"></svg>
                </div>
              </div>
              <div class="tab-editor-hint small text-secondary">
                Потяните дорожку «ТАБЫ», чтобы сдвинуть весь чарт (все ноты
                вместе), Shift — шаг целым тактом; сохранение перегенерирует MIDI.
                Потяните любую аудиодорожку, включая инструментал, чтобы сдвинуть
                только её: вправо — позже, влево — раньше начала (до -64 бит,
                лишнее интро обрезается). Бейдж показывает сдвиг и сбрасывает его
                в 0 по клику. Аудиосдвиг не трогает табы, скоринг и метроном.
                Space — пауза/продолжить, R — в начало, B — режим
                добавления нот, клик по табам — новая точка старта. Клик по линейке
                тактов или по любой аудиодорожке тоже переносит старт в это место.
              </div>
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
      effectsGroup: byId("tabEditorEffects"),
      string: byId("tabEditorString"),
      deleteButton: byId("tabEditorDelete"),
      clearButton: byId("tabEditorClear"),
      stats: byId("tabEditorStats"),
      play: byId("tabEditorPlay"),
      preview: byId("tabEditorPreview"),
      tuning: byId("tabEditorTuning"),
      zoomIn: byId("tabEditorZoomIn"),
      zoomOut: byId("tabEditorZoomOut"),
      save: byId("tabEditorSave"),
      scroll: byId("tabEditorScroll"),
      svg: byId("tabEditorSvg"),
      tlPlay: byId("tlPlay"),
      tlStop: byId("tlStop"),
      tlGuitar: byId("tlGuitar"),
      tlVolume: byId("tlVolume"),
      tlStatus: byId("tlStatus"),
      tlStart: byId("tlStart"),
      tlMetronome: byId("tlMetronome"),
      tlMetronomeVolume: byId("tlMetronomeVolume"),
      mode: byId("tabEditorMode"),
      legendGrid: byId("tabEditorLegend"),
      tlLabels: byId("tlLabels"),
      tlScroll: byId("tlScroll"),
      tlSvg: byId("tlSvg"),
    };

    state.elements.duration.innerHTML = DURATIONS.map(
      (item) => `<option value="${item.value}">${item.label}</option>`
    ).join("");
    // The string names follow the chart's tuning; see renderStringOptions().
    renderStringOptions();
    state.elements.techniqueGroup.innerHTML = TECHNIQUES.map(
      (technique) =>
        `<button type="button" class="btn btn-outline-light" data-technique="${technique.id}"
                 title="${escapeHtml(`${technique.label} — ${technique.name}: ${technique.description}`)}"
                 aria-label="${escapeHtml(`${technique.name}: ${technique.description}`)}">${escapeHtml(technique.label)}</button>`
    ).join("");

    state.elements.effectsGroup.innerHTML = EFFECTS.map(
      (effect) =>
        `<button type="button" class="btn btn-outline-light" data-effect="${effect.id}"
                 title="${escapeHtml(`${effect.label} — ${effect.name}: ${effect.description}`)}"
                 aria-label="${escapeHtml(`${effect.name}: ${effect.description}`)}">${escapeHtml(effect.label)}</button>`
    ).join("");

    // Legend: every technique and effect with its Russian name and meaning.
    if (state.elements.legendGrid) {
      const legend = [
        ...TECHNIQUES.map((item) => ({ ...item, group: "Техника" })),
        ...EFFECTS.map((item) => ({ ...item, group: "Эффект" })),
      ];
      state.elements.legendGrid.innerHTML = legend
        .map(
          (item) =>
            `<div class="tl-legend-item">
               <span class="tl-legend-glyph">${escapeHtml(item.label)}</span>
               <span><b>${escapeHtml(item.name)}</b> — ${escapeHtml(item.description)}</span>
             </div>`
        )
        .join("");
    }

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
      // Moving the attack to another string carries the tie heads with it.
      const heads = note.tied ? [] : chainTiedHeads(note);
      const string = Number(el.string.value) || 0;
      note.string = string;
      for (const head of heads) head.string = string;
      markDirty();
      render();
    });
    el.techniqueGroup.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-technique]");
      if (!button) return;
      applyTechnique(button.dataset.technique);
    });
    el.effectsGroup.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-effect]");
      if (!button) return;
      const note = selectedNote();
      if (!note) return;
      const effects = Array.isArray(note.effects) ? note.effects.slice() : [];
      const index = effects.indexOf(button.dataset.effect);
      if (index >= 0) effects.splice(index, 1);
      else effects.push(button.dataset.effect);
      note.effects = effects;
      markDirty();
      render();
    });
    el.deleteButton.addEventListener("click", () => deleteSelected());
    el.clearButton.addEventListener("click", () => clearChart());
    el.zoomIn.addEventListener("click", () => setZoom(1.2));
    el.zoomOut.addEventListener("click", () => setZoom(1 / 1.2));
    el.preview.addEventListener("click", () => togglePreview());
    el.play.addEventListener("click", () => toggleGuitarOnly());
    el.tlPlay.addEventListener("click", () => playTimeline(state.playStartBeat));
    el.tlStop.addEventListener("click", () => stopAllAudio());
    el.tlVolume.addEventListener("input", () => {
      setMasterVolume(Number(el.tlVolume.value) / 100);
    });
    el.tlMetronome.addEventListener("click", () => {
      setMetronomeEnabled(!Metronome.enabled);
    });
    el.tlMetronomeVolume.addEventListener("input", () => {
      setMetronomeVolume(Number(el.tlMetronomeVolume.value) / 100);
    });
    el.tlSvg.addEventListener("pointerdown", onTimelinePointerDown);
    el.tlSvg.addEventListener("pointermove", onTimelinePointerMove);
    el.tlSvg.addEventListener("pointerup", onTimelinePointerUp);
    el.tlSvg.addEventListener("pointercancel", onTimelinePointerUp);

    // Per-lane initial volume strips: update the chart, the live gain and the
    // label. The TABS lane has no strip.
    el.tlLabels.addEventListener("input", (event) => {
      const input = event.target.closest("input[data-volume-role]");
      if (!input || !state.chart) return;
      const role = input.dataset.volumeRole;
      const value = Math.max(0, Math.min(1, Number(input.value) / 100));
      setChartVolume(role, value);
      const row = input.closest(".tl-lane-label");
      const label = row ? row.querySelector(".tl-lane-value") : null;
      if (label) label.textContent = `${Math.round(value * 100)}%`;
      const lane = state.timeline.lanes.find((item) => item.role === role);
      if (lane && lane.gainNode) lane.gainNode.gain.value = value;
      markDirty();
    });
    el.tlLabels.addEventListener("click", (event) => {
      const button = event.target.closest("[data-reset-offset]");
      if (!button || !state.chart) return;
      setChartOffset(button.dataset.resetOffset, 0);
      markDirty();
      drawTimeline();
    });

    // The tab grid and the timeline share one beat scale: scrolling either one
    // moves the other, with a guard so the mirrored event does not bounce back.
    el.scroll.addEventListener("scroll", () => syncScrollFrom(el.scroll, el.tlScroll));
    el.tlScroll.addEventListener("scroll", () => syncScrollFrom(el.tlScroll, el.scroll));

    // Mouse wheel moves along the song (horizontal) while the pointer is over
    // either view; the mirrored scroll keeps the other one in step. At the
    // edges the event is not consumed, so the modal can still scroll.
    el.scroll.addEventListener("wheel", onEditorWheel, { passive: false });
    el.tlScroll.addEventListener("wheel", onEditorWheel, { passive: false });

    // Transport shortcuts (Space / R / B / Esc), active while the modal is open.
    document.addEventListener("keydown", onEditorKeyDown);

    el.svg.addEventListener("pointerdown", onPointerDown);
    el.svg.addEventListener("pointermove", onPointerMove);
    el.svg.addEventListener("pointerup", onPointerUp);
    el.svg.addEventListener("pointercancel", onPointerUp);

    el.wrapper.addEventListener("hidden.bs.modal", () => {
      stopPreview();
      stopAllAudio();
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
    const bar = beatsPerMeasure();
    const bpm = state.chart && Number(state.chart.tempo) > 0
      ? Number(state.chart.tempo)
      : 120;

    // The grid must cover the audio, not only the notes: an instrumental or
    // preview that runs past the last note needs its bars on screen. Use the
    // longest of the song metadata and the decoded buffers, rounded up to a
    // whole bar — exactly the audio length, no extra padding bar.
    let audioSeconds = Number(state.songDurationSeconds) || 0;
    for (const buffer of state.timeline.buffers.values()) {
      audioSeconds = Math.max(audioSeconds, buffer.duration || 0);
    }

    let last = Math.max(MIN_BEATS, (audioSeconds * bpm) / 60);
    // A lane that starts later than beat 0 pushes the audio end to the right:
    // the timeline must contain offset + audio length, not just the audio.
    for (const lane of state.timeline.lanes) {
      if (!lane.buffer) continue;
      const offset = chartOffset(lane.role);
      if (offset > 0) {
        last = Math.max(last, offset + (lane.buffer.duration * bpm) / 60);
      }
    }
    for (const note of state.chart ? state.chart.notes : []) {
      last = Math.max(
        last,
        (Number(note.start_beat) || 0) + (Number(note.duration_beats) || 0)
      );
    }
    return Math.ceil(last / bar) * bar;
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

  // --- Guitar Pro style effect notation (editor) -------------------------
  // Every effect is drawn at its own Guitar Pro position instead of one
  // concatenated badge string. Text rows sit above the head (vibrato closest),
  // staccato is a dot, ghost is parentheses, natural harmonic a diamond, grace
  // a small note before the head; palm mute and let ring also run spanners
  // under the staff so they never cover the next note. Vibrato is not in this
  // table: it is a wave drawn *inside* the note body, spanning its duration.
  const EFFECT_TEXT = {
    accent: ">",
    heavy_accent: ">>",
    tapping: "T",
    trill: "tr~~",
    tremolo: "///",
    harmonic_artificial: "H<>",
    harmonic_pinch: "P.H.",
    palm_mute: "P.M.",
    let_ring: "let ring",
    grace: "gr",
  };
  const EFFECT_ROWS = [
    ["accent", "heavy_accent", "tapping"],
    ["trill", "tremolo", "harmonic_artificial", "harmonic_pinch"],
    ["palm_mute", "let_ring", "grace"],
  ];

  function effectTextWidth(label) {
    return Math.max(9, label.length * 5);
  }

  function nextNoteAfter(note, notes, predicate) {
    let best = null;
    for (const other of notes) {
      if (other === note) continue;
      if (Number(other.start_beat) <= Number(note.start_beat) + 1e-6) continue;
      if (predicate && !predicate(other)) continue;
      if (!best || Number(other.start_beat) < Number(best.start_beat)) best = other;
    }
    return best;
  }

  function spannerEndX(note, notes, predicate) {
    const next = nextNoteAfter(note, notes, predicate);
    if (next) return noteX(next.start_beat);
    return noteX(Math.max(
      Number(note.start_beat) + (Number(note.duration_beats) || 0),
      totalBeats()
    ));
  }

  function drawNoteEffects(note, notes, parts) {
    const effects = Array.isArray(note.effects)
      ? Array.from(new Set(note.effects))
      : [];
    if (!effects.length) return;

    const x = noteX(note.start_beat);
    const y = stringY(Math.max(0, Math.min(5, note.string)));
    const isDead = note.dead || note.technique === "dead";

    const pushLabel = (label, cx, cy) => {
      parts.push(
        `<text x="${cx}" y="${cy}" text-anchor="middle" fill="#ffc107"
               font-size="9.5" font-weight="600" font-family="inherit"
               paint-order="stroke" stroke="rgba(8,12,18,0.92)" stroke-width="3"
               stroke-linejoin="round">${escapeHtml(label)}</text>`
      );
    };

    // Rows above the head; several effects in one row are laid out side by
    // side and the group is centred on the note, never as one long string.
    EFFECT_ROWS.forEach((ids, rowIndex) => {
      const labels = ids
        .filter((id) => effects.includes(id))
        .map((id) => EFFECT_TEXT[id])
        .filter(Boolean);
      if (!labels.length) return;
      const gap = 7;
      const widths = labels.map(effectTextWidth);
      const total = widths.reduce((sum, width) => sum + width, 0)
        + gap * (labels.length - 1);
      let cursor = x - total / 2;
      const cy = y - NOTE_RADIUS * (2.05 + rowIndex);
      labels.forEach((label, index) => {
        pushLabel(label, cursor + widths[index] / 2, cy);
        cursor += widths[index] + gap;
      });
    });

    // Staccato: a dot under the note head (GP allows above or below).
    if (effects.includes("staccato")) {
      parts.push(
        `<circle cx="${x}" cy="${y + NOTE_RADIUS + 6}" r="2.1" fill="#ffc107"
                 stroke="rgba(8,12,18,0.9)" stroke-width="1"></circle>`
      );
    }

    // Ghost: parentheses around the fret digit.
    if (effects.includes("ghost") && !isDead) {
      for (const [gx, glyph] of [[x - 8, "("], [x + 8, ")"]]) {
        parts.push(
          `<text x="${gx}" y="${y + 4.4}" text-anchor="middle" fill="#ffc107"
                 font-size="13" font-family="inherit"
                 paint-order="stroke" stroke="rgba(8,12,18,0.9)" stroke-width="2.5">${glyph}</text>`
        );
      }
    }

    // Natural harmonic: diamond note head around the fret digit.
    if (effects.includes("harmonic_natural")) {
      const r = NOTE_RADIUS * 0.95;
      parts.push(
        `<polygon points="${x},${y - r} ${x + r},${y} ${x},${y + r} ${x - r},${y}"
                  fill="none" stroke="#ffc107" stroke-width="1.3"></polygon>`
      );
    }

    // Grace: a small grace note before the main head, plus the `gr` label.
    if (effects.includes("grace")) {
      const gx = x - NOTE_RADIUS * 1.9;
      parts.push(
        `<circle cx="${gx}" cy="${y - 2}" r="3.2" fill="rgba(12,16,22,0.94)"
                 stroke="#ffc107" stroke-width="1"></circle>`,
        `<line x1="${gx + 2.6}" y1="${y - 3}" x2="${gx + 2.6}" y2="${y - 13}"
               stroke="#ffc107" stroke-width="1"></line>`
      );
    }

    // Spanners under the staff: P.M. dashed line and let-ring bracket.
    const tailY = stringY(STRING_ROWS - 1) + 20;
    if (effects.includes("palm_mute")) {
      const endX = spannerEndX(note, notes, (other) =>
        !(Array.isArray(other.effects) && other.effects.includes("palm_mute")));
      if (endX > x + 2) {
        parts.push(
          `<line x1="${x}" y1="${tailY}" x2="${endX}" y2="${tailY}"
                 stroke="rgba(255,193,7,0.65)" stroke-width="1"
                 stroke-dasharray="5 4"></line>`
        );
      }
    }
    if (effects.includes("let_ring")) {
      const stringIndex = Math.max(0, Math.min(5, note.string));
      const endX = spannerEndX(note, notes, (other) =>
        Math.max(0, Math.min(5, other.string)) === stringIndex);
      if (endX > x + 2) {
        const by = tailY + 8;
        parts.push(
          `<path d="M${x},${by - 4} L${x},${by} L${endX},${by} L${endX},${by - 4}"
                 fill="none" stroke="rgba(255,193,7,0.55)" stroke-width="1.1"></path>`
        );
      }
    }
  }

  /** Guitar Pro names a bend in **quarter tones** and keeps the fraction:
   * 1/4, 1/2, 3/4, 1, 1 1/4, 1 1/2, 1 3/4, 2, … The chart stores semitones,
   * so 1 semitone is «1/2» and 0.5 is «1/4». Printing the semitone count
   * itself showed «1» where Guitar Pro prints «1/2». The client (2.0.22,
   * ``TablatureComponent::drawNote``) uses exactly this mapping. */
  function bendLabel(semitones) {
    const quarterTones = Math.max(1, Math.round(Math.abs(Number(semitones) || 0) * 2));
    const whole = Math.floor(quarterTones / 4);
    const fraction = quarterTones % 4;
    if (fraction === 0) return String(whole);
    const suffix = fraction === 1 ? "1/4" : fraction === 2 ? "1/2" : "3/4";
    return whole > 0 ? `${whole} ${suffix}` : suffix;
  }

  /** Vibrato: a wave inside the note body, as long as the note lasts.
   * The capsule width already follows ``duration_beats``, so the wave itself
   * shows how long the vibrato has to be played. Mirrors the game renderer
   * (``TablatureComponent::drawNote``): same amplitude, period and position.
   * The editor's note head is dark (the game draws a light head and inks the
   * wave with the page colour), so the wave uses the light ink here — a dark
   * stroke would be invisible on ``rgba(12,16,22)``. */
  function drawVibratoWave(bodyX, capsuleWidth, y, parts) {
    const left = bodyX + 3.5;
    const right = bodyX + capsuleWidth - 3.5;
    const waveWidth = right - left;
    if (waveWidth <= 3) return;

    const amplitude = Math.max(1.2, NOTE_RADIUS * 0.15);
    const waveY = y + NOTE_RADIUS * 0.68;
    const periods = Math.max(2, Math.min(12, Math.round(waveWidth / (NOTE_RADIUS * 0.9))));
    const steps = periods * 8;

    let path = "";
    for (let step = 0; step <= steps; step += 1) {
      const t = step / steps;
      const px = left + waveWidth * t;
      const py = waveY + Math.sin(t * Math.PI * 2 * periods) * amplitude;
      path += `${step === 0 ? "M" : "L"}${px.toFixed(2)},${py.toFixed(2)}`;
    }
    parts.push(
      `<path d="${path}" fill="none" stroke="rgba(255,255,255,0.72)"
             stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"></path>`
    );
  }

  /** Tie chains of a sorted note list: attack note -> end beat of its heads.
   *
   * A held note is written again as a tie head every time the chord around it
   * changes, so the heads may skip beats (``Mystery 666.gp4`` holds D10 from
   * 4.0 to 8.0 with heads at 6.0/6.5/7.0/7.5/7.75).  The attack's capsule spans
   * the whole chain and the heads are not drawn; the sampler and the MIDI use
   * the same end so the note sounds as long as it is printed.
   */
  const TIE_CHAIN_MAX_BEATS = 16;

  function tieChainEnds(notes) {
    const ends = new Map();
    const origins = new Map(); // "string|fret" -> { note, end }
    for (const note of notes) {
      const key = `${note.string}|${Number(note.fret)}`;
      const start = Number(note.start_beat) || 0;
      const duration = Number(note.duration_beats) || 0;
      if (note.tied) {
        const chain = origins.get(key);
        if (!chain) continue; // a head without an attack is not drawn
        const end = start + duration;
        if (end - Number(chain.note.start_beat) > TIE_CHAIN_MAX_BEATS) continue;
        chain.end = Math.max(chain.end, end);
        ends.set(chain.note, chain.end);
        continue;
      }
      origins.set(key, { note, end: start + duration });
    }
    return ends;
  }

  /** Tie heads of the chain started by ``note`` (same string and fret). */
  function chainTiedHeads(note) {
    const key = `${note.string}|${Number(note.fret)}`;
    const heads = [];
    let inside = false;
    for (const candidate of sortedNotes()) {
      if (candidate === note) {
        inside = true;
        continue;
      }
      if (!inside) continue;
      if (`${candidate.string}|${Number(candidate.fret)}` !== key) continue;
      if (!candidate.tied) break; // the next attack starts its own chain
      heads.push(candidate);
    }
    return heads;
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

  //: How far after its source a slide may still count as the same gesture.
  //: Beyond this the next note on the string is a new phrase, not a landing.
  const SLIDE_ARRIVAL_MAX_BEATS = 8;

  /**
   * Slide pairs of a chart, for the sampler.
   *
   * ``landings`` maps a slide source to the note it lands on: the next note on
   * the same string whose fret equals ``slide_target_fret`` and that starts
   * within :data:`SLIDE_ARRIVAL_MAX_BEATS`.
   *
   * ``arrivals`` maps that landing note to its source. A landing is **not**
   * struck again: the source sample glides to its pitch and keeps sounding
   * (the game does the same, client 2.0.39). One exception — when the landing is
   * itself the source of the next slide, its attack *is* the next gesture, so a
   * chain 5->8->10 stays two slides instead of collapsing into one.
   *
   * ``notes`` must be sorted by ``start_beat`` (``playChart`` sorts a copy).
   */
  function slidePairs(notes) {
    const landings = new Map();
    for (const note of notes) {
      if (note.tied || note.technique !== "slide") continue;
      const target = Number(note.slide_target_fret);
      if (!Number.isFinite(target)) continue; // open-ended: nothing to land on
      const start = Number(note.start_beat) || 0;
      for (const candidate of notes) {
        if (candidate === note || candidate.string !== note.string) continue;
        const candidateStart = Number(candidate.start_beat) || 0;
        if (candidateStart <= start + 0.001) continue;
        if (candidateStart - start > SLIDE_ARRIVAL_MAX_BEATS) break;
        if (Number(candidate.fret) !== target) continue;
        landings.set(note, candidate);
        break;
      }
    }
    const arrivals = new Map();
    for (const [source, landing] of landings) {
      if (landings.has(landing)) continue; // the landing starts the next slide
      arrivals.set(landing, source);
    }
    return { landings, arrivals };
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
    const height = TOP + (STRING_ROWS - 1) * STRING_GAP + BOTTOM;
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
        `<line x1="${x}" y1="${TOP - 16}" x2="${x}" y2="${stringY(STRING_ROWS - 1) + 16}"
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
        `<line x1="${x}" y1="${TOP - 6}" x2="${x}" y2="${stringY(STRING_ROWS - 1) + 6}"
               stroke="rgba(255,255,255,0.10)" stroke-width="1"></line>`
      );
    }
    // Snap grid inside the bar: a faint 16th line helps dragging.
    for (let beat = 0; beat <= beats + 0.001; beat += SNAP) {
      if (Math.abs(beat % 1) < 0.001) continue;
      const x = noteX(beat);
      parts.push(
        `<line x1="${x}" y1="${TOP - 2}" x2="${x}" y2="${stringY(STRING_ROWS - 1) + 2}"
               stroke="rgba(255,255,255,0.035)" stroke-width="1"></line>`
      );
    }

    // String lines and names (0 = highest string at the top, like Guitar Pro).
    // The names are the chart's tuning: Drop D shows D under the low string.
    const labels = stringLabels();
    for (let string = 0; string < STRING_ROWS; string += 1) {
      const y = stringY(string);
      parts.push(
        `<line x1="${LEFT - 10}" y1="${y}" x2="${width - 16}" y2="${y}"
               stroke="rgba(255,255,255,${0.34 + string * 0.05})"
               stroke-width="${1 + (STRING_ROWS - 1 - string) * 0.16}"></line>`
      );
      parts.push(
        `<text x="${LEFT - 44}" y="${y + 4}" fill="rgba(255,255,255,0.72)"
               font-size="11" font-family="inherit">${escapeHtml(labels[string] || "")}</text>`
      );
    }
    // Standard tablature "TAB" bracket.
    parts.push(
      `<text x="8" y="${stringY(2) + 4}" fill="rgba(255,255,255,0.35)"
             font-size="10" font-family="inherit">TAB</text>`
    );

    // Notes, then the technique glyphs that must sit under them.
    // A tie head is not drawn: it lies inside the capsule of the attack it
    // continues (Guitar Pro prints one held note, not a chain of heads).
    const chainEnds = tieChainEnds(notes);
    for (const note of notes) {
      if (note.tied) continue;
      const x = noteX(note.start_beat);
      const y = stringY(Math.max(0, Math.min(5, note.string)));
      const selected = note.id === state.selectedId;
      const isDead = note.dead || note.technique === "dead";

      // Duration capsule: the head spans the written length, and a tie chain
      // is one continuous capsule up to the last head, so the editor and the
      // game show exactly how long the note is held.
      const chainEnd = chainEnds.get(note) ?? (
        Number(note.start_beat) + (Number(note.duration_beats) || 0)
      );
      const capsuleWidth = Math.max(
        NOTE_RADIUS * 2,
        (chainEnd - Number(note.start_beat)) * pixelsPerBeat()
      );
      const bodyX = x - NOTE_RADIUS;

      if (selected) {
        parts.push(
          `<rect x="${bodyX - 3}" y="${y - NOTE_RADIUS - 3}" width="${capsuleWidth + 6}"
                 height="${NOTE_RADIUS * 2 + 6}" rx="${NOTE_RADIUS + 3}"
                 fill="rgba(255,193,7,0.18)" stroke="rgba(255,193,7,0.85)"
                 stroke-width="1.6"></rect>`
        );
      }
      parts.push(
        `<rect x="${bodyX}" y="${y - NOTE_RADIUS}" width="${capsuleWidth}"
               height="${NOTE_RADIUS * 2}" rx="${NOTE_RADIUS}"
               fill="${isDead ? "#2a2f36" : "rgba(12,16,22,0.94)"}"
               stroke="${isDead ? DEAD_NOTE_GRAY : "rgba(255,255,255,0.42)"}"
               stroke-width="1"></rect>`
      );
      const glyph = isDead ? "X" : String(note.fret);
      parts.push(
        `<text x="${bodyX + NOTE_RADIUS}" y="${y + 4.2}" text-anchor="middle"
               fill="${isDead ? DEAD_NOTE_GRAY : "#ffffff"}"
               font-size="13" font-weight="600"
               font-family="inherit">${escapeHtml(glyph)}</text>`
      );

      // Vibrato lives inside the body: the wave is as long as the note, so the
      // tablature shows how long the vibrato must be played. The fret digit is
      // centred on the attack and the wave sits in the lower part of the head.
      if (
        !isDead
        && Array.isArray(note.effects)
        && note.effects.includes("vibrato")
      ) {
        drawVibratoWave(bodyX, capsuleWidth, y, parts);
      }

      // Effects: each one at its Guitar Pro position, generated from the same
      // `effects` array the toolbar toggles and the PUT saves.
      drawNoteEffects(note, notes, parts);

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

      // Bend: two curves like the game — up from the head to the peak over the
      // reach, then back down over the release when the chart lets it go, each
      // labelled in Guitar Pro quarter-tone notation (how far / how long).
      if (note.bend_semitones >= 0.5 && !isDead) {
        const baseY = y - NOTE_RADIUS - 2;
        const peakY = baseY - Math.max(10, NOTE_RADIUS * 1.2);
        const pixels = pixelsPerBeat();
        const reach = Math.max(0, Number(note.bend_reach_beats) || 0);
        const release = Math.max(0, Number(note.bend_release_semitones) || 0);
        const releaseBeats = Math.max(0, Number(note.bend_release_beats) || 0);
        const bendX = x + Math.max(6, reach * pixels);
        const colour = "#ffc107";
        const label = (text, cx, cy) =>
          `<text x="${cx}" y="${cy}" fill="${colour}" font-size="10"
                 font-family="inherit" paint-order="stroke"
                 stroke="rgba(8,12,18,0.92)" stroke-width="3"
                 stroke-linejoin="round">${text}</text>`;

        parts.push(
          `<path d="M${x},${baseY} Q${x},${peakY} ${bendX},${peakY}" fill="none"
                 stroke="${colour}" stroke-width="1.6" stroke-linecap="round"></path>`,
          `<polygon points="${bendX - 3.4},${peakY + 3.4} ${bendX + 3.4},${peakY + 3.4} ${bendX},${peakY}"
                    fill="${colour}"></polygon>`,
          label(bendLabel(note.bend_semitones), bendX + 5, peakY - 3)
        );
        if (release > 0 && releaseBeats > 0) {
          // The release completes at releaseBeats from the note start.
          const endX = x + Math.max(bendX - x + 8, releaseBeats * pixels);
          parts.push(
            `<path d="M${bendX},${peakY} Q${endX},${peakY} ${endX},${baseY}" fill="none"
                   stroke="${colour}" stroke-width="1.6" stroke-linecap="round"></path>`,
            `<polygon points="${endX - 3.4},${baseY - 3.4} ${endX + 3.4},${baseY - 3.4} ${endX},${baseY}"
                      fill="${colour}"></polygon>`,
            label(bendLabel(release), endX + 5, baseY - 3)
          );
        }
      }
    }

    // Start marker: where Space/R playback begins. Distinct from the gold
    // playhead so the "play from" position is always visible.
    {
      const startX = noteX(state.playStartBeat || 0);
      parts.push(
        `<line id="tabStartMarker" x1="${startX}" y1="${TOP - 14}" x2="${startX}"
               y2="${stringY(STRING_ROWS - 1) + 16}" stroke="#4fd1c5" stroke-width="1.5"
               stroke-dasharray="4 3"></line>`
      );
    }

    // Playhead: the same gold line the game draws ahead of the notes. It is
    // last in the SVG, so it is painted over every note, and moved by
    // movePlayhead() without re-rendering the grid.
    parts.push(
      `<line id="tabPlayhead" x1="0" y1="${TOP - 16}" x2="0" y2="${stringY(STRING_ROWS - 1) + 18}"
             stroke="#ffc107" stroke-width="2" style="display:none"></line>`
    );

    el.svg.setAttribute("width", String(Math.round(width)));
    el.svg.setAttribute("height", String(Math.round(height)));
    el.svg.setAttribute("viewBox", `0 0 ${Math.round(width)} ${Math.round(height)}`);
    el.svg.innerHTML = parts.join("");
    if (state.lastPlayheadBeat != null) movePlayhead(state.lastPlayheadBeat);

    syncToolbar();
    updateFooter();
  }

  function updateFooter() {
    const el = state.elements;
    if (!el.stats) return;
    const chart = state.chart;
    if (!chart) {
      el.stats.textContent = "";
      el.tuning.textContent = "";
      return;
    }
    const total = chart.notes.length;
    const dead = chart.notes.filter((note) => note.dead).length;
    // A tie head is written (and printed by Guitar Pro) but not a new attack:
    // the game does not score it, so it must not count as a scoring note.
    const tied = chart.notes.filter((note) => note.tied && !note.dead).length;
    const bars = Math.max(1, Math.ceil(totalBeats() / beatsPerMeasure()));
    el.stats.textContent = `тактов: ${bars} · ${total} нот (${tied} тие)`
      + ` · ${total - dead - tied} в скоринге · ${dead} dead`
      + (state.readinessText ? ` · ${state.readinessText}` : "");
    el.revision.textContent = `revision ${state.revision} · song v${state.songVersion}${state.dirty ? " · не сохранено" : ""}`;

    // Original tuning of the imported Guitar Pro chart, high E first. It is
    // informational: the game fits the chart to the player's own tuning.
    const tuning = Array.isArray(chart.tuning) ? chart.tuning : [];
    const names = tuning.map(noteName);
    const key = tuning.join(",");
    const presets = {
      "64,59,55,50,45,40": "Standard",
      "64,59,55,50,45,38": "Drop D",
      "63,58,54,49,44,39": "Eb Standard",
      "62,57,53,48,43,38": "D Standard",
      "62,57,55,50,45,38": "DADGAD",
      "62,59,55,50,43,38": "Open G",
      "62,57,54,50,45,38": "Open D",
      "64,59,56,52,47,40": "Open E",
    };
    const name = presets[key] || names.join(" ") || "—";
    el.tuning.textContent = `Строй: ${name} (${names.join(" ") || "—"})`
      + (Number(chart.capo) > 0 ? ` · Capo ${Number(chart.capo)}` : "");
  }

  /** Readiness of the song (MIDI + audio for its ``audio_mode``).
   * The PUT response carries only the chart, so the editor asks the song detail
   * once after a save: publishing still depends on the audio files. */
  async function refreshReadiness() {
    try {
      const response = await api(`/admin/songs/${state.songId}`);
      if (!response.ok) return;
      const body = await response.json();
      state.songDurationSeconds = Number(body.duration_seconds) || 0;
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

  /** Rebuild the string <select> from the chart tuning.
   * Called from every render, but it only touches the DOM when the labels
   * changed, so the focused <select> is not re-created on each edit. */
  function renderStringOptions() {
    const el = state.elements;
    if (!el.string) return;
    const labels = stringLabels();
    const key = labels.join(" ");
    if (el.string.dataset.tuningKey === key) return;
    const previous = el.string.value;
    el.string.dataset.tuningKey = key;
    el.string.innerHTML = labels.map(
      (name, index) =>
        `<option value="${index}">${index + 1} (${escapeHtml(name)})</option>`
    ).join("");
    if (previous) el.string.value = previous;
  }

  function syncToolbar() {
    const el = state.elements;
    const note = selectedNote();
    renderStringOptions();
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

    const effects = note && Array.isArray(note.effects) ? note.effects : [];
    el.effectsGroup.querySelectorAll("button[data-effect]").forEach((button) => {
      button.classList.toggle("active", effects.includes(button.dataset.effect));
      button.disabled = !note;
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
    // Both views share the same beat scale, so zooming keeps them aligned.
    render();
    drawTimeline();
    if (state.timeline.transport && state.lastPlayheadBeat != null) {
      movePlayhead(state.lastPlayheadBeat);
    }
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
    const chainEnds = tieChainEnds(notes);
    let best = null;
    let bestDistance = Infinity;
    for (const note of notes) {
      // A tie head lives inside the capsule of the attack it continues: it is
      // never selected on its own, a click anywhere in the chain picks the
      // attack.
      if (note.tied) continue;
      const nx = noteX(note.start_beat);
      const ny = stringY(Math.max(0, Math.min(5, note.string)));
      const end = chainEnds.get(note) ?? (
        Number(note.start_beat) + (Number(note.duration_beats) || 0)
      );
      const width = Math.max(
        NOTE_RADIUS * 2,
        (end - Number(note.start_beat)) * pixelsPerBeat()
      );
      const insideBody = Math.abs(ny - y) <= NOTE_RADIUS
        && x >= nx - NOTE_RADIUS
        && x <= nx - NOTE_RADIUS + width;
      if (!insideBody) continue;
      const distance = Math.abs(nx - x);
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

    // Empty staff: in Add mode a click adds a note; in Play mode it moves the
    // start position (a click during playback parks the transport there).
    if (point.x < LEFT - 10 || point.y < TOP - STRING_GAP / 2) return;
    const beat = snapBeat((point.x - LEFT) / pixelsPerBeat());

    if (!state.addMode) {
      setPlayStart(beat);
      return;
    }

    const string = Math.max(
      0,
      Math.min(5, Math.round((point.y - TOP) / STRING_GAP))
    );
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
    const drag = state.drag;
    if (!drag) return;
    state.drag = null;
    try {
      state.elements.svg.releasePointerCapture(event.pointerId);
    } catch (error) {
      /* the pointer may already be released */
    }

    // A click on a note (no drag) also moves the playhead/start marker there,
    // so Space plays from that note. Add mode keeps clicks for editing only.
    if (event.type === "pointerup" && !drag.moved && !state.addMode) {
      const note = noteById(drag.id);
      if (note) setPlayStart(Number(note.start_beat) || 0);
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
      effects: [],
      slide_direction: null,
      slide_target_fret: null,
      bend_semitones: 0,
      bend_reach_beats: 0,
      dead: false,
      // A note drawn by hand is an attack; ties only come from the file.
      tied: false,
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
    // The tie heads of the chain keep the same string and fret as the attack
    // they continue, otherwise the chain would be split into two notes.
    const heads = note.tied ? [] : chainTiedHeads(note);
    note.fret = fret;
    for (const head of heads) head.fret = fret;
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
    state.drag = null;
    markDirty();
    // The tab grid and the timeline's TABS lane read the same chart: both have
    // to drop the note. The playhead position is kept (render() re-applies
    // state.lastPlayheadBeat) and the scroll offset is not touched.
    render();
    drawTimeline();
  }

  /** Throw away every note of the imported/edited chart, keeping the song and
   * its files. In-memory only: the Save button is what persists it (the PUT
   * accepts an empty ``notes`` array and regenerates a note-less MIDI). */
  function clearChart() {
    const chart = state.chart;
    if (!chart) return;
    if (!chart.notes.length) {
      toast("Чарт уже пуст");
      return;
    }
    const confirmed = window.confirm(
      `Убрать все ноты из чарта (${chart.notes.length})?\n\n`
      + "Песня и её файлы останутся на месте. Запись произойдёт только по кнопке «Сохранить»."
    );
    if (!confirmed) return;
    stopAllAudio();
    chart.notes = [];
    state.selectedId = null;
    state.drag = null;
    state.playStartBeat = 0;
    state.pausedBeat = null;
    state.pausedKind = null;
    markDirty();
    render();
    drawTimeline();
    setTimelineStatus("чарт очищен — нажмите «Сохранить»");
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

    // Preview is exclusive with the chart transport: never layer the full mix
    // over the stems/guitar. stopAllAudio() also stops a previous preview.
    stopAllAudio();
    // Any stop (Space, Stop, the transport starting) invalidates this preview
    // while it downloads, so the two can never play at the same time.
    const token = transportToken;

    try {
      const detail = await api(`/admin/songs/${state.songId}`);
      if (transportToken !== token) return;
      if (!detail.ok) return;
      const body = await detail.json();
      if (transportToken !== token) return;
      const url = body.preview_url;
      if (!url) {
        el.alert.textContent = "Preview Song не загружен: добавьте его в „Файлах“ песни.";
        el.alert.hidden = false;
        return;
      }
      const response = await fetch(url, { headers: authHeaders() });
      if (transportToken !== token) return;
      if (!response.ok) {
        throw new Error(`Не удалось загрузить Preview (${response.status})`);
      }
      const blob = await response.blob();
      if (transportToken !== token) return;
      previewObjectUrl = URL.createObjectURL(blob);
      previewAudio = new Audio(previewObjectUrl);
      previewAudio.addEventListener("ended", stopPreview, { once: true });
      await previewAudio.play();
      if (!previewAudio) return; // stopped while play() was pending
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
      el.tuning.textContent = "";
      await loadSongDetail();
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
    await loadSongDetail();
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
      // The grid length follows the audio; the chart carries it so the game can
      // show the outro bars after the last note.
      body.total_beats = totalBeats();
      // Initial per-role mix. Send the full map so a reload is deterministic.
      body.audio_volumes = {};
      for (const role of AUDIO_VOLUME_ROLES) {
        body.audio_volumes[role] = chartVolume(role);
      }
      // Lane start offsets (0..64 beats); the tabs/scoring never move with it.
      body.audio_offsets = {};
      for (const role of AUDIO_VOLUME_ROLES) {
        body.audio_offsets[role] = chartOffset(role);
      }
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
  // Audio: shared context, guitar sampler (FreePats SFZ bank) and DAW timeline
  // -------------------------------------------------------------------------
  const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const CLIENT_ASSETS = "/api/v1/client-assets";
  //: Gray used for every dead-note X (chart, timeline, game). Must stay legible
  //: on the dark note circle, so the circle behind it is darkened instead.
  const DEAD_NOTE_GRAY = "#9aa3ad";

  const Audio = {
    ctx: null,
    master: null,
    //: Dedicated sampler output: the toolbar «Гитара» button stays audible
    //: even when the timeline volume slider is low. It is not the stem mix.
    samplerGain: null,
    //: Metronome output: editor-only, independent of the timeline volume.
    metronomeGain: null,
    noise: null,
    volume: 0.8,
  };

  function audioContext() {
    if (!Audio.ctx) {
      const Ctor = window.AudioContext || window.webkitAudioContext;
      if (!Ctor) throw new Error("браузер не поддерживает Web Audio");
      Audio.ctx = new Ctor();
      Audio.master = Audio.ctx.createGain();
      Audio.master.gain.value = Audio.volume;
      Audio.master.connect(Audio.ctx.destination);
      Audio.samplerGain = Audio.ctx.createGain();
      Audio.samplerGain.gain.value = 0.9;
      Audio.samplerGain.connect(Audio.ctx.destination);
      Audio.metronomeGain = Audio.ctx.createGain();
      Audio.metronomeGain.gain.value = 1.0;
      Audio.metronomeGain.connect(Audio.ctx.destination);
    }
    if (Audio.ctx.state === "suspended") {
      Audio.ctx.resume().catch(() => {});
    }
    return Audio.ctx;
  }

  /** Playback paths must not schedule into a suspended context: await the
      resume and fail loudly if the browser still blocks audio. */
  async function ensureAudioRunning() {
    const ctx = audioContext();
    if (ctx.state !== "running") {
      try {
        await ctx.resume();
      } catch (error) {
        /* fall through to the state check */
      }
    }
    if (ctx.state !== "running") {
      throw new Error("браузер заблокировал звук — нажмите Play ещё раз");
    }
    return ctx;
  }

  function setMasterVolume(value) {
    Audio.volume = Math.max(0, Math.min(1, Number(value) || 0));
    if (Audio.master) Audio.master.gain.value = Audio.volume;
  }

  // --- Metronome (editor only) -------------------------------------------
  const METRONOME_STORAGE = "gb.tabEditor.metronome";
  const METRONOME_VOLUME_STORAGE = "gb.tabEditor.metronomeVolume";

  const Metronome = {
    enabled: false,
    volume: 0.5,
    buffer: null,
    loading: null,
    timer: 0,
    nextBeat: 0,
    transport: null,
    secondsForBeat: null,
    fromSeconds: 0,
    beatsPerBar: 4,
    url: "",
  };

  function updateMetronomeUi() {
    const el = state.elements;
    if (el.tlMetronome) {
      el.tlMetronome.classList.toggle("active", Metronome.enabled);
      el.tlMetronome.setAttribute("aria-pressed", Metronome.enabled ? "true" : "false");
    }
    if (el.tlMetronomeVolume) {
      el.tlMetronomeVolume.value = String(Math.round(Metronome.volume * 100));
    }
  }

  async function ensureMetronomeSample() {
    if (Metronome.buffer) return Metronome.buffer;
    if (Metronome.loading) return Metronome.loading;

    Metronome.loading = (async () => {
      const response = await fetch(`${CLIENT_ASSETS}/manifest`, {
        headers: authHeaders(),
      });
      if (!response.ok) throw new Error(`манифест ${response.status}`);
      const manifest = await response.json();
      const files = Array.isArray(manifest.files) ? manifest.files : [];
      const pick = (name) => files.find((file) => file.path === name);
      const file = pick("metronome/wooden-metronome-click.wav")
        || pick("metronome/light-clicking-perc.wav");
      if (!file) throw new Error("клик метронома не найден в банке");

      const data = await fetchClientAsset(file.path, false);
      Metronome.buffer = await audioContext().decodeAudioData(data);
      Metronome.url = file.path;
      setTimelineStatus(`метроном: ${file.path}`);
      return Metronome.buffer;
    })()
      .catch((error) => {
        setTimelineStatus(`метроном: синтез клика (${error.message})`, true);
        return null;
      })
      .finally(() => {
        Metronome.loading = null;
      });

    return Metronome.loading;
  }

  function playMetronomeClick(time, accent) {
    const ctx = audioContext();
    const gain = ctx.createGain();
    const level = (accent ? 0.75 : 0.45) * Metronome.volume;

    if (Metronome.buffer) {
      const source = ctx.createBufferSource();
      source.buffer = Metronome.buffer;
      gain.gain.value = level;
      source.connect(gain).connect(Audio.metronomeGain);
      source.start(time);
      return;
    }

    // Labelled fallback: a short synthesized click if the WAV cannot load.
    const osc = ctx.createOscillator();
    osc.type = "square";
    osc.frequency.value = accent ? 1568 : 1046;
    gain.gain.setValueAtTime(level, time);
    gain.gain.exponentialRampToValueAtTime(0.001, time + 0.04);
    osc.connect(gain).connect(Audio.metronomeGain);
    osc.start(time);
    osc.stop(time + 0.05);
  }

  /** 25 ms lookahead scheduler; clicks sit on chart beats, the first beat of
      each bar is accented. Tempo changes use the chart's secondsForBeat. */
  function startMetronome(transport) {
    stopMetronome();
    if (!Metronome.enabled || !state.chart || !transport) return;

    const ctx = audioContext();
    const secondsForBeat = makeBeatToSeconds(state.chart);
    const from = Math.max(0, Number(transport.fromBeat) || 0);

    Metronome.transport = transport;
    Metronome.secondsForBeat = secondsForBeat;
    Metronome.fromSeconds = secondsForBeat(from);
    Metronome.beatsPerBar = beatsPerMeasure();
    Metronome.nextBeat = Math.ceil(from - 1e-6);

    Metronome.timer = window.setInterval(() => {
      if (!Metronome.transport || !Metronome.transport.playing) {
        stopMetronome();
        return;
      }

      const now = ctx.currentTime;
      const horizon = now + 0.2;

      for (let guard = 0; guard < 64; guard += 1) {
        const beat = Metronome.nextBeat;
        const when = Metronome.transport.startAt
          + secondsForBeat(beat) - Metronome.fromSeconds;
        if (when > horizon) break;

        if (when >= now - 0.05) {
          const barPos = beat / Metronome.beatsPerBar;
          const accent = Math.abs(barPos - Math.round(barPos)) < 1e-6;
          playMetronomeClick(Math.max(now + 0.005, when), accent);
        }
        Metronome.nextBeat += 1;
      }
    }, 25);
  }

  function stopMetronome() {
    if (Metronome.timer) {
      window.clearInterval(Metronome.timer);
      Metronome.timer = 0;
    }
    Metronome.transport = null;
  }

  function setMetronomeEnabled(enabled) {
    Metronome.enabled = Boolean(enabled);
    try {
      window.localStorage.setItem(METRONOME_STORAGE, Metronome.enabled ? "1" : "0");
    } catch (error) {
      /* storage may be unavailable */
    }
    updateMetronomeUi();

    if (!Metronome.enabled) {
      stopMetronome();
      return;
    }

    ensureMetronomeSample().finally(() => {
      if (state.timeline.transport) startMetronome(state.timeline.transport);
    });
  }

  function setMetronomeVolume(value) {
    Metronome.volume = Math.max(0, Math.min(1, Number(value) || 0));
    try {
      window.localStorage.setItem(METRONOME_VOLUME_STORAGE, String(Metronome.volume));
    } catch (error) {
      /* storage may be unavailable */
    }
  }

  /** Tempo map of the chart: [{beat, bpm}], always starting at beat 0. */
  function chartTempoMap(chart) {
    const changes = (chart && Array.isArray(chart.tempo_changes) ? chart.tempo_changes : [])
      .map((item) => ({ beat: Math.max(0, Number(item.beat) || 0), bpm: Number(item.bpm) }))
      .filter((item) => Number.isFinite(item.bpm) && item.bpm > 0)
      .sort((a, b) => a.beat - b.beat);

    const fallback = Number(chart && chart.tempo) > 0 ? Number(chart.tempo) : 120;
    if (!changes.length) return [{ beat: 0, bpm: fallback }];
    if (changes[0].beat > 0) changes.unshift({ beat: 0, bpm: fallback });
    return changes;
  }

  function makeBeatToSeconds(chart) {
    const changes = chartTempoMap(chart);
    const first = changes[0];
    return (beat) => {
      let seconds = 0;
      // A negative audio offset asks for the seconds before beat 0. The tempo
      // map starts at beat 0, so extrapolate backwards with the first tempo
      // instead of returning 0 (which would drop the lead-in trim).
      if (beat < first.beat) {
        return ((beat - first.beat) * 60) / first.bpm;
      }
      for (let i = 0; i < changes.length; i += 1) {
        const start = changes[i].beat;
        const next = i + 1 < changes.length ? changes[i + 1].beat : Infinity;
        if (beat <= start) break;
        const end = Math.min(beat, next);
        seconds += ((end - start) * 60) / changes[i].bpm;
        if (beat <= next) break;
      }
      return seconds;
    };
  }

  function makeSecondsToBeat(chart) {
    const changes = chartTempoMap(chart);
    return (seconds) => {
      let remaining = Math.max(0, seconds);
      for (let i = 0; i < changes.length; i += 1) {
        const start = changes[i].beat;
        const next = i + 1 < changes.length ? changes[i + 1].beat : Infinity;
        const span = next === Infinity
          ? Infinity
          : ((next - start) * 60) / changes[i].bpm;
        if (span === Infinity || remaining <= span) {
          return start + (remaining * changes[i].bpm) / 60;
        }
        remaining -= span;
      }
      return changes[changes.length - 1].beat;
    };
  }

  function joinAssetPath(dir, sample) {
    const parts = `${dir || ""}${sample || ""}`.split("/");
    const out = [];
    for (const part of parts) {
      if (!part || part === ".") continue;
      if (part === "..") {
        out.pop();
        continue;
      }
      out.push(part);
    }
    return out.join("/");
  }

  async function fetchClientAsset(path, asText) {
    const response = await fetch(
      `${CLIENT_ASSETS}/file?path=${encodeURIComponent(path)}`,
      { headers: authHeaders() }
    );
    if (!response.ok) {
      throw new Error(`файл банка ${path}: ${response.status}`);
    }
    return asText ? response.text() : response.arrayBuffer();
  }

  const GuitarSampler = {
    regions: [],
    map: new Array(128).fill(null),
    buffers: new Map(),
    sfzPath: "",
    ready: false,
    loading: null,
    sources: [],
    timer: 0,
    //: Recorded string-snap for dead notes, or null when it is missing and the
    //: noise fallback is used.
    deadPath: "",
    deadBuffer: null,
    deadTried: false,

    async ensure() {
      if (this.ready) return this;
      if (this.loading) {
        await this.loading;
        return this;
      }
      this.loading = this.load();
      try {
        await this.loading;
      } finally {
        this.loading = null;
      }
      return this;
    },

    async load() {
      setBackgroundStatus("банк гитары: загрузка…");
      const response = await fetch(`${CLIENT_ASSETS}/manifest`, {
        headers: authHeaders(),
      });
      if (!response.ok) {
        throw new Error(`манифест банка: ${response.status}`);
      }
      const manifest = await response.json();
      const files = Array.isArray(manifest.files) ? manifest.files : [];
      const sfzFiles = files.filter(
        (item) => typeof item.path === "string" && item.path.toLowerCase().endsWith(".sfz")
      );
      // The app prefers the compact "small" bank when both variants exist.
      const sfz = sfzFiles.find((item) => item.path.toLowerCase().includes("small"))
        || sfzFiles[0];
      if (!sfz) throw new Error("в банке нет .sfz");

      // The dead-note (X) sound ships next to the bank.
      const dead = files.find(
        (item) => typeof item.path === "string"
          && item.path.toLowerCase().endsWith("dead-note.mp3")
      );
      this.deadPath = dead ? dead.path : "";

      const text = await fetchClientAsset(sfz.path, true);
      const regions = this.parseSfz(text, sfz.path);
      if (!regions.length) throw new Error("SFZ не содержит регионов");

      this.regions = regions;
      this.sfzPath = sfz.path;
      this.map.fill(null);

      // Same rule as the JUCE app: among the regions whose lokey..hikey covers
      // the note, take the one with the nearest root key.
      for (let midi = 0; midi < 128; midi += 1) {
        let best = null;
        let bestDistance = 1000;
        for (const region of this.regions) {
          if (midi < region.low || midi > region.high) continue;
          const distance = Math.abs(midi - region.root);
          if (distance < bestDistance) {
            bestDistance = distance;
            best = region;
          }
        }
        this.map[midi] = best;
      }

      this.ready = this.map.some(Boolean);
      if (this.ready) {
        setBackgroundStatus(`банк: ${sfz.path}, ${this.regions.length} регионов`);
      } else {
        setTimelineStatus("банк гитары: нет пригодных регионов", true);
      }
      return this;
    },

    parseSfz(text, sfzPath) {
      const regions = [];
      const dir = sfzPath.includes("/")
        ? sfzPath.slice(0, sfzPath.lastIndexOf("/") + 1)
        : "";
      let groupLooping = false;
      let current = null;

      for (const rawLine of String(text).split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line || line.startsWith("//")) continue;

        if (/^<group>/i.test(line)) {
          groupLooping = false;
          current = null;
          continue;
        }
        if (/^<region>/i.test(line)) {
          current = {
            samplePath: "",
            root: 60,
            low: 0,
            high: 127,
            looping: groupLooping,
          };
          regions.push(current);
          continue;
        }
        if (line.startsWith("<") && !current) continue;

        for (const token of line.split(/\s+/)) {
          const eq = token.indexOf("=");
          if (eq < 0) continue;
          const key = token.slice(0, eq).trim();
          const value = token.slice(eq + 1).trim().replace(/^"|"$/g, "");

          if (key === "loop_mode") {
            groupLooping = value === "loop_continuous";
            if (current) current.looping = groupLooping;
            continue;
          }
          if (!current) continue;

          if (key === "sample") current.sample = value;
          else if (key === "pitch_keycenter" || key === "key") current.root = parseInt(value, 10);
          else if (key === "lokey") current.low = parseInt(value, 10);
          else if (key === "hikey") current.high = parseInt(value, 10);
        }
      }

      return regions
        .filter((region) => typeof region.sample === "string" && region.sample.length)
        .map((region) => ({
          samplePath: joinAssetPath(dir, region.sample),
          root: Number.isFinite(region.root) ? Math.max(0, Math.min(127, region.root)) : 60,
          low: Number.isFinite(region.low) ? Math.max(0, Math.min(127, region.low)) : 0,
          high: Number.isFinite(region.high) ? Math.max(0, Math.min(127, region.high)) : 127,
          looping: Boolean(region.looping),
        }));
    },

    noteMidi(chart, note) {
      const tuning = Array.isArray(chart.tuning) ? chart.tuning : [];
      const open = Number(tuning[note.string]);
      const base = Number.isFinite(open) ? open : 60;
      return Math.max(0, Math.min(127, base + (Number(note.fret) || 0) + (Number(chart.capo) || 0)));
    },

    regionFor(midi) {
      if (midi < 0 || midi > 127) return null;
      return this.map[midi] || null;
    },

    async loadRegion(region) {
      if (this.buffers.has(region.samplePath)) return this.buffers.get(region.samplePath);
      const data = await fetchClientAsset(region.samplePath, false);
      const buffer = await audioContext().decodeAudioData(data);
      this.buffers.set(region.samplePath, buffer);
      return buffer;
    },

    /** Decode every sample the chart needs, before the transport starts. */
    async preload(chart) {
      await this.ensure();
      const needed = new Map();
      let hasDead = false;
      for (const note of chart.notes) {
        if (note.dead || note.technique === "dead") {
          hasDead = true;
          continue;
        }
        const region = this.regionFor(this.noteMidi(chart, note));
        if (region) needed.set(region.samplePath, region);
      }
      for (const region of needed.values()) {
        await this.loadRegion(region);
      }
      if (hasDead) await this.loadDeadSample();
      setBackgroundStatus(
        `банк: ${this.sfzPath}, регионов: ${this.regions.length}, сэмплов: ${needed.size}`
      );
    },

    async loadDeadSample() {
      if (this.deadBuffer || this.deadTried) return;
      this.deadTried = true;

      if (!this.deadPath) {
        setBackgroundStatus("семпл X не найден в банке — короткий щелчок");
        return;
      }

      try {
        const data = await fetchClientAsset(this.deadPath, false);
        this.deadBuffer = await audioContext().decodeAudioData(data);
      } catch (error) {
        setTimelineStatus("семпл X не загрузился — короткий щелчок", true);
      }
    },

    /** Schedules the whole guitar line at an absolute AudioContext time,
        starting at ``fromBeat`` (seek). Notes already sounding at the seek
        point are skipped: a sample cannot be entered mid-attack.
        ``gainScale`` lets the editor layer the sampler under the stems at a
        lower level so the recorded guitar is not doubled at full volume. */
    playChart(chart, startTime, fromBeat, gainScale) {
      const ctx = audioContext();
      this.stop();
      const scale = Number.isFinite(gainScale)
        ? Math.max(0, Math.min(1, gainScale))
        : 1;

      const secondsForBeat = makeBeatToSeconds(chart);
      const from = Math.max(0, Number(fromBeat) || 0);
      const fromSeconds = secondsForBeat(from);
      const notes = chart.notes
        .slice()
        .sort((a, b) => a.start_beat - b.start_beat);
      let lastEnd = startTime;

      // A tied head is not a new attack: it extends the sound of the note it
      // continues, exactly like the rendered MIDI. Collect the tie chains
      // first, then schedule only the attacks.
      const tieEnds = tieChainEnds(notes);
      // Slides are one continuous sound as well: the note a slide lands on is
      // not struck, the gliding source keeps sounding it (client 2.0.39).
      const { landings: slideLandings, arrivals: slideArrivals } = slidePairs(notes);

      for (const note of notes) {
        if (note.tied) continue; // continues the previous sound, no new strike
        const arrivalOf = slideArrivals.get(note);
        if (arrivalOf && (Number(arrivalOf.start_beat) || 0) >= from - 1e-6) {
          // The source of this landing is part of this playback, so it is
          // already sounding the note. Starting in the middle of a slide must
          // not silence the note playback starts from, hence the check above.
          continue;
        }
        const startBeat = Number(note.start_beat) || 0;
        let durationBeats = Number(note.duration_beats) || 0.25;
        const tiedEnd = tieEnds.get(note);
        if (tiedEnd != null) {
          durationBeats = Math.max(durationBeats, tiedEnd - startBeat);
        }
        // The glide completes by the end of the source note and then holds; the
        // sample itself keeps ringing through the landing note, which produces
        // no attack of its own.
        const slideBeats = durationBeats;
        const landing = slideLandings.get(note);
        if (landing) {
          const landingStart = Number(landing.start_beat) || 0;
          let landingEnd = landingStart + (Number(landing.duration_beats) || 0.25);
          const landingChainEnd = tieEnds.get(landing);
          if (landingChainEnd != null) {
            landingEnd = Math.max(landingEnd, landingChainEnd);
          }
          durationBeats = Math.max(durationBeats, landingEnd - startBeat);
        }
        if (startBeat + durationBeats <= from + 1e-6) continue;
        if (startBeat < from - 1e-6) continue;

        const dead = Boolean(note.dead) || note.technique === "dead";
        const midi = this.noteMidi(chart, note);
        const t = startTime + secondsForBeat(startBeat) - fromSeconds;
        const duration = Math.max(
          0.05,
          secondsForBeat(startBeat + durationBeats) - secondsForBeat(startBeat)
        );

        if (dead) {
          this.playDead(t, duration, scale);
          lastEnd = Math.max(lastEnd, t + Math.min(0.16, duration));
          continue;
        }

        const region = this.regionFor(midi);
        if (!region) continue;
        const buffer = this.buffers.get(region.samplePath);
        if (!buffer) continue;

        const source = ctx.createBufferSource();
        source.buffer = buffer;

        const baseRate = Math.pow(2, (midi - region.root) / 12);
        source.playbackRate.setValueAtTime(baseRate, t);

        // Slide: glide from this pitch to the landing note's **own** pitch and
        // hold there. The interval is measured on the destination note, not on
        // ``slide_target_fret`` (they differ when the landing uses a different
        // string/fret spelling); without a landing the fret difference is the
        // best available answer. A slide never comes back down — only a bend
        // can release.
        if (note.technique === "slide") {
          const target = Number(note.slide_target_fret);
          const semis = landing
            ? this.noteMidi(chart, landing) - midi
            : (Number.isFinite(target) ? target - Number(note.fret) : 0);
          if (Math.abs(semis) > 0.01) {
            const reach = Math.max(
              0.02,
              secondsForBeat(startBeat + slideBeats) - secondsForBeat(startBeat)
            );
            source.playbackRate.linearRampToValueAtTime(
              baseRate * Math.pow(2, semis / 12),
              t + reach
            );
          }
        } else if (Number(note.bend_semitones) >= 0.5) {
          const semis = Number(note.bend_semitones);
          const reachBeats = Number(note.bend_reach_beats) || 0;
          if (reachBeats > 0.01) {
            const reach = Math.max(
              0.02,
              secondsForBeat((Number(note.start_beat) || 0) + reachBeats)
                - secondsForBeat(Number(note.start_beat) || 0)
            );
            source.playbackRate.linearRampToValueAtTime(
              baseRate * Math.pow(2, semis / 12),
              t + reach
            );
          } else {
            // Pre-bend: already at the target when the note starts.
            source.playbackRate.setValueAtTime(
              baseRate * Math.pow(2, semis / 12),
              t
            );
          }
        }

        const gain = ctx.createGain();
        let level = 0.42 * (Number(note.velocity) > 0 ? Number(note.velocity) / 127 : 0.8);
        level *= scale;
        const legato = note.technique === "hammer_on" || note.technique === "pull_off";
        if (legato) level *= 0.55; // softer fretting-hand attack

        const end = t + duration;
        if (legato) {
          gain.gain.setValueAtTime(0.0001, t);
          gain.gain.linearRampToValueAtTime(level, t + 0.012);
        } else {
          gain.gain.setValueAtTime(level, t);
        }
        if (end - 0.06 > t + 0.02) {
          gain.gain.setValueAtTime(level, end - 0.06);
        }
        gain.gain.linearRampToValueAtTime(0.0001, end);

        source.connect(gain).connect(Audio.samplerGain);
        source.start(t);
        source.stop(end + 0.02);
        this.sources.push(source);
        lastEnd = Math.max(lastEnd, end);
      }

      // The guitar-only button returns to "play" even if stop() is never hit.
      const seconds = Math.max(0, lastEnd - ctx.currentTime) + 0.2;
      this.timer = window.setTimeout(() => {
        this.sources.length = 0;
        const button = state.elements.play;
        if (button) button.classList.remove("active");
      }, seconds * 1000);
    },

    playDead(time, duration, gainScale) {
      const ctx = audioContext();
      const scale = Number.isFinite(gainScale)
        ? Math.max(0, Math.min(1, gainScale))
        : 1;

      // The recorded string-snap is the real X sound; the noise burst below is
      // only a clearly-announced fallback when the sample is unavailable.
      if (this.deadBuffer) {
        const source = ctx.createBufferSource();
        source.buffer = this.deadBuffer;
        const gain = ctx.createGain();
        const end = time + Math.min(
          this.deadBuffer.duration,
          Math.max(0.08, Math.min(0.4, duration))
        );
        gain.gain.setValueAtTime(0.5 * scale, time);
        gain.gain.linearRampToValueAtTime(0.0001, end);
        source.connect(gain).connect(Audio.samplerGain);
        source.start(time);
        source.stop(end + 0.02);
        this.sources.push(source);
        return;
      }

      if (!Audio.noise) {
        const length = Math.floor(ctx.sampleRate * 0.2);
        const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
        const data = buffer.getChannelData(0);
        for (let i = 0; i < length; i += 1) data[i] = Math.random() * 2 - 1;
        Audio.noise = buffer;
      }

      const source = ctx.createBufferSource();
      source.buffer = Audio.noise;
      const filter = ctx.createBiquadFilter();
      filter.type = "bandpass";
      filter.frequency.value = 190;
      filter.Q.value = 1.1;
      const gain = ctx.createGain();
      const end = time + Math.min(0.16, Math.max(0.05, duration));
      gain.gain.setValueAtTime(0.26 * scale, time);
      gain.gain.exponentialRampToValueAtTime(0.001, end);
      source.connect(filter).connect(gain).connect(Audio.samplerGain);
      source.start(time);
      source.stop(end + 0.02);
      this.sources.push(source);
    },

    stop() {
      if (this.timer) {
        window.clearTimeout(this.timer);
        this.timer = 0;
      }
      for (const source of this.sources) {
        try {
          source.stop(0);
        } catch (error) {
          /* already stopped */
        }
      }
      this.sources.length = 0;
    },
  };

  // --- DAW timeline -------------------------------------------------------
  const TL = {
    rulerH: 24,
    laneH: 56,
    gap: 4,
    tabsH: 48,
    rightPad: 24,
  };

  function timelineAudioBeats() {
    const chart = state.chart;
    const bpm = chart && Number(chart.tempo) > 0 ? Number(chart.tempo) : 120;
    let beats = 0;
    for (const buffer of state.timeline.buffers.values()) {
      beats = Math.max(beats, (buffer.duration * bpm) / 60);
    }
    return beats;
  }

  function timelineTotalBeats() {
    // One source of truth for the tab grid, the ruler, the waveform end line
    // and click-seek: audio length and chart length together.
    return totalBeats();
  }

  function timelineLaneTop(index) {
    return TL.rulerH + index * (TL.laneH + TL.gap);
  }

  function timelineTabsTop() {
    return TL.rulerH + state.timeline.lanes.length * (TL.laneH + TL.gap);
  }

  function peaksFor(key, buffer, buckets) {
    const cacheKey = `${key}:${buckets}`;
    if (state.timeline.peaksCache && state.timeline.peaksCache.has(cacheKey)) {
      return state.timeline.peaksCache.get(cacheKey);
    }
    const data = buffer.getChannelData(0);
    const raw = new Float32Array(buckets);
    const stride = Math.max(1, Math.floor(data.length / (buckets * 64)));

    for (let i = 0; i < buckets; i += 1) {
      const start = Math.floor((i * data.length) / buckets);
      const end = Math.floor(((i + 1) * data.length) / buckets);
      let peak = 0;
      for (let j = start; j < end; j += stride) {
        const value = Math.abs(data[j]);
        if (value > peak) peak = value;
      }
      raw[i] = peak;
    }

    // A stem is mastered far below full scale, so raw absolute peaks draw a
    // hairline. Normalise the envelope to its own robust maximum (99th
    // percentile, so one loud transient does not flatten the rest): the
    // loudest 1% of the lane reaches ~0.95, everything else keeps its shape.
    // Near-silence stays flat instead of being amplified into noise.
    const sorted = Array.from(raw).sort((a, b) => a - b);
    const percentile = sorted[Math.min(sorted.length - 1,
      Math.max(0, Math.floor(sorted.length * 0.99)))] || 0;

    const peaks = new Float32Array(buckets);
    if (percentile > 1.0e-4) {
      const scale = Math.min(1000, 0.95 / percentile);
      for (let i = 0; i < buckets; i += 1) {
        peaks[i] = Math.min(1, raw[i] * scale);
      }
    }

    if (!state.timeline.peaksCache) state.timeline.peaksCache = new Map();
    state.timeline.peaksCache.set(cacheKey, peaks);
    return peaks;
  }

  function noteBlockColour(note) {
    if (note.dead || note.technique === "dead") return DEAD_NOTE_GRAY;
    if (note.technique === "hammer_on" || note.technique === "pull_off") return "#7fd1ae";
    if (note.technique === "slide") return "#e0a25a";
    return "#7aa7e6";
  }

  function drawTimeline() {
    const el = state.elements;
    if (!el.tlSvg) return;

    const chart = state.chart;
    if (!chart) {
      el.tlSvg.innerHTML = "";
      el.tlLabels.innerHTML = "";
      updateStartBadge();
      return;
    }

    const lanes = state.timeline.lanes;
    const total = timelineTotalBeats();
    state.timeline.totalBeats = total;
    const bar = beatsPerMeasure();
    const px = pixelsPerBeat();
    const width = Math.max(240, total * px + TL.rightPad);
    const height = timelineTabsTop() + TL.tabsH + 8;
    const parts = [];

    // Ruler: bar numbers and beat ticks.
    for (let beat = 0; beat <= total + 0.001; beat += 1) {
      const x = beat * px;
      const isBar = Math.abs(beat % bar) < 0.001;
      parts.push(
        `<line x1="${x}" y1="${isBar ? 4 : TL.rulerH - 6}" x2="${x}" y2="${height - 4}"
               stroke="rgba(255,255,255,${isBar ? 0.16 : 0.05})" stroke-width="1"></line>`
      );
      if (isBar) {
        parts.push(
          `<text x="${x + 4}" y="14" fill="rgba(255,255,255,0.55)" font-size="10"
                 font-family="inherit">${Math.round(beat / bar) + 1}</text>`
        );
      }
    }

    // Audio lanes.
    lanes.forEach((lane, index) => {
      const top = timelineLaneTop(index);
      const mid = top + TL.laneH / 2;
      const half = TL.laneH / 2 - 2;
      parts.push(
        `<rect x="0" y="${top}" width="${width}" height="${TL.laneH}" fill="rgba(255,255,255,0.025)"></rect>`
      );

      if (!lane.file) {
        parts.push(
          `<text x="8" y="${mid + 4}" fill="rgba(255,255,255,0.35)" font-size="11"
                 font-family="inherit">аудио не загружено</text>`
        );
        return;
      }

      const buffer = lane.buffer;
      if (!buffer) {
        parts.push(
          `<text x="8" y="${mid + 4}" fill="rgba(255,255,255,0.35)" font-size="11"
                 font-family="inherit">нажмите «Играть», чтобы загрузить</text>`
        );
        return;
      }

      const key = lane.file.id || lane.file.download_url;

      // The waveform must live on the same beat scale as the tab grid and the
      // playhead: a 30-second stem is 60 beats at 120 BPM, not the whole chart.
      // Stretching it to the timeline width made it look slower than the tabs.
      const bpm = Number(chart.tempo) > 0 ? Number(chart.tempo) : 120;
      const audioBeats = (buffer.duration * bpm) / 60;
      const waveWidth = Math.max(2, audioBeats * px);
      // The lane starts where the chart says the recorded audio starts; the
      // offset never moves the tabs, the ruler or the playhead. A negative
      // offset starts left of beat 0: that lead-in is clipped by the SVG, and
      // the visible part from beat 0 is the correct portion of the buffer.
      const offsetBeats = chartOffset(lane.role);
      const startX = offsetBeats * px;

      // One bucket per ~2 px of the audio, not of the whole timeline.
      const buckets = Math.min(2000, Math.max(8, Math.floor(waveWidth / 2)));
      const peaks = peaksFor(key, buffer, buckets);
      const bucketWidth = waveWidth / buckets;

      if (startX < -0.5) {
        // Mark the clipped lead-in at the left edge instead of hiding it.
        parts.push(
          `<rect x="0" y="${top}" width="4" height="${TL.laneH}"
                 fill="rgba(255,193,7,0.35)"></rect>`
        );
      }

      if (startX > 0.5) {
        parts.push(
          `<line x1="${startX.toFixed(1)}" y1="${top}" x2="${startX.toFixed(1)}"
                 y2="${top + TL.laneH}" stroke="rgba(255,255,255,0.22)" stroke-width="1"></line>`
        );
      }

      // Dim tail after the audio ends: the lane stays visible for the rest of
      // the chart, but the waveform stops where the sound stops.
      if (startX + waveWidth < width - 1) {
        parts.push(
          `<rect x="${(startX + waveWidth).toFixed(1)}" y="${top}"
                 width="${(width - startX - waveWidth).toFixed(1)}"
                 height="${TL.laneH}" fill="rgba(0,0,0,0.22)"></rect>`
        );
        parts.push(
          `<line x1="${(startX + waveWidth).toFixed(1)}" y1="${top}"
                 x2="${(startX + waveWidth).toFixed(1)}" y2="${top + TL.laneH}"
                 stroke="rgba(255,255,255,0.16)" stroke-width="1"></line>`
        );
      }

      // Filled mirrored envelope: top edge left→right, bottom edge right→left,
      // closed. This fills the lane and reads like a DAW waveform instead of
      // the previous hairline.
      let topPath = "";
      let bottomPath = "";
      for (let i = 0; i < buckets; i += 1) {
        const amplitude = Math.max(0, Math.min(1, peaks[i])) * half;
        const x = (startX + (i + 0.5) * bucketWidth).toFixed(1);
        const topY = (mid - amplitude).toFixed(1);
        const bottomY = (mid + amplitude).toFixed(1);
        topPath += (i === 0 ? "M" : "L") + `${x},${topY}`;
        bottomPath = `L${x},${bottomY}` + bottomPath;
      }

      parts.push(
        `<line x1="${startX.toFixed(1)}" y1="${mid}" x2="${(startX + waveWidth).toFixed(1)}"
               y2="${mid}" stroke="rgba(255,255,255,0.10)" stroke-width="1"></line>`
      );
      parts.push(
        `<path d="${topPath}${bottomPath}Z" fill="#5fbf9a" fill-opacity="0.62"
               stroke="#8fe8bd" stroke-width="1.2" stroke-opacity="0.9"
               stroke-linejoin="round"></path>`
      );
    });

    // TABS lane: note blocks at their start/duration; a tie chain is one block
    // and the tied heads are not drawn again.
    const tabsTop = timelineTabsTop();
    parts.push(
      `<rect x="0" y="${tabsTop}" width="${width}" height="${TL.tabsH}"
             fill="rgba(255,193,7,0.06)" stroke="rgba(255,193,7,0.25)" stroke-width="1"></rect>`
    );
    const laneChains = tieChainEnds(
      chart.notes.slice().sort((a, b) => a.start_beat - b.start_beat)
    );
    for (const note of chart.notes) {
      if (note.tied) continue;
      const start = Number(note.start_beat) || 0;
      const end = laneChains.get(note) ?? (start + (Number(note.duration_beats) || 0.25));
      const duration = Math.max(0.25, end - start);
      const x = start * px;
      const w = Math.max(3, duration * px);
      const stringRow = Math.max(0, Math.min(5, Number(note.string) || 0));
      // The lane is tall enough for one row per string, like a compact tab.
      const h = 5;
      const y = tabsTop + 6 + stringRow * 7;
      parts.push(
        `<rect x="${x.toFixed(1)}" y="${y}" width="${w.toFixed(1)}" height="${h}" rx="1.5"
               fill="${noteBlockColour(note)}" opacity="0.9"><title>${escapeHtml(
                 `строка ${stringRow + 1}, лад ${note.fret}, такт ${Math.floor(start / bar) + 1}`
               )}</title></rect>`
      );
    }
    parts.push(
      `<text x="8" y="${tabsTop + TL.tabsH - 5}" fill="rgba(255,255,255,0.45)" font-size="10"
             font-family="inherit">ТАБЫ — потяните, чтобы сдвинуть</text>`
    );

    // Playhead (moved by the animation frame without re-rendering).
    {
      const startX = (state.playStartBeat || 0) * px;
      parts.push(
        `<line id="tlStartMarker" x1="${startX}" y1="2" x2="${startX}" y2="${height - 4}"
               stroke="#4fd1c5" stroke-width="1.5" stroke-dasharray="4 3"></line>`
      );
    }
    parts.push(
      `<line id="tlPlayhead" x1="0" y1="2" x2="0" y2="${height - 4}"
             stroke="#ffc107" stroke-width="1.5" style="display:none"></line>`
    );

    el.tlSvg.setAttribute("width", String(Math.round(width)));
    el.tlSvg.setAttribute("height", String(Math.round(height)));
    el.tlSvg.setAttribute("viewBox", `0 0 ${Math.round(width)} ${Math.round(height)}`);
    el.tlSvg.innerHTML = parts.join("");

    // Sticky labels column, one row per SVG band.
    const labelRows = [`<div class="tl-label-row" style="height:${TL.rulerH}px">ТАКТЫ</div>`];
    for (const lane of lanes) {
      const volume = Math.round(chartVolume(lane.role) * 100);
      const offset = chartOffset(lane.role);
      labelRows.push(
        `<div class="tl-label-row tl-lane-label" style="height:${TL.laneH}px">
           <span class="tl-lane-name">${escapeHtml(lane.label)}</span>
           <button type="button" class="tl-offset-reset" data-reset-offset="${escapeHtml(lane.role)}"
                   title="Сдвиг дорожки; нажмите, чтобы сбросить">${escapeHtml(formatOffset(offset))}</button>
           <input type="range" class="tl-lane-volume" min="0" max="100" step="1"
                  value="${volume}" data-volume-role="${escapeHtml(lane.role)}"
                  aria-label="Громкость ${escapeHtml(lane.label)}">
           <span class="tl-lane-value">${volume}%</span>
         </div>`
      );
    }
    labelRows.push(`<div class="tl-label-row" style="height:${TL.tabsH}px">ТАБЫ</div>`);
    el.tlLabels.innerHTML = labelRows.join("");

    updateStartBadge();
  }

  function updateStartBadge() {
    const el = state.elements;
    if (!el.tlStart) return;
    if (!state.chart || !state.chart.notes.length) {
      el.tlStart.textContent = "Старт: такт 1 • доля 1";
      return;
    }
    const bar = beatsPerMeasure();
    let first = Infinity;
    for (const note of state.chart.notes) {
      first = Math.min(first, Number(note.start_beat) || 0);
    }
    if (!Number.isFinite(first)) first = 0;
    const barIndex = Math.floor(first / bar) + 1;
    const beatInBar = Math.round((first % bar) * 100) / 100 + 1;
    el.tlStart.textContent = `Старт: такт ${barIndex} • доля ${beatInBar}`;
  }

  function setTimelineStatus(text, isError) {
    const el = state.elements;
    if (!el.tlStatus) return;
    el.tlStatus.textContent = text || "";
    el.tlStatus.classList.toggle("text-danger", Boolean(isError));
    el.tlStatus.classList.toggle("text-secondary", !isError);
  }

  /** Background audio diagnostics (bank/metronome loading). They must never
   * replace the transport line: a slow bank load used to overwrite «пауза —
   * Space продолжит» right after the pause, which looked like the pause had
   * not happened. Errors still go through setTimelineStatus(). */
  function setBackgroundStatus(text) {
    if (state.timeline.transport || state.pausedBeat != null) return;
    setTimelineStatus(text);
  }

  async function loadSongDetail() {
    try {
      const response = await api(`/admin/songs/${state.songId}`);
      if (!response.ok) return;
      const body = await response.json();
      const assets = body.assets || {};
      const instrumental = body.audio_mode === "instrumental";
      const lanes = [];

      if (instrumental) {
        lanes.push({
          role: "instrumental",
          label: "INSTRUMENTAL",
          file: assets.instrumental || null,
        });
      } else {
        const stems = assets.stems || {};
        for (const [role, label] of [
          ["drums", "DRUMS"],
          ["bass", "BASS"],
          ["guitar", "GUITAR"],
          ["others", "OTHERS"],
        ]) {
          lanes.push({ role, label, file: stems[role] || null });
        }
      }

      state.timeline.audioMode = instrumental ? "instrumental" : "stems";
      // Keep decoded buffers for files that are still attached.
      const previous = new Map();
      for (const lane of state.timeline.lanes) {
        if (lane.file && lane.buffer) {
          previous.set(lane.file.id || lane.file.download_url, lane.buffer);
        }
      }
      for (const lane of lanes) {
        const key = lane.file && (lane.file.id || lane.file.download_url);
        lane.buffer = key
          ? (previous.get(key) || state.timeline.buffers.get(key) || null)
          : null;
      }
      state.timeline.lanes = lanes;
      // Default the sampler to off only when the mix already has an audible
      // guitar stem. No guitar stem (or its chart volume is 0) → auto-on so
      // Play is not silent; a full-mix instrumental also contains the guitar.
      if (!state.timeline.defaultsApplied) {
        state.timeline.defaultsApplied = true;
        const stemsMode = state.timeline.audioMode === "stems";
        const guitarLane = lanes.find((lane) => lane.role === "guitar");
        const guitarAudible = stemsMode
          ? Boolean(guitarLane && guitarLane.file) && chartVolume("guitar") > 0.01
          : true;
        if (state.elements.tlGuitar) {
          state.elements.tlGuitar.checked = !guitarAudible;
        }
      }
      drawTimeline();
    } catch (error) {
      setTimelineStatus(error.message, true);
    }
  }

  async function ensureTimelineAudio() {
    for (const lane of state.timeline.lanes) {
      if (!lane.file || lane.buffer) continue;
      const key = lane.file.id || lane.file.download_url;
      if (state.timeline.buffers.has(key)) {
        lane.buffer = state.timeline.buffers.get(key);
        continue;
      }
      setTimelineStatus(`загрузка ${lane.label.toLowerCase()}…`);
      const response = await fetch(lane.file.download_url, { headers: authHeaders() });
      if (!response.ok) {
        throw new Error(`${lane.label}: ${response.status}`);
      }
      const data = await response.arrayBuffer();
      try {
        lane.buffer = await audioContext().decodeAudioData(data);
      } catch (error) {
        throw new Error(`${lane.label}: браузер не декодировал аудио`);
      }
      state.timeline.buffers.set(key, lane.buffer);
      state.timeline.peaksCache = new Map();
    }
  }

  function movePlayhead(beat) {
    const clamped = Math.max(0, beat);
    state.lastPlayheadBeat = clamped;

    // Tab grid: the same gold line the game uses, over the tablature.
    const tabLine = document.getElementById("tabPlayhead");
    if (tabLine) {
      const tabX = noteX(clamped);
      tabLine.setAttribute("x1", String(tabX));
      tabLine.setAttribute("x2", String(tabX));
      tabLine.style.display = "";
      autoScrollView(state.elements.scroll, tabX);
    }

    // Timeline: one vertical line through the ruler, audio lanes and TABS.
    const line = document.getElementById("tlPlayhead");
    if (line) {
      const x = clamped * pixelsPerBeat();
      line.setAttribute("x1", String(x));
      line.setAttribute("x2", String(x));
      line.style.display = "";
      autoScrollView(state.elements.tlScroll, x);
    }
  }

  function autoScrollView(view, x) {
    if (!view || !Number.isFinite(x)) return;
    if (x < view.scrollLeft || x > view.scrollLeft + view.clientWidth - 48) {
      view.scrollLeft = Math.max(0, x - view.clientWidth * 0.4);
    }
  }

  //: Mirror horizontal scroll between the two views (different pixel widths).
  let scrollSyncLock = false;

  function syncScrollFrom(source, target) {
    if (scrollSyncLock || !source || !target) return;
    scrollSyncLock = true;
    const sourceMax = Math.max(1, source.scrollWidth - source.clientWidth);
    const ratio = source.scrollLeft / sourceMax;
    target.scrollLeft = ratio * Math.max(0, target.scrollWidth - target.clientWidth);
    window.requestAnimationFrame(() => {
      scrollSyncLock = false;
    });
  }

  //: Wheel multiplier: one wheel notch (~100 px) moves ~120 px of the song.
  const WHEEL_MULTIPLIER = 1.2;

  function onEditorWheel(event) {
    const view = event.currentTarget;
    if (!view) return;

    // Trackpads send deltaX; a vertical wheel sends deltaY. Lines/pages are
    // normalised to pixels so the speed feels the same on every device.
    const modeScale = event.deltaMode === 1 ? 16
      : event.deltaMode === 2 ? view.clientWidth
        : 1;
    const raw = Math.abs(event.deltaX) > Math.abs(event.deltaY)
      ? event.deltaX
      : event.deltaY;
    if (!raw) return;

    const max = view.scrollWidth - view.clientWidth;
    if (max <= 0) return; // nothing to scroll: the modal keeps the event

    const next = Math.max(0, Math.min(max, view.scrollLeft + raw * modeScale * WHEEL_MULTIPLIER));
    if (next === view.scrollLeft) return; // at an edge: let the modal scroll

    event.preventDefault();
    view.scrollLeft = next;
  }

  function hidePlayhead() {
    state.lastPlayheadBeat = null;
    const tabLine = document.getElementById("tabPlayhead");
    if (tabLine) tabLine.style.display = "none";
    const line = document.getElementById("tlPlayhead");
    if (line) line.style.display = "none";
  }

  function startPlayhead(secondsToBeat, fromBeat) {
    cancelAnimationFrame(state.timeline.raf);
    const origin = Math.max(0, Number(fromBeat) || 0);
    const tick = () => {
      const transport = state.timeline.transport;
      if (!transport || !transport.playing) return;
      const elapsed = audioContext().currentTime - transport.startAt;
      movePlayhead(origin + secondsToBeat(Math.max(0, elapsed)));
      if (elapsed > transport.endSeconds + 0.3) {
        stopAllAudio();
        setTimelineStatus("готово");
        return;
      }
      state.timeline.raf = requestAnimationFrame(tick);
    };
    state.timeline.raf = requestAnimationFrame(tick);
  }

  // --- Async start guard --------------------------------------------------
  // playTimeline()/startGuitarOnly() await a download, a decode and the audio
  // context resume before they schedule anything. Without a guard, a Space
  // pressed in that window finds no transport and simply starts a *second*
  // playback: the first, still-pending start then schedules its sources with
  // nobody holding them, so the instrumental kept playing after the pause.
  // Every stop/pause bumps the token; a start that sees a changed token aborts
  // before it schedules, and only one start can be pending at a time.
  let transportToken = 0;

  /** Claim the single start slot; returns its token, or null when busy. */
  function beginStart() {
    const el = state.elements;
    if (state.timeline.starting !== null) return null;
    state.timeline.starting = transportToken;
    if (el.tlPlay) el.tlPlay.disabled = true;
    if (el.play) el.play.disabled = true;
    return state.timeline.starting;
  }

  /** Release the start slot if it is still the one we claimed. */
  function endStart(token) {
    if (state.timeline.starting !== token) return;
    state.timeline.starting = null;
    const el = state.elements;
    if (el.tlPlay) el.tlPlay.disabled = false;
    if (el.play) el.play.disabled = false;
  }

  /** Abort a pending start (Space during «готовим аудио…», Stop, pause). */
  function invalidatePendingStart() {
    transportToken += 1;
    if (state.timeline.starting === null) return false;
    state.timeline.starting = null;
    const el = state.elements;
    if (el.tlPlay) el.tlPlay.disabled = false;
    if (el.play) el.play.disabled = false;
    return true;
  }

  function cancelPendingStart() {
    if (!invalidatePendingStart()) return false;
    setTimelineStatus("старт отменён");
    return true;
  }

  async function playTimeline(fromBeat) {
    if (!state.chart || state.busy) return;
    const el = state.elements;
    const from = Math.max(0, Number(fromBeat) || 0);
    stopAllAudio();
    const token = beginStart();
    if (token === null) return;
    try {
      setTimelineStatus("готовим аудио…");
      await ensureTimelineAudio();
      if (token !== transportToken) return;
      // The waveform appears as soon as the first decode finished, and the
      // grid grows if the decoded audio is longer than the metadata.
      render();
      drawTimeline();

      // A playable lane is a decoded buffer with a non-zero chart volume. If
      // there is none, the sampler must cover Play instead of silence.
      const anyLaneAudible = state.timeline.lanes.some(
        (lane) => lane.buffer && chartVolume(lane.role) > 0.001
      );
      let withGuitar = Boolean(el.tlGuitar && el.tlGuitar.checked);
      if (!anyLaneAudible && !withGuitar) {
        withGuitar = true;
        if (el.tlGuitar) el.tlGuitar.checked = true;
      }
      if (withGuitar) {
        await GuitarSampler.ensure();
        if (token !== transportToken) return;
        await GuitarSampler.preload(state.chart);
        if (token !== transportToken) return;
      }

      // Sources must be scheduled into a running context, not a suspended one.
      const ctx = await ensureAudioRunning();
      if (token !== transportToken) return;

      const secondsForBeat = makeBeatToSeconds(state.chart);
      const secondsToBeat = makeSecondsToBeat(state.chart);
      const fromSeconds = secondsForBeat(from);
      const startAt = ctx.currentTime + 0.15;
      const sources = [];
      let endSeconds = 0;

      for (const lane of state.timeline.lanes) {
        if (!lane.buffer) continue;
        // The recorded lane may start later than the chart: launch it at its
        // own beat, and if the seek is already past that beat, enter the
        // buffer at the matching position.
        const laneStartSeconds = secondsForBeat(chartOffset(lane.role));
        const playFrom = fromSeconds - laneStartSeconds;
        if (playFrom >= lane.buffer.duration) continue;
        const sourceStart = startAt + Math.max(0, -playFrom);
        const bufferOffset = Math.max(
          0,
          Math.min(lane.buffer.duration - 0.01, playFrom)
        );
        const source = ctx.createBufferSource();
        source.buffer = lane.buffer;
        const gain = ctx.createGain();
        gain.gain.value = chartVolume(lane.role);
        source.connect(gain).connect(Audio.master);
        source.start(sourceStart, bufferOffset);
        sources.push(source);
        lane.gainNode = gain;
        endSeconds = Math.max(
          endSeconds,
          Math.max(0, laneStartSeconds + lane.buffer.duration - fromSeconds)
        );
      }

      let chartSeconds = 0;
      for (const note of state.chart.notes) {
        chartSeconds = Math.max(
          chartSeconds,
          secondsForBeat(
            (Number(note.start_beat) || 0) + (Number(note.duration_beats) || 0)
          )
        );
      }
      endSeconds = Math.max(endSeconds, chartSeconds - fromSeconds);

      // Never play two guitar layers at full volume: when the recorded audio
      // is present, the sampler is an optional overlay at a lower gain.
      const hasAudio = anyLaneAudible;
      if (withGuitar) {
        GuitarSampler.playChart(state.chart, startAt, from, hasAudio ? 0.35 : 1.0);
      }

      state.timeline.transport = {
        startAt,
        sources,
        playing: true,
        endSeconds,
        fromBeat: from,
        secondsToBeat,
        kind: "timeline",
      };
      state.pausedBeat = null;
      state.pausedKind = null;
      el.tlStop.disabled = false;
      el.tlPlay.classList.add("active");
      const diagnostics = `ctx=${ctx.state} master=${Audio.master.gain.value.toFixed(2)}`
        + ` lanes=${sources.length} sampler=${Audio.samplerGain.gain.value.toFixed(2)}`
        + ` regions=${GuitarSampler.regions.length}`;
      const baseStatus = !hasAudio
        ? "аудиодорожек нет — играет семплер гитары"
        : (withGuitar
          ? "семплер гитары поверх стемов; выключи «гитара», чтобы слышать оригинальный микс"
          : "играет: аудио");
      setTimelineStatus(`${baseStatus} · ${diagnostics}`);
      startPlayhead(secondsToBeat, from);
      startMetronome(state.timeline.transport);
    } catch (error) {
      setTimelineStatus(error.message, true);
    } finally {
      endStart(token);
    }
  }

  /** Space: pause the running transport, resume a paused one, or start. */
  function pauseTransport() {
    const transport = state.timeline.transport;
    if (!transport) return false;
    const elapsed = audioContext().currentTime - transport.startAt;
    const beat = Math.max(
      0,
      transport.fromBeat + transport.secondsToBeat(Math.max(0, elapsed))
    );
    stopAllAudio();
    state.pausedBeat = beat;
    state.pausedKind = transport.kind || "timeline";
    movePlayhead(beat);
    setTimelineStatus("пауза — Space продолжит");
    return true;
  }

  function togglePlayback() {
    if (!state.chart) return;
    if (state.timeline.transport) {
      pauseTransport();
      return;
    }
    // Space while «готовим аудио…» cancels the pending start instead of
    // queueing a second one: otherwise the first would start after the pause.
    if (cancelPendingStart()) {
      state.pausedBeat = state.playStartBeat;
      state.pausedKind = null;
      movePlayhead(state.playStartBeat);
      setTimelineStatus("пауза — Space продолжит");
      return;
    }
    const from = state.pausedBeat != null ? state.pausedBeat : state.playStartBeat;
    // Resume the transport the player paused: a guitar-only run must not
    // suddenly start the stems.
    if (state.pausedKind === "guitar") {
      startGuitarOnly(from);
      return;
    }
    playTimeline(from);
  }

  /** R: return to the very beginning of the track and play from beat 0. */
  function restartPlayback() {
    if (!state.chart) return;
    const wasPlaying = Boolean(state.timeline.transport);
    stopAllAudio();
    state.playStartBeat = 0;
    state.pausedBeat = 0;
    state.pausedKind = null;
    render();
    drawTimeline();
    movePlayhead(0);
    if (state.elements.scroll) state.elements.scroll.scrollLeft = 0;
    if (state.elements.tlScroll) state.elements.tlScroll.scrollLeft = 0;

    if (wasPlaying) {
      playTimeline(0);
    } else {
      setTimelineStatus("начало песни — Space играет");
    }
  }

  function setAddMode(enabled) {
    const next = Boolean(enabled);
    if (state.addMode === next) return;
    state.addMode = next;
    const el = state.elements;
    if (el.mode) {
      el.mode.textContent = next ? "РЕЖИМ: ДОБАВЛЕНИЕ" : "РЕЖИМ: ВОСПРОИЗВЕДЕНИЕ";
    }
    el.wrapper.classList.toggle("tab-editor-add-mode", next);

    if (!next) {
      // Leaving Add mode parks the transport on the Play start position, as
      // requested: the next Space/R starts exactly there.
      stopAllAudio();
      state.pausedBeat = state.playStartBeat;
      state.pausedKind = null;
      render();
      drawTimeline();
      movePlayhead(state.playStartBeat);
      setTimelineStatus("режим воспроизведения");
    } else {
      setTimelineStatus("режим добавления: клик по строке ставит ноту");
    }
  }

  function setPlayStart(beat) {
    const snapped = Math.max(0, Number(beat) || 0);
    stopAllAudio();
    state.playStartBeat = snapped;
    state.pausedBeat = null;
    state.pausedKind = null;
    render();
    drawTimeline();
    movePlayhead(snapped);
    setTimelineStatus("точка старта выбрана — Space играет отсюда");
  }

  function isEditorOpen() {
    const wrapper = state.elements.wrapper;
    return Boolean(wrapper && wrapper.classList.contains("show"));
  }

  //: Input types that consume text: editor shortcuts must never fire there.
  const TEXT_INPUT_TYPES = new Set([
    "text",
    "search",
    "number",
    "email",
    "password",
    "tel",
    "url",
    "date",
    "datetime-local",
    "month",
    "week",
    "time",
    "color",
    "file",
  ]);

  /** True for real text entry (the fret field, a textarea, contenteditable).
   * A slider or a checkbox is *not* a typing target any more: the transport
   * shortcuts must keep working after the admin drags the volume. */
  function isTypingTarget(target) {
    if (!target) return false;
    if (target.isContentEditable) return true;
    const tag = String(target.tagName || "").toLowerCase();
    if (tag === "textarea") return true;
    if (tag !== "input") return false;
    const type = String(target.type || "text").toLowerCase();
    return TEXT_INPUT_TYPES.has(type);
  }

  /** Space activates a focused button/select natively: leave it alone so a
   * keyboard user can still press the control. Sliders and checkboxes do not
   * consume Space, so there it pauses/resumes the transport. */
  function isSpaceActivationTarget(target) {
    const tag = String((target && target.tagName) || "").toLowerCase();
    if (tag === "button" || tag === "a" || tag === "select") return true;
    if (tag !== "input") return false;
    const type = String(target.type || "").toLowerCase();
    return type === "button" || type === "submit" || type === "reset";
  }

  function onEditorKeyDown(event) {
    if (!isEditorOpen() || isTypingTarget(event.target)) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;

    if (event.code === "Space" || event.key === " ") {
      if (isSpaceActivationTarget(event.target)) return;
      event.preventDefault();
      togglePlayback();
      return;
    }
    // Delete / Backspace remove the selected note, exactly like the trash
    // button. preventDefault also stops Backspace from navigating back.
    if (event.key === "Delete" || event.key === "Backspace") {
      event.preventDefault();
      deleteSelected();
      return;
    }
    // R / К (Russian layout): restart from the chosen start.
    if (event.key === "r" || event.key === "R" || event.key === "к" || event.key === "К") {
      event.preventDefault();
      restartPlayback();
      return;
    }
    // B / И: toggle the add-note mode.
    if (event.key === "b" || event.key === "B" || event.key === "и" || event.key === "И") {
      event.preventDefault();
      setAddMode(!state.addMode);
      return;
    }
    if (event.key === "Escape" && state.addMode) {
      event.preventDefault();
      setAddMode(false);
    }
  }

  async function toggleGuitarOnly() {
    if (!state.chart) return;
    // Any running transport (stems and/or guitar) stops on the second click.
    if (state.timeline.transport || GuitarSampler.sources.length) {
      stopAllAudio();
      return;
    }
    if (cancelPendingStart()) return;
    await startGuitarOnly(state.playStartBeat);
  }

  /** Guitar-only transport from ``fromBeat``; shares the playhead machinery. */
  async function startGuitarOnly(fromBeat) {
    if (!state.chart) return;
    const token = beginStart();
    if (token === null) return;
    const el = state.elements;
    try {
      await GuitarSampler.ensure();
      if (token !== transportToken) return;
      await GuitarSampler.preload(state.chart);
      if (token !== transportToken) return;
      // Await the resume: scheduling into a suspended context is silent.
      const ctx = await ensureAudioRunning();
      if (token !== transportToken) return;
      const startAt = ctx.currentTime + 0.1;
      const from = Math.max(0, Number(fromBeat) || 0);
      GuitarSampler.playChart(state.chart, startAt, from, 1.0);

      // Same transport shape as the timeline playback, so the gold playhead
      // runs over the tab grid and the DAW lanes and Stop works.
      const secondsForBeat = makeBeatToSeconds(state.chart);
      const secondsToBeat = makeSecondsToBeat(state.chart);
      const fromSeconds = secondsForBeat(from);
      let chartSeconds = 0;
      for (const note of state.chart.notes) {
        chartSeconds = Math.max(
          chartSeconds,
          secondsForBeat(
            (Number(note.start_beat) || 0) + (Number(note.duration_beats) || 0)
          )
        );
      }
      state.timeline.transport = {
        startAt,
        sources: [],
        playing: true,
        endSeconds: Math.max(0.2, chartSeconds - fromSeconds),
        fromBeat: from,
        secondsToBeat,
        kind: "guitar",
      };
      state.pausedBeat = null;
      state.pausedKind = null;
      el.tlStop.disabled = false;
      el.play.classList.add("active");
      const diagnostics = `ctx=${ctx.state} sampler=${Audio.samplerGain.gain.value.toFixed(2)}`
        + ` regions=${GuitarSampler.regions.length}`;
      setTimelineStatus(`гитара: играет · ${diagnostics}`);
      startPlayhead(secondsToBeat, from);
      startMetronome(state.timeline.transport);
    } catch (error) {
      setTimelineStatus(error.message, true);
    } finally {
      endStart(token);
    }
  }

  function stopAllAudio() {
    // Bump the token first: a start that is still waiting on its download or
    // decode must abort instead of scheduling an orphaned instrumental that
    // nobody could stop afterwards.
    invalidatePendingStart();
    const transport = state.timeline.transport;
    if (transport) {
      for (const source of transport.sources) {
        try {
          source.stop(0);
        } catch (error) {
          /* already stopped */
        }
      }
      transport.sources.length = 0;
      transport.playing = false;
    }
    state.timeline.transport = null;
    cancelAnimationFrame(state.timeline.raf);
    state.timeline.raf = 0;
    for (const lane of state.timeline.lanes) lane.gainNode = null;
    GuitarSampler.stop();
    stopMetronome();
    // The Preview MP3 is a separate HTML audio element: pausing the chart
    // transport must silence it too, or the song keeps playing in the
    // background after Space/Stop.
    stopPreview();
    hidePlayhead();
    if (state.elements.tlStop) state.elements.tlStop.disabled = true;
    if (state.elements.tlPlay) state.elements.tlPlay.classList.remove("active");
    if (state.elements.play) state.elements.play.classList.remove("active");
  }

  // --- TABS lane drag -----------------------------------------------------
  function shiftChartTo(deltaBeats, drag) {
    const chart = state.chart;
    if (!chart) return;
    let delta = deltaBeats;
    let minStart = Infinity;
    for (const base of drag.base.values()) minStart = Math.min(minStart, base);
    if (Number.isFinite(minStart)) delta = Math.max(delta, -minStart);

    for (const note of chart.notes) {
      const base = drag.base.get(note.id);
      if (base === undefined) continue;
      note.start_beat = Math.max(0, Math.round((base + delta) * 1000) / 1000);
    }
    drag.applied = delta;
    markDirty();
    render();
    drawTimeline();
  }

  function seekFromTimelineX(x) {
    const maxBeat = Math.max(0, state.timeline.totalBeats || timelineTotalBeats());
    const beat = Math.min(maxBeat, snapBeat(x / pixelsPerBeat()));
    setPlayStart(beat);
  }

  function onTimelinePointerDown(event) {
    if (!state.chart) return;
    const rect = state.elements.tlSvg.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const tabsTop = timelineTabsTop();
    const inTabs = y >= tabsTop && y <= tabsTop + TL.tabsH;
    const inTimeline = y >= 0 && y <= tabsTop + TL.tabsH + 8;
    if (!inTimeline) return;

    event.preventDefault();

    if (inTabs) {
      // TABS lane: a drag shifts the chart notes, a click without movement
      // seeks.
      const base = new Map();
      for (const note of state.chart.notes) {
        base.set(note.id, Number(note.start_beat) || 0);
      }
      state.timeline.drag = { kind: "tabs", startX: x, base, applied: 0, moved: false };
    } else {
      // Audio lane row: drag moves only this lane's start offset; the ruler
      // (above the first lane) still seeks on click.
      const laneGap = TL.laneH + TL.gap;
      const laneIndex = Math.floor((y - TL.rulerH) / laneGap);
      const lanes = state.timeline.lanes;
      if (y >= TL.rulerH && laneIndex >= 0 && laneIndex < lanes.length) {
        const role = lanes[laneIndex].role;
        state.timeline.drag = {
          kind: "lane",
          role,
          startX: x,
          base: chartOffset(role),
          applied: 0,
          moved: false,
        };
      } else {
        seekFromTimelineX(x);
        return;
      }
    }

    try {
      state.elements.tlSvg.setPointerCapture(event.pointerId);
    } catch (error) {
      /* pointer capture is best effort */
    }
  }

  function onTimelinePointerMove(event) {
    const drag = state.timeline.drag;
    if (!drag) return;
    const rect = state.elements.tlSvg.getBoundingClientRect();
    const x = event.clientX - rect.left;
    // A small movement is still a click, not a drag.
    if (!drag.moved && Math.abs(x - drag.startX) < 4) return;
    drag.moved = true;

    const beats = (x - drag.startX) / pixelsPerBeat();
    const snap = event.shiftKey ? beatsPerMeasure() : 0.25;
    const delta = Math.round(beats / snap) * snap;

    if (drag.kind === "lane") {
      const next = clampOffset(drag.base + delta);
      if (Math.abs(next - chartOffset(drag.role)) < 0.001) return;
      setChartOffset(drag.role, next);
      markDirty();
      drawTimeline();
      return;
    }

    if (Math.abs(delta - drag.applied) < 0.001) return;
    shiftChartTo(delta, drag);
  }

  function onTimelinePointerUp(event) {
    const drag = state.timeline.drag;
    if (!drag) return;
    const rect = state.elements.tlSvg.getBoundingClientRect();
    const x = event.clientX - rect.left;
    if (!drag.moved) seekFromTimelineX(x);
    state.timeline.drag = null;
    try {
      state.elements.tlSvg.releasePointerCapture(event.pointerId);
    } catch (error) {
      /* already released */
    }
  }

  // -------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------
  async function open(songId, title) {
    ensureModal();
    stopAllAudio();
    state.songId = songId;
    state.songTitle = title || "";
    state.chart = null;
    state.selectedId = null;
    state.dirty = false;
    state.zoom = 1;
    state.playStartBeat = 0;
    state.pausedBeat = null;
    state.pausedKind = null;
    state.addMode = false;
    state.songDurationSeconds = 0;
    state.lastPlayheadBeat = null;
    if (state.elements.mode) {
      state.elements.mode.textContent = "РЕЖИМ: ВОСПРОИЗВЕДЕНИЕ";
    }
    state.elements.wrapper.classList.remove("tab-editor-add-mode");
    state.timeline = {
      lanes: [],
      buffers: new Map(),
      keys: new Map(),
      peaksCache: new Map(),
      transport: null,
      raf: 0,
      drag: null,
      width: 0,
      totalBeats: 0,
      audioMode: "stems",
      defaultsApplied: false,
      starting: null,
    };
    setTimelineStatus("звук не загружен");
    if (state.elements.tlStop) state.elements.tlStop.disabled = true;
    if (state.elements.tlVolume) {
      setMasterVolume(Number(state.elements.tlVolume.value) / 100);
    }
    state.elements.subtitle.textContent = state.songTitle;
    state.elements.wrapper.querySelector(".tab-editor-scroll").scrollLeft = 0;
    state.modal.show();

    // Editor-only metronome: preference is remembered locally, never in the
    // chart. The click WAV loads in the background.
    try {
      Metronome.enabled = window.localStorage.getItem(METRONOME_STORAGE) === "1";
      const storedVolume = Number(window.localStorage.getItem(METRONOME_VOLUME_STORAGE));
      if (Number.isFinite(storedVolume) && storedVolume >= 0) {
        Metronome.volume = Math.max(0, Math.min(1, storedVolume));
      }
    } catch (error) {
      /* storage may be unavailable */
    }
    updateMetronomeUi();
    ensureMetronomeSample();

    // The guitar bank (manifest + SFZ, no samples yet) loads in the background.
    GuitarSampler.ensure().catch((error) => setTimelineStatus(error.message, true));

    try {
      await loadChart();
    } catch (error) {
      state.elements.alert.textContent = error.message;
      state.elements.alert.hidden = false;
    }
  }

  window.AdminTabEditor = { open };
})();
