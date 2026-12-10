/* fretfight admin — campaigns ("Tower riffs").
 *
 * A campaign is a name, a default bot difficulty, a description, a cover image
 * and an ordered list of songs. Every stage carries its own bot difficulty,
 * pre-filled from the campaign default when the song is added and saved per
 * stage with the ordered list. The cover is uploaded separately: every upload
 * stores a new uuid file name, so the returned URL changes and the preview
 * (and the client cache) picks up the new image. The number of stages equals
 * the number of added songs; the administrator can create as many campaigns as
 * needed.
 *
 * Publication (migration 0038): every new tower is a draft. The "Опубликована"
 * switch saves immediately (PATCH is_published) — like the cover buttons, it is
 * a standalone action and is never mixed with the unsaved SAVE fields. The
 * tester list is saved immediately too: POST/DELETE /access returns the updated
 * tower, so the badge (Черновик / Тестовая / Опубликована) always matches the
 * server. With an empty list a published tower is visible to everyone; with at
 * least one row only those accounts can see and play it.
 *
 * Elite (migration 0039): the "Элитная башня" switch is another immediate
 * action (PATCH is_elite). It only changes the catalogue priority — elite
 * towers are listed first by GET /campaigns — and never the visibility rules
 * above. The list row shows a bright ELITE badge next to the status.
 *
 * Kept separate from admin.js (songs) and admin-site.js (landing/builds): it
 * only needs the administrator JWT from sessionStorage and the shared helpers
 * exposed by admin.js.
 *
 * Public surface: window.FFAdminCampaigns.show() — lazy first load, refresh on
 * every later visit; window.FFAdminCampaigns.refresh() — explicit reload.
 */
(() => {
  "use strict";

  const API_BASE = "/api/v1";
  const TOKEN_KEY = "guitarbattle.admin.token";
  const BOT_LEVELS = [
    { value: 0, label: "EASY" },
    { value: 1, label: "NORMAL" },
    { value: 2, label: "HARD" },
  ];
  //: Same wording as the server-derived ``status`` field.
  const STATUS_LABELS = {
    draft: "Черновик",
    test: "Тестовая",
    published: "Опубликована",
  };
  const STATUS_CLASSES = {
    draft: "badge-draft",
    test: "badge-test",
    published: "badge-published",
  };
  const SONG_PAGE_LIMIT = 200;
  // Case-insensitive substring search over login, name and email (server side).
  const ACCESS_SEARCH_MIN = 2;
  const ACCESS_SEARCH_DEBOUNCE = 300;
  // Mirrors MAX_CAMPAIGN_COVER_BYTES on the server (2 MiB). Checked here first
  // so an oversized file is rejected without uploading it.
  const MAX_COVER_BYTES = 2 * 1024 * 1024;

  const state = {
    loaded: false,
    requestId: 0,
    campaigns: [],
    songs: [],
    characters: [],
    selectedId: null,
    draftSongs: [],
    //: Signature of the stages as they were last loaded/saved. The draft list
    //: is only a draft until SAVE, so it is compared against this to show the
    //: "не сохранено" marker and to confirm before closing.
    savedStages: "",
    original: null,
    //: ``access_users`` of the open tower (server-provided, never guessed).
    accessUsers: [],
    accessResults: [],
    accessSearched: false,
    accessTimer: null,
    accessRequestId: 0,
    detailRequestId: 0,
  };

  const el = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function detailOf(payload) {
    if (!payload) return "";
    if (typeof payload.detail === "string") return payload.detail;
    if (Array.isArray(payload.detail)) {
      return payload.detail
        .map((item) => (typeof item === "string" ? item : item.msg || item.detail || ""))
        .filter(Boolean)
        .join("; ");
    }
    return "";
  }

  function errorText(error) {
    if (error && error.status === 401) {
      return "Сессия истекла. Войдите в админку заново.";
    }
    if (error && error.status === 403) {
      return "Недостаточно прав. Нужен аккаунт администратора.";
    }
    if (error && error.status === 404) {
      return "Кампания или песня не найдена — возможно, её удалили.";
    }
    if (error && error.status === 409) {
      return "Кампания с таким названием уже существует.";
    }
    if (error && error.status === 413) {
      return "Файл больше 2 МБ.";
    }
    if (error && error.status === 415) {
      return "Нужен файл PNG, JPEG или WebP.";
    }
    return (error && error.message) || "Не удалось выполнить запрос.";
  }

  function handleUnauthorized() {
    if (window.FFAdmin && typeof window.FFAdmin.handleUnauthorized === "function") {
      window.FFAdmin.handleUnauthorized();
      return;
    }
    sessionStorage.removeItem(TOKEN_KEY);
    window.location.reload();
  }

  function toast(message, variant) {
    if (window.FFAdmin && typeof window.FFAdmin.showToast === "function") {
      window.FFAdmin.showToast(message, variant || "success");
    }
  }

  function showAlert(id, message, variant) {
    const box = el(id);
    if (!box) return;
    box.className = "alert alert-" + (variant || "danger");
    box.textContent = message || "";
    box.hidden = !message;
  }

  async function api(path, options = {}) {
    const token = sessionStorage.getItem(TOKEN_KEY) || "";
    const headers = token ? { Authorization: "Bearer " + token } : {};
    const init = { method: options.method || "GET", headers, credentials: "omit" };
    if (options.body instanceof FormData) {
      // Let the browser set the multipart boundary; a manual JSON header
      // would break the upload.
      init.body = options.body;
    } else if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }

    const response = await fetch(API_BASE + path, init);
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        data = null;
      }
    }
    if (!response.ok) {
      if (response.status === 401) handleUnauthorized();
      const error = new Error(detailOf(data) || "Ошибка запроса (" + response.status + ")");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  /* ---------- rendering ---------- */

  function botLabel(level) {
    const found = BOT_LEVELS.find((item) => item.value === Number(level));
    return found ? found.label : "—";
  }

  function botBadge(level) {
    return '<span class="badge-soft">' + escapeHtml(botLabel(level)) + "</span>";
  }

  function campaignStatus(campaign) {
    // The server derives the status; the check keeps an older admin API (before
    // migration 0038) from rendering an empty badge.
    if (campaign.status) return campaign.status;
    return campaign.is_published ? "published" : "draft";
  }

  function statusBadge(campaign) {
    const status = campaignStatus(campaign);
    const css = STATUS_CLASSES[status] || "badge-empty";
    const label = STATUS_LABELS[status] || status;
    return '<span class="badge-soft ' + css + '">' + escapeHtml(label) + "</span>";
  }

  function eliteBadge(campaign) {
    // Presentation only: the flag does not change who can see the tower, so it
    // is rendered next to the status instead of replacing it.
    if (!campaign.is_elite) return "";
    return '<span class="badge-elite" title="Элитная башня: показывается первой">ELITE</span>';
  }

  function clampBotLevel(value, fallback) {
    const parsed = Number(value);
    return parsed === 0 || parsed === 1 || parsed === 2 ? parsed : Number(fallback);
  }

  function levelOptions(selected) {
    return BOT_LEVELS.map(
      (item) =>
        `<option value="${item.value}"${item.value === Number(selected) ? " selected" : ""}>${item.label}</option>`,
    ).join("");
  }

  function rewardCharacterOptions() {
    // The empty option is always first: it means "no reward".
    const options = ['<option value="">— без награды —</option>'];
    state.characters.forEach((character) => {
      options.push(
        `<option value="${escapeHtml(character.id)}">${escapeHtml(character.name)}</option>`,
      );
    });
    return options.join("");
  }

  function populateRewardSelect(select, fallback) {
    if (!select) return;
    // Keep the administrator's current choice across refreshes; fall back to
    // the saved value (or the empty option) when it is no longer available.
    const previous = select.value;
    select.innerHTML = rewardCharacterOptions();
    const saved = fallback ? String(fallback) : "";
    const candidate = previous || saved;
    select.value =
      candidate && [...select.options].some((option) => option.value === candidate)
        ? candidate
        : "";
  }

  function formatDate(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return new Intl.DateTimeFormat("ru-RU", {
      day: "2-digit",
      month: "2-digit",
      year: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date);
  }

  function findCampaign(id) {
    return state.campaigns.find((campaign) => String(campaign.id) === String(id)) || null;
  }

  function renderCover() {
    const holder = el("campaignCoverPreview");
    if (!holder) return;
    holder.textContent = "";
    const campaign = findCampaign(state.selectedId);
    if (!campaign || !campaign.cover_image_url) {
      const empty = document.createElement("span");
      empty.className = "text-secondary small";
      empty.textContent = "Обложка не задана";
      holder.appendChild(empty);
      return;
    }
    const image = document.createElement("img");
    image.alt = "Обложка кампании «" + campaign.name + "»";
    // Every upload stores a new uuid file name, so the URL itself changes and
    // no cache-busting query is needed: the browser sees a new resource.
    image.src = campaign.cover_image_url;
    holder.appendChild(image);
    const note = document.createElement("div");
    note.className = "campaign-cover-url";
    note.textContent = campaign.cover_image_url;
    holder.appendChild(note);
  }

  function campaignRow(campaign) {
    const id = escapeHtml(campaign.id);
    const reward = campaign.reward_character_name
      ? `<div class="song-slug text-truncate"><i class="bi bi-unlock me-1"></i>Награда: ${escapeHtml(campaign.reward_character_name)}</div>`
      : "";
    const access = Number(campaign.access_count) > 0
      ? `<div class="song-slug">Доступ: ${Number(campaign.access_count) || 0}</div>`
      : "";
    const stages = Number(campaign.song_count) || 0;
    // ``published_song_count`` is what a player actually gets: a stage whose
    // song is a draft or a tester-only test song is not in the public tower.
    const publishedStages = Number.isFinite(Number(campaign.published_song_count))
      ? Number(campaign.published_song_count)
      : stages;
    const invisible = publishedStages === 0 && campaignStatus(campaign) !== "draft";
    const hiddenBadge = invisible
      ? `<div><span class="badge-soft badge-hidden" title="GET /campaigns пропускает башню без опубликованных этапов">
           <i class="bi bi-eye-slash"></i>не видна: 0 опубликованных
         </span></div>`
      : "";
    const stagesCell = `
      <div>${stages}</div>
      <div class="song-slug">опубликовано: ${publishedStages}</div>`;
    return `
      <tr data-campaign-id="${id}">
        <td>
          <div class="fw-semibold text-truncate">${escapeHtml(campaign.name)}</div>
          <div class="song-slug text-truncate">${id}</div>
          ${reward}
        </td>
        <td>${statusBadge(campaign)} ${eliteBadge(campaign)}${access}${hiddenBadge}</td>
        <td>${botBadge(campaign.bot_level)}</td>
        <td>${stagesCell}</td>
        <td class="d-none d-lg-table-cell text-secondary">${formatDate(campaign.updated_at)}</td>
        <td class="text-end">
          <div class="d-inline-flex flex-wrap gap-2 justify-content-end">
            <button type="button" class="btn btn-sm btn-outline-light" data-campaign-edit="${id}">
              <i class="bi bi-pencil me-1"></i>Редактировать
            </button>
            <button type="button" class="btn btn-sm btn-outline-danger" data-campaign-delete="${id}">
              <i class="bi bi-trash me-1"></i>Удалить
            </button>
          </div>
        </td>
      </tr>
    `;
  }

  function renderList() {
    const body = el("campaignsBody");
    const empty = el("campaignsEmpty");
    if (!body) return;
    body.innerHTML = state.campaigns.map(campaignRow).join("");
    if (empty) empty.hidden = state.campaigns.length > 0;
  }

  function draftSongOptions() {
    const added = new Set(state.draftSongs.map((song) => String(song.song_id)));
    const options = ['<option value="">— выберите песню —</option>'];
    state.songs.forEach((song) => {
      if (added.has(String(song.id))) return;
      const draft = song.is_published ? "" : " · черновик";
      options.push(
        `<option value="${escapeHtml(song.id)}">${escapeHtml(song.title)} — ${escapeHtml(song.slug)} · D${escapeHtml(song.difficulty)}${escapeHtml(draft)}</option>`,
      );
    });
    return options.join("");
  }

  function stageRow(song, index, total) {
    const level = clampBotLevel(song.bot_level, 1);
    const draft = song.is_published
      ? ""
      : ' <span class="badge-soft badge-draft"><i class="bi bi-pencil-square"></i>Черновик</span>';
    return `
      <li class="d-flex flex-wrap align-items-center justify-content-between gap-2 border rounded px-3 py-2"
          data-stage-index="${index}">
        <div class="d-flex align-items-center gap-3 min-w-0">
          <span class="badge-soft">${index + 1}</span>
          <div class="min-w-0">
            <div class="fw-semibold text-truncate">${escapeHtml(song.title)}${draft}</div>
            <div class="song-slug text-truncate">${escapeHtml(song.slug)} · D${escapeHtml(song.difficulty)}</div>
          </div>
        </div>
        <div class="d-inline-flex flex-wrap align-items-center gap-2">
          <select class="form-select form-select-sm" data-stage-level="${index}"
                  style="width: 118px" aria-label="Сложность бота на этапе ${index + 1}"
                  title="Сложность бота на этом этапе">
            ${levelOptions(level)}
          </select>
          <button type="button" class="btn btn-sm btn-outline-light" data-stage-up="${index}"
                  title="Выше" ${index === 0 ? "disabled" : ""}>
            <i class="bi bi-arrow-up"></i>
          </button>
          <button type="button" class="btn btn-sm btn-outline-light" data-stage-down="${index}"
                  title="Ниже" ${index === total - 1 ? "disabled" : ""}>
            <i class="bi bi-arrow-down"></i>
          </button>
          <button type="button" class="btn btn-sm btn-outline-danger" data-stage-remove="${index}"
                  title="Убрать">
            <i class="bi bi-x-lg"></i>
          </button>
        </div>
      </li>
    `;
  }

  /* ---------- publication and tester access ---------- */

  function renderPublication(campaign) {
    const checkbox = el("campaignEditPublished");
    if (checkbox) checkbox.checked = !!campaign.is_published;
    const elite = el("campaignEditElite");
    if (elite) elite.checked = !!campaign.is_elite;
    const status = campaignStatus(campaign);
    const badge = el("campaignEditStatus");
    if (badge) {
      badge.textContent = STATUS_LABELS[status] || status;
      badge.className = "badge-soft " + (STATUS_CLASSES[status] || "badge-empty");
    }
    const count = el("campaignEditAccessCount");
    if (count) {
      // Server value, so the badge is right even before the detail request
      // returns; the list below is filled by that request.
      const total = Number(campaign.access_count);
      count.textContent = "Доступ: " + (Number.isFinite(total) ? total : state.accessUsers.length);
    }
    const selected = el("campaignAccessSelectedCount");
    if (selected) selected.textContent = "Выбрано: " + state.accessUsers.length;
    renderVisibilityWarning(campaign);
  }

  /** Stages of the *draft* that a player would actually get. */
  function publishedStageCount() {
    return state.draftSongs.filter((song) => song.is_published).length;
  }

  /** Why the tower is (in)visible in the game, next to the publish switch.
   *
   * The server rule: an unpublished tower is a draft, and a published tower
   * whose stages have no published song is dropped from ``GET /campaigns``.
   * Identifying that here is what the old editor was missing: the tester list
   * looked complete while the tower could not be played at all. */
  function renderVisibilityWarning(campaign) {
    const box = el("campaignVisibilityWarning");
    const counter = el("campaignEditPublishedCount");
    const total = state.draftSongs.length;
    const published = publishedStageCount();

    if (counter) {
      counter.textContent = "Опубликовано: " + published + " из " + total;
      counter.className = "badge-soft "
        + (published ? "badge-published" : (total ? "badge-hidden" : "badge-empty"));
    }
    if (!box) return;

    let message = "";
    if (!total) {
      message = "Башня не появится в игре: добавьте хотя бы одну опубликованную песню.";
    } else if (!published) {
      message = "Все песни башни не опубликованы — башня скрыта: игроки её не увидят, "
        + "пока хотя бы одна песня этапа не опубликована.";
    } else if (!campaign.is_published) {
      message = "Черновик: башня не видна игрокам, пока не включена «Опубликована».";
    }
    box.textContent = message;
    box.hidden = !message;
  }

  /** Comparable form of a stage list (order and per-stage level included). */
  function stageSignature(songs) {
    return JSON.stringify(
      (songs || []).map((song) => [
        String(song.song_id),
        clampBotLevel(song.bot_level, 1),
      ]),
    );
  }

  /** True when the editor holds changes that SAVE would write. */
  function isEditorDirty() {
    if (!state.selectedId) return false;
    if (stageSignature(state.draftSongs) !== state.savedStages) return true;

    const original = state.original || {};
    const name = (el("campaignEditName")?.value || "").trim();
    const level = Number(el("campaignEditBotLevel")?.value);
    const reward = el("campaignRewardCharacter")?.value || null;
    const condition = (el("campaignRewardCondition")?.value || "").trim() || null;
    const description = (el("campaignEditDescription")?.value || "").trim() || null;
    return name !== (original.name || "")
      || level !== Number(original.bot_level)
      || String(reward || "") !== String(original.reward_character_id || "")
      || (condition || "") !== (original.reward_condition || "")
      || (description || "") !== (original.description || "");
  }

  /** "Не сохранено" markers: the stage list is a draft until SAVE. */
  function renderDirty() {
    const dirty = isEditorDirty();
    const row = el("campaignSongsDirtyRow");
    if (row) row.hidden = !dirty;
    const hint = el("campaignSaveHint");
    if (hint) hint.hidden = !dirty;
    const save = el("campaignSave");
    if (save) save.classList.toggle("btn-outline-warning", dirty);
  }

  /** Ask before dropping unsaved stages (close, switch tower, page unload). */
  function confirmDiscard() {
    if (!isEditorDirty()) return true;
    return window.confirm(
      "В башне есть несохранённые изменения этапов.\n\n"
      + "Закрыть без сохранения? Нажмите «Отмена» и затем SAVE, чтобы сохранить их.",
    );
  }

  function accessRow(user) {
    const id = escapeHtml(user.id);
    const avatar = user.avatar
      ? `<img class="campaign-access-avatar" src="${escapeHtml(user.avatar)}" alt="">`
      : "";
    return `
      <li class="d-flex flex-wrap align-items-center justify-content-between gap-2 border rounded px-3 py-2"
          data-access-user="${id}">
        <div class="d-flex align-items-center gap-3 min-w-0">
          ${avatar}
          <div class="min-w-0">
            <div class="fw-semibold text-truncate">${escapeHtml(user.display_name || user.username)}</div>
            <div class="song-slug text-truncate">${escapeHtml(user.username)}</div>
          </div>
        </div>
        <button type="button" class="btn btn-sm btn-outline-danger" data-access-remove="${id}">
          <i class="bi bi-person-dash me-1"></i>Удалить
        </button>
      </li>
    `;
  }

  function accessResultRow(user) {
    const id = escapeHtml(user.id);
    return `
      <li class="d-flex flex-wrap align-items-center justify-content-between gap-2 border rounded px-3 py-2"
          data-access-result="${id}">
        <div class="min-w-0">
          <div class="fw-semibold text-truncate">${escapeHtml(user.display_name || user.username)}</div>
          <div class="song-slug text-truncate">${escapeHtml(user.username)}</div>
        </div>
        <button type="button" class="btn btn-sm btn-outline-light" data-access-add="${id}">
          <i class="bi bi-person-plus me-1"></i>Добавить
        </button>
      </li>
    `;
  }

  function renderAccessResults() {
    const holder = el("campaignAccessResults");
    if (!holder) return;
    const listed = new Set(state.accessUsers.map((user) => String(user.id)));
    const visible = state.accessResults.filter((user) => !listed.has(String(user.id)));
    if (!state.accessSearched) {
      holder.innerHTML = "";
      return;
    }
    if (!visible.length) {
      holder.innerHTML =
        '<p class="form-hint mb-0">Совпадений нет или все найденные игроки уже в списке.</p>';
      return;
    }
    holder.innerHTML = visible.map(accessResultRow).join("");
  }

  function renderAccess() {
    const list = el("campaignAccessList");
    if (list) {
      list.innerHTML = state.accessUsers.map(accessRow).join("");
    }
    const empty = el("campaignAccessEmpty");
    if (empty) empty.hidden = state.accessUsers.length > 0;
    renderAccessResults();
  }

  function resetAccessSearch() {
    if (state.accessTimer) clearTimeout(state.accessTimer);
    state.accessTimer = null;
    state.accessResults = [];
    state.accessSearched = false;
    state.accessRequestId += 1;
    const input = el("campaignAccessSearch");
    if (input) input.value = "";
  }

  function renderEditor() {
    const editor = el("campaignEditor");
    if (!editor) return;
    const campaign = findCampaign(state.selectedId);
    editor.hidden = !campaign;
    if (!campaign) return;

    renderPublication(campaign);
    renderAccess();

    const title = el("campaignEditorTitle");
    if (title) title.textContent = campaign.name;
    const rewardSelect = el("campaignRewardCharacter");
    if (rewardSelect) populateRewardSelect(rewardSelect, campaign.reward_character_id);

    const conditionInput = el("campaignRewardCondition");
    if (conditionInput) conditionInput.placeholder = "Complete " + campaign.name;

    renderCover();

    const list = el("campaignSongsList");
    if (list) {
      list.innerHTML = state.draftSongs
        .map((song, index) => stageRow(song, index, state.draftSongs.length))
        .join("");
    }
    const empty = el("campaignSongsEmpty");
    if (empty) empty.hidden = state.draftSongs.length > 0;

    const select = el("campaignSongSelect");
    if (select) {
      const previous = select.value;
      select.innerHTML = draftSongOptions();
      if (previous && [...select.options].some((option) => option.value === previous)) {
        select.value = previous;
      }
    }
    renderDirty();
  }

  function openEditor(id) {
    const campaign = findCampaign(id);
    if (!campaign) return;
    // Switching towers drops the current stage draft: never do it silently.
    if (state.selectedId && String(state.selectedId) !== String(campaign.id)) {
      if (!confirmDiscard()) return;
    }
    state.selectedId = campaign.id;
    const defaultLevel = clampBotLevel(campaign.bot_level, 1);
    state.original = {
      name: campaign.name,
      bot_level: defaultLevel,
      reward_character_id: campaign.reward_character_id || null,
      reward_condition: campaign.reward_condition || null,
      description: campaign.description || null,
      cover_image_url: campaign.cover_image_url || null,
      is_published: !!campaign.is_published,
      is_elite: !!campaign.is_elite,
    };
    // The collection response carries only ``access_count``; the editor always
    // reloads the tower so the tester list comes from the server.
    state.accessUsers = Array.isArray(campaign.access_users)
      ? campaign.access_users.slice()
      : [];
    resetAccessSearch();
    state.draftSongs = (campaign.songs || [])
      .slice()
      .sort((a, b) => a.position - b.position)
      .map((song) => ({
        song_id: song.song_id,
        slug: song.slug,
        title: song.title,
        difficulty: song.difficulty,
        is_published: song.is_published,
        // Effective per-stage level sent by the API; older drafts fall back to
        // the campaign default.
        bot_level: clampBotLevel(song.bot_level, defaultLevel),
      }));
    // Snapshot of the stored stages: the draft is compared against it for the
    // "не сохранено" marker and the discard confirmation.
    state.savedStages = stageSignature(state.draftSongs);

    const nameInput = el("campaignEditName");
    if (nameInput) nameInput.value = campaign.name;
    const levelSelect = el("campaignEditBotLevel");
    if (levelSelect) levelSelect.value = String(defaultLevel);
    const rewardSelect = el("campaignRewardCharacter");
    if (rewardSelect) rewardSelect.value = campaign.reward_character_id
      ? String(campaign.reward_character_id)
      : "";
    const conditionInput = el("campaignRewardCondition");
    if (conditionInput) conditionInput.value = campaign.reward_condition || "";
    const descriptionInput = el("campaignEditDescription");
    if (descriptionInput) descriptionInput.value = campaign.description || "";
    const coverInput = el("campaignCoverFile");
    if (coverInput) coverInput.value = "";
    showAlert("campaignEditorAlert", "");
    renderEditor();
    el("campaignEditor")?.scrollIntoView({ behavior: "smooth", block: "start" });
    // Refresh the access list (and the derived status) from the detail route.
    loadCampaignDetail(state.selectedId);
  }

  function closeEditor() {
    state.selectedId = null;
    state.original = null;
    state.savedStages = "";
    state.draftSongs = [];
    state.detailRequestId += 1;
    resetAccessSearch();
    state.accessUsers = [];
    renderEditor();
  }

  /* ---------- data ---------- */

  async function loadSongs() {
    // The campaign picker needs every active song; archived rows cannot be
    // published, so they are not offered. The admin endpoint is capped at 200.
    const data = await api(`/admin/songs?limit=${SONG_PAGE_LIMIT}&offset=0&archived=false`);
    state.songs = (data && data.items) || [];
  }

  async function loadCharacters() {
    // Reward picker: the internal UUID is the admin identifier; the public
    // integer id is what the client sees in the player catalogue.
    const data = await api("/admin/ui-levels");
    state.characters = ((data && data.items) || []).slice().sort((a, b) =>
      String(a.name).localeCompare(String(b.name), "ru"),
    );
  }

  async function refresh() {
    const requestId = ++state.requestId;
    showAlert("campaignsAlert", "");
    const body = el("campaignsBody");
    if (body && !state.loaded) {
      body.innerHTML =
        '<tr><td colspan="6" class="table-loading"><span class="spinner-border spinner-border-sm me-2"></span>Загрузка…</td></tr>';
    }
    try {
      const [data] = await Promise.all([api("/admin/campaigns"), loadSongs(), loadCharacters()]);
      if (requestId !== state.requestId) return;
      state.campaigns = (data && data.items) || [];
      state.loaded = true;
      populateRewardSelect(el("campaignCreateRewardCharacter"), null);
      renderList();
      if (state.selectedId) {
        // Keep the editor in sync after a save/delete of another tab.
        if (findCampaign(state.selectedId)) renderEditor();
        else closeEditor();
      }
    } catch (error) {
      if (requestId !== state.requestId) return;
      showAlert("campaignsAlert", errorText(error));
    }
  }

  async function loadCampaignDetail(id) {
    const requestId = ++state.detailRequestId;
    try {
      const data = await api("/admin/campaigns/" + encodeURIComponent(id));
      if (requestId !== state.detailRequestId) return;
      if (String(state.selectedId) !== String(id)) return;
      applySavedCampaign(data);
    } catch (error) {
      if (requestId !== state.detailRequestId) return;
      if (error && error.status === 404) return;
      showAlert("campaignEditorAlert", errorText(error));
    }
  }

  async function createCampaign(event) {
    event.preventDefault();
    const nameInput = el("campaignName");
    const name = nameInput ? nameInput.value.trim() : "";
    if (!name) {
      nameInput?.classList.add("is-invalid");
      nameInput?.focus();
      return;
    }
    nameInput.classList.remove("is-invalid");

    const button = el("campaignCreate");
    const spinner = el("campaignCreateSpinner");
    if (button) button.disabled = true;
    if (spinner) spinner.hidden = false;
    showAlert("campaignsAlert", "");

    const level = Number(el("campaignBotLevel").value);
    const createRewardSelect = el("campaignCreateRewardCharacter");
    const rewardCharacterId = createRewardSelect ? createRewardSelect.value || null : null;
    const conditionInput = el("campaignCreateRewardCondition");
    const rewardCondition = conditionInput ? conditionInput.value.trim() || null : null;
    try {
      const campaign = await api("/admin/campaigns", {
        method: "POST",
        body: {
          name,
          bot_level: level,
          reward_character_id: rewardCharacterId,
          reward_condition: rewardCondition,
        },
      });
      const form = el("campaignCreateForm");
      if (form) form.reset();
      // form.reset() restores the markup default; force the empty "no reward"
      // option explicitly so the select is never left on a stale value.
      if (createRewardSelect) createRewardSelect.value = "";
      if (conditionInput) conditionInput.placeholder = "Complete Tower riffs";
      await refresh();
      openEditor(campaign.id);
      toast("Кампания создана как черновик. Добавьте песни и включите «Опубликована».");
    } catch (error) {
      showAlert("campaignsAlert", errorText(error));
    } finally {
      if (button) button.disabled = false;
      if (spinner) spinner.hidden = true;
    }
  }

  async function saveCampaign() {
    if (!state.selectedId) return;
    const nameInput = el("campaignEditName");
    const name = nameInput ? nameInput.value.trim() : "";
    if (!name) {
      showAlert("campaignEditorAlert", "Введите название кампании.");
      return;
    }

    const button = el("campaignSave");
    const spinner = el("campaignSaveSpinner");
    if (button) button.disabled = true;
    if (spinner) spinner.hidden = false;
    showAlert("campaignEditorAlert", "");

    const id = state.selectedId;
    const level = Number(el("campaignEditBotLevel").value);
    const rewardSelect = el("campaignRewardCharacter");
    const rewardCharacterId = rewardSelect ? rewardSelect.value || null : null;
    const conditionInput = el("campaignRewardCondition");
    const rewardCondition = conditionInput ? conditionInput.value.trim() || null : null;
    const descriptionInput = el("campaignEditDescription");
    const description = descriptionInput ? descriptionInput.value.trim() || null : null;
    try {
      const original = state.original || {};
      const metadataChanged =
        name !== original.name ||
        level !== Number(original.bot_level) ||
        String(rewardCharacterId || "") !== String(original.reward_character_id || "") ||
        (rewardCondition || "") !== (original.reward_condition || "") ||
        (description || "") !== (original.description || "");
      if (metadataChanged) {
        await api("/admin/campaigns/" + encodeURIComponent(id), {
          method: "PATCH",
          body: {
            name,
            bot_level: level,
            reward_character_id: rewardCharacterId,
            reward_condition: rewardCondition,
            description,
          },
        });
      }
      const saved = await api("/admin/campaigns/" + encodeURIComponent(id) + "/songs", {
        method: "PUT",
        body: {
          songs: state.draftSongs.map((song) => ({
            song_id: song.song_id,
            bot_level: clampBotLevel(song.bot_level, level),
          })),
        },
      });
      toast("Кампания сохранена.");
      await refresh();
      openEditor(saved.id);
    } catch (error) {
      showAlert("campaignEditorAlert", errorText(error));
    } finally {
      if (button) button.disabled = false;
      if (spinner) spinner.hidden = true;
    }
  }

  function applySavedCampaign(saved) {
    if (!saved) return;
    const index = state.campaigns.findIndex(
      (campaign) => String(campaign.id) === String(saved.id),
    );
    if (index >= 0) state.campaigns[index] = saved;
    if (String(state.selectedId) === String(saved.id)) {
      // The detail responses always carry the tester list; the collection only
      // carries the count, so an absent array keeps what the editor already has.
      if (Array.isArray(saved.access_users)) {
        state.accessUsers = saved.access_users.slice();
      }
      // Keep the unsaved stage draft and text inputs; only the server-owned
      // fields (cover, description, publication) change.
      state.original = {
        ...(state.original || {}),
        description: saved.description || null,
        cover_image_url: saved.cover_image_url || null,
        is_published: !!saved.is_published,
        is_elite: !!saved.is_elite,
      };
      renderEditor();
    }
    renderList();
  }

  async function togglePublished(event) {
    if (!state.selectedId) return;
    const checkbox = event.target;
    const id = state.selectedId;
    const published = !!checkbox.checked;
    checkbox.disabled = true;
    showAlert("campaignEditorAlert", "");
    try {
      const saved = await api("/admin/campaigns/" + encodeURIComponent(id), {
        method: "PATCH",
        body: { is_published: published },
      });
      applySavedCampaign(saved);
      const invisible = Number(saved.published_song_count) === 0;
      if (published && invisible) {
        // The switch is saved immediately, so say right away that the tower is
        // still not in the game: what hides it is the stage list.
        toast(
          "Башня опубликована, но в игре не появится: нужна хотя бы одна опубликованная песня в этапах.",
          "warning",
        );
      } else {
        toast(
          published
            ? "Башня опубликована."
            : "Башня снята с публикации и скрыта от игроков.",
        );
      }
    } catch (error) {
      // Never leave the switch showing a state the server rejected.
      const campaign = findCampaign(id);
      if (campaign) checkbox.checked = !!campaign.is_published;
      showAlert("campaignEditorAlert", errorText(error));
    } finally {
      checkbox.disabled = false;
    }
  }

  async function toggleElite(event) {
    if (!state.selectedId) return;
    const checkbox = event.target;
    const id = state.selectedId;
    const elite = !!checkbox.checked;
    checkbox.disabled = true;
    showAlert("campaignEditorAlert", "");
    try {
      const saved = await api("/admin/campaigns/" + encodeURIComponent(id), {
        method: "PATCH",
        body: { is_elite: elite },
      });
      applySavedCampaign(saved);
      toast(elite ? "Башня отмечена как элитная." : "Отметка ELITE снята.");
    } catch (error) {
      // Same rollback rule as the publication switch.
      const campaign = findCampaign(id);
      if (campaign) checkbox.checked = !!campaign.is_elite;
      showAlert("campaignEditorAlert", errorText(error));
    } finally {
      checkbox.disabled = false;
    }
  }

  function scheduleAccessSearch() {
    const input = el("campaignAccessSearch");
    if (!input) return;
    const term = input.value.trim();
    if (state.accessTimer) clearTimeout(state.accessTimer);
    state.accessTimer = null;
    if (term.length < ACCESS_SEARCH_MIN) {
      state.accessResults = [];
      state.accessSearched = false;
      renderAccessResults();
      return;
    }
    // Debounced so typing a login issues one request, not one per keystroke.
    state.accessTimer = setTimeout(() => {
      state.accessTimer = null;
      runAccessSearch(term);
    }, ACCESS_SEARCH_DEBOUNCE);
  }

  async function runAccessSearch(term) {
    const requestId = ++state.accessRequestId;
    try {
      const data = await api(
        "/admin/users?search=" + encodeURIComponent(term) + "&limit=8",
      );
      if (requestId !== state.accessRequestId) return;
      state.accessResults = (data && data.items) || [];
      state.accessSearched = true;
      renderAccessResults();
    } catch (error) {
      if (requestId !== state.accessRequestId) return;
      showAlert("campaignEditorAlert", errorText(error));
    }
  }

  async function addCampaignAccess(userId) {
    if (!state.selectedId) return;
    if (state.accessUsers.some((user) => String(user.id) === String(userId))) return;
    showAlert("campaignEditorAlert", "");
    try {
      const saved = await api(
        "/admin/campaigns/" + encodeURIComponent(state.selectedId) + "/access",
        { method: "POST", body: { user_ids: [userId] } },
      );
      applySavedCampaign(saved);
      // The picked account is now in the list, so the search is effectively done.
      resetAccessSearch();
      renderEditor();
      toast("Доступ выдан.");
    } catch (error) {
      showAlert("campaignEditorAlert", errorText(error));
    }
  }

  async function removeCampaignAccess(userId) {
    if (!state.selectedId) return;
    const user = state.accessUsers.find((item) => String(item.id) === String(userId));
    const label = user ? user.display_name || user.username : "игрока";
    if (!window.confirm(`Убрать доступ игрока «${label}»?`)) return;
    showAlert("campaignEditorAlert", "");
    try {
      const saved = await api(
        "/admin/campaigns/" +
          encodeURIComponent(state.selectedId) +
          "/access/" +
          encodeURIComponent(userId),
        { method: "DELETE" },
      );
      applySavedCampaign(saved);
      toast("Доступ отозван.");
    } catch (error) {
      showAlert("campaignEditorAlert", errorText(error));
    }
  }

  async function uploadCover() {
    if (!state.selectedId) return;
    const input = el("campaignCoverFile");
    const file = input && input.files && input.files[0];
    if (!file) {
      showAlert("campaignEditorAlert", "Выберите файл обложки.");
      return;
    }
    if (file.size > MAX_COVER_BYTES) {
      showAlert("campaignEditorAlert", "Файл больше 2 МБ.");
      return;
    }

    const button = el("campaignCoverUpload");
    const spinner = el("campaignCoverSpinner");
    if (button) button.disabled = true;
    if (spinner) spinner.hidden = false;
    showAlert("campaignEditorAlert", "");

    try {
      const form = new FormData();
      form.append("file", file);
      const saved = await api(
        "/admin/campaigns/" + encodeURIComponent(state.selectedId) + "/cover",
        { method: "POST", body: form },
      );
      if (input) input.value = "";
      applySavedCampaign(saved);
      toast("Обложка обновлена.");
    } catch (error) {
      showAlert("campaignEditorAlert", errorText(error));
    } finally {
      if (button) button.disabled = false;
      if (spinner) spinner.hidden = true;
    }
  }

  async function removeCover() {
    if (!state.selectedId) return;
    if (!window.confirm("Удалить обложку кампании?")) return;

    const button = el("campaignCoverRemove");
    if (button) button.disabled = true;
    showAlert("campaignEditorAlert", "");
    try {
      const saved = await api(
        "/admin/campaigns/" + encodeURIComponent(state.selectedId) + "/cover",
        { method: "DELETE" },
      );
      applySavedCampaign(saved);
      toast("Обложка удалена.");
    } catch (error) {
      showAlert("campaignEditorAlert", errorText(error));
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function deleteCampaign(id) {
    const campaign = findCampaign(id);
    const name = campaign ? campaign.name : "кампанию";
    if (!window.confirm(`Удалить кампанию «${name}»? Список этапов будет удалён.`)) return;
    try {
      await api("/admin/campaigns/" + encodeURIComponent(id), { method: "DELETE" });
      if (String(state.selectedId) === String(id)) closeEditor();
      await refresh();
      toast("Кампания удалена.");
    } catch (error) {
      showAlert("campaignsAlert", errorText(error));
    }
  }

  function addStage() {
    const select = el("campaignSongSelect");
    const songId = select ? select.value : "";
    if (!songId) {
      toast("Сначала выберите песню в списке.", "warning");
      return;
    }
    if (state.draftSongs.some((song) => String(song.song_id) === String(songId))) {
      toast("Эта песня уже добавлена в кампанию.", "warning");
      return;
    }
    const song = state.songs.find((item) => String(item.id) === String(songId));
    if (!song) return;
    // A newly added stage starts with the campaign default level (as currently
    // picked in the editor, even before it is saved).
    const defaultLevel = clampBotLevel(
      el("campaignEditBotLevel")?.value,
      state.original?.bot_level ?? 1,
    );
    state.draftSongs.push({
      song_id: song.id,
      slug: song.slug,
      title: song.title,
      difficulty: song.difficulty,
      is_published: song.is_published,
      bot_level: defaultLevel,
    });
    if (select) select.value = "";
    renderEditor();
  }

  function moveStage(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= state.draftSongs.length) return;
    const [song] = state.draftSongs.splice(index, 1);
    state.draftSongs.splice(target, 0, song);
    renderEditor();
  }

  function removeStage(index) {
    state.draftSongs.splice(index, 1);
    renderEditor();
  }

  /* ---------- wiring ---------- */

  function init() {
    el("campaignsReload")?.addEventListener("click", () => {
      refresh().catch((error) => showAlert("campaignsAlert", errorText(error)));
    });
    el("campaignCreateForm")?.addEventListener("submit", createCampaign);
    // The unlock text defaults to "Complete <name>"; mirror the name as it is
    // typed so the administrator sees the effective default.
    el("campaignName")?.addEventListener("input", (event) => {
      const condition = el("campaignCreateRewardCondition");
      if (!condition) return;
      const typed = event.target.value.trim();
      condition.placeholder = typed ? "Complete " + typed : "Complete Tower riffs";
    });
    el("campaignSave")?.addEventListener("click", saveCampaign);
    el("campaignDelete")?.addEventListener("click", () => {
      if (state.selectedId) deleteCampaign(state.selectedId);
    });
    el("campaignEditorClose")?.addEventListener("click", () => {
      if (!confirmDiscard()) return;
      closeEditor();
    });
    el("campaignCoverUpload")?.addEventListener("click", uploadCover);
    el("campaignCoverRemove")?.addEventListener("click", removeCover);
    // Publication and the tester list save immediately: they are independent
    // actions, so they are never mixed with the unsaved SAVE fields.
    el("campaignEditPublished")?.addEventListener("change", togglePublished);
    el("campaignEditElite")?.addEventListener("change", toggleElite);
    el("campaignAccessSearch")?.addEventListener("input", scheduleAccessSearch);
    el("campaignAccessResults")?.addEventListener("click", (event) => {
      const add = event.target.closest("[data-access-add]");
      if (add) addCampaignAccess(add.getAttribute("data-access-add"));
    });
    el("campaignAccessList")?.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-access-remove]");
      if (remove) removeCampaignAccess(remove.getAttribute("data-access-remove"));
    });
    el("campaignSongAdd")?.addEventListener("click", addStage);
    el("campaignsBody")?.addEventListener("click", (event) => {
      const edit = event.target.closest("[data-campaign-edit]");
      if (edit) {
        openEditor(edit.getAttribute("data-campaign-edit"));
        return;
      }
      const remove = event.target.closest("[data-campaign-delete]");
      if (remove) deleteCampaign(remove.getAttribute("data-campaign-delete"));
    });
    el("campaignSongsList")?.addEventListener("click", (event) => {
      const up = event.target.closest("[data-stage-up]");
      if (up) {
        moveStage(Number(up.getAttribute("data-stage-up")), -1);
        return;
      }
      const down = event.target.closest("[data-stage-down]");
      if (down) {
        moveStage(Number(down.getAttribute("data-stage-down")), 1);
        return;
      }
      const remove = event.target.closest("[data-stage-remove]");
      if (remove) removeStage(Number(remove.getAttribute("data-stage-remove")));
    });
    // Per-stage bot level lives in the draft state, so it survives reordering,
    // adding and removing other stages until SAVE.
    el("campaignSongsList")?.addEventListener("change", (event) => {
      const select = event.target.closest("[data-stage-level]");
      if (!select) return;
      const index = Number(select.getAttribute("data-stage-level"));
      if (!Number.isInteger(index) || index < 0 || index >= state.draftSongs.length) return;
      state.draftSongs[index].bot_level = clampBotLevel(select.value, 1);
      renderDirty();
    });

    // The metadata fields are saved by SAVE as well: keep the "не сохранено"
    // marker honest while they are edited.
    ["campaignEditName", "campaignEditBotLevel", "campaignRewardCharacter",
      "campaignRewardCondition", "campaignEditDescription"].forEach((id) => {
      el(id)?.addEventListener("input", renderDirty);
      el(id)?.addEventListener("change", renderDirty);
    });

    // Leaving the page with a stage draft must not be silent either.
    window.addEventListener("beforeunload", (event) => {
      if (!isEditorDirty()) return;
      event.preventDefault();
      event.returnValue = "";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.FFAdminCampaigns = {
    show() {
      // Lazy first load, refresh on every later visit.
      refresh().catch((error) => showAlert("campaignsAlert", errorText(error)));
    },
    refresh() {
      return refresh();
    },
  };
})();
