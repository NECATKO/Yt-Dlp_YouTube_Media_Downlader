(() => {
  "use strict";

  const SESSION_TOKEN =
    document.querySelector('meta[name="session-token"]')?.getAttribute("content") || "";

  const state = {
    status: null,
    downloadMode: "mp4",
    presets: { url: "balanced", local: "balanced" },
    presetsTouched: { url: false, local: false },
    customTouched: { url: false, local: false }, // FPS or width typed in by the user
    localSource: null, // { type: "upload" | "path", uploadId?, path?, filename, info }
    activeJobId: null,
    activeEventSource: null,
    activeJobPicked: false, // the user chose it from the history: do not switch away
    activeJobUnfinished: false, // as far as this page knows; false once its end was shown
    missingRecords: 0, // of the last archive check, for the repair question
    modalGif: null,
    picker: null, // the list shown to pick from; see showPicker
    proxyUntouched: false,
    ntfyTokenUntouched: false,
    tgTokenUntouched: false,
    phoneData: null,
    phoneEpIndex: 0,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ---------- Helpers ----------

  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => {
      el.hidden = true;
    }, 3200);
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    let val = bytes;
    let i = 0;
    while (val >= 1024 && i < units.length - 1) {
      val /= 1024;
      i += 1;
    }
    return i === 0 ? `${Math.round(val)} B` : `${val.toFixed(1)} ${units[i]}`;
  }

  function formatTime(secs) {
    if (!Number.isFinite(secs) || secs < 0) return "00:00";
    // Rounded first: 12.97 is 13.0, not "12" and "10" tenths.
    const tenths = Math.round(secs * 10);
    const whole = Math.floor(tenths / 10);
    const h = Math.floor(whole / 3600);
    const m = Math.floor((whole % 3600) / 60);
    const s = whole % 60;
    const fracStr = secs % 1 >= 0.05 ? `.${tenths % 10}` : "";
    const mm = String(m).padStart(2, "0");
    const ss = String(s).padStart(2, "0");
    return h > 0 ? `${String(h).padStart(2, "0")}:${mm}:${ss}${fracStr}` : `${mm}:${ss}${fracStr}`;
  }

  function parseTimeQuick(str) {
    const text = (str || "").trim();
    if (!text) return null;
    const parts = text.split(":").map(Number);
    if (parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
    if (parts.length === 1) return parts[0];
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return null;
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.method && options.method !== "GET") {
      headers["X-Session-Token"] = SESSION_TOKEN;
    }
    if (options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.json);
      delete options.json;
    }
    const resp = await fetch(path, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  function copyText(text) {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(
        () => toast("Copied to clipboard"),
        () => toast(text)
      );
    } else {
      toast(text);
    }
  }

  // ---------- Theme ----------

  function initTheme() {
    const saved = localStorage.getItem("ytdlp_theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    }
    $("#theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("ytdlp_theme", next);
    });
  }

  // ---------- Tabs ----------

  function initTabs() {
    $$(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        $$(".tab").forEach((b) => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-selected", String(b === btn));
        });
        $$(".tab-panel").forEach((panel) => {
          panel.hidden = panel.id !== `tab-${target}`;
        });
        if (target === "gallery") loadGallery();
      });
    });
  }

  function initSections() {
    $$(".section-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $$(".section-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-pressed", String(b === btn));
        });
        $$("[data-section-panel]").forEach((panel) => {
          panel.hidden = panel.dataset.sectionPanel !== btn.dataset.section;
        });
      });
    });
  }

  // ---------- Status & Settings ----------

  // Saving one of the two settings forms leaves unsaved changes in the other alone.
  function applyStatus(data, { general = true, notifications = true } = {}) {
    state.status = data;
    $("#app-version").textContent = `v${data.version}`;

    const toolMap = data.tools || {};
    $$("#tool-pills .pill").forEach((pill) => {
      const key = pill.dataset.tool;
      const ok = Boolean(toolMap[key]);
      pill.classList.toggle("ok", ok);
      pill.classList.toggle("miss", !ok);
      if (key === "yt_dlp" && toolMap.yt_dlp_version) {
        pill.title = `yt-dlp ${toolMap.yt_dlp_version}`;
      }
    });

    const audioFmt = data.settings.audio.audio_format;
    const audioLabel = audioFmt === "best" ? "SOURCE" : audioFmt.toUpperCase();
    $("#dl-audio-label").textContent = audioLabel;
    $("#audio-note-fmt").textContent = audioLabel;

    $("#gallery-folder-label").textContent = `Folder: ${data.folders.gifs_dir}`;
    $("#settings-path-label").textContent = `File: ${data.folders.config_file}`;

    // "Open Folder" opens it on the computer, so a phone does not offer it.
    document.body.classList.toggle("local-client", Boolean(data.local_client));

    // Phone indicator dot
    const phoneDot = $("#phone-dot");
    if (phoneDot) phoneDot.hidden = !data.allow_lan;

    if (general) applyGeneralSettings(data);
    if (notifications) applyNotificationSettings(data.settings.notifications || {});
  }

  function applyGeneralSettings(data) {
    $("#set-videos-dir").value = data.folders.videos_dir || "";
    $("#set-music-dir").value = data.folders.music_dir || "";
    $("#set-video-max-height").value = data.settings.video.max_height ?? "";
    $("#set-audio-format").value = data.settings.audio.audio_format;
    $("#set-audio-quality").value = data.settings.audio.audio_quality;
    $("#set-gif-preset").value = data.settings.gif.preset;
    applySavedGifPreset(data.settings.gif.preset);
    applySavedCustomGif(data.settings.gif);
    $("#set-gif-fps").value = data.settings.gif.fps;
    $("#set-gif-width").value = data.settings.gif.width ?? "";
    $("#set-rate-limit").value = data.settings.download.rate_limit || "";
    $("#set-proxy").value = data.settings.download.proxy_display || "";
    state.proxyUntouched = Boolean(data.settings.download.proxy_display);
    $("#set-embed-thumb").checked = Boolean(data.settings.video.embed_thumbnail);
    $("#set-embed-subs").checked = Boolean(data.settings.video.embed_subtitles);
    $("#set-gif-keep-source").checked = Boolean(data.settings.gif.keep_source);
    $("#url-gif-keep").checked = Boolean(data.settings.gif.keep_source);
  }

  function applyNotificationSettings(notif) {
    $("#notif-enabled").checked = Boolean(notif.enabled);
    $("#notif-on-success").checked = notif.notify_on_success !== false;
    $("#notif-on-failure").checked = notif.notify_on_failure !== false;
    $("#notif-ntfy-topic").value = notif.ntfy_topic || "";
    $("#notif-ntfy-server").value = notif.ntfy_server || "https://ntfy.sh";
    $("#notif-ntfy-token").value = notif.has_ntfy_token ? "••••••••" : "";
    state.ntfyTokenUntouched = Boolean(notif.has_ntfy_token);
    $("#notif-tg-token").value = notif.has_telegram_token ? "••••••••" : "";
    state.tgTokenUntouched = Boolean(notif.has_telegram_token);
    $("#notif-tg-chat").value = notif.telegram_chat_id || "";
  }

  async function refreshStatus() {
    try {
      const data = await api("/api/status");
      applyStatus(data);
    } catch (err) {
      toast(`Status error: ${err.message}`);
    }
  }

  // ---------- Download Tab ----------

  const DOWNLOAD_MODES = ["mp4", "mp3", "gif", "archive"];
  const MODE_NAMES = { mp4: "Video", mp3: "Audio", gif: "GIF", archive: "Archive" };
  const CHOICES_KEY = "ytdlp_choices";

  function selectMode(mode) {
    const picker = state.picker;
    // A GIF takes one video, and of a channel's tab archive mode takes the whole channel.
    const crossed = (mode === "archive") !== (state.downloadMode === "archive");
    if (picker && (mode === "gif" || (picker.tab && crossed))) closePicker();
    state.downloadMode = mode;
    $$("#dl-mode-grid .mode-card").forEach((c) =>
      c.classList.toggle("active", c.dataset.mode === mode)
    );
    DOWNLOAD_MODES.forEach((m) => {
      $(`#opts-${m}`).hidden = m !== mode;
    });
    if (state.picker) renderPicker();
    else labelSubmit();
  }

  function labelSubmit() {
    const picker = state.picker;
    let text = state.downloadMode === "gif" ? "Download & Create GIF" : "Start Download";
    if (picker) {
      const count = pickedIds().length;
      text = count === 1 ? "Download 1 video" : `Download ${count} videos`;
    }
    $("#dl-submit").textContent = text;
    $("#dl-submit").disabled = Boolean(picker) && !pickedIds().length;
  }

  // ---------- Picking videos from a list ----------

  const PICKER_PAGE = 60;

  // The picture comes from YouTube directly, around the proxy of the settings: with one
  // set, the page asks for none.
  function thumbUrl(id) {
    if (!id || state.status?.settings?.download?.proxy_display) return "";
    return `https://i.ytimg.com/vi/${encodeURIComponent(id)}/mqdefault.jpg`;
  }

  // Already downloaded in the mode chosen now: yt-dlp would skip it.
  const isDone = (v) => v.done.includes(state.downloadMode);

  function pickedIds() {
    const { items, off } = state.picker;
    return items.filter((v) => !isDone(v) && !off.has(v.id)).map((v) => v.id);
  }

  function showPicker({ items, tab }) {
    state.picker = {
      items,
      tab,
      off: new Set(), // what the user does not want
      kind: "all",
      find: "",
      shown: PICKER_PAGE,
    };
    const shorts = items.filter((v) => v.short).length;
    $("#picker-kinds").hidden = !shorts || shorts === items.length;
    $("#picker-search").value = "";
    $("#dl-picker").hidden = false;
    document.body.classList.add("picking");
    renderPicker();
  }

  function closePicker() {
    if (!state.picker) return;
    state.picker = null;
    $("#dl-picker").hidden = true;
    $("#dl-checked").hidden = true;
    document.body.classList.remove("picking");
    labelSubmit();
  }

  function pickerView() {
    const { items, kind, find } = state.picker;
    const text = find.toLocaleLowerCase();
    return items.filter(
      (v) =>
        (kind === "all" || (kind === "short") === v.short) &&
        v.title.toLocaleLowerCase().includes(text)
    );
  }

  function pickerCard(v) {
    const length = v.duration ? formatTime(Math.round(v.duration)) : "";
    const done = isDone(v);
    const note = done ? "Downloaded" : v.short ? "Short" : length;
    const image = thumbUrl(v.id);
    return `
      <label class="pick${done ? " done" : ""}">
        <input type="checkbox" data-id="${escapeHtml(v.id)}" ${done || state.picker.off.has(v.id) ? "" : "checked"} ${done ? "disabled" : ""} />
        <span class="pick-frame">
          ${image ? `<img src="${escapeHtml(image)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ""}
          ${note ? `<span class="pick-note">${note}</span>` : ""}
        </span>
        <span class="pick-title" title="${escapeHtml(v.title)}">${escapeHtml(v.title || v.id)}</span>
      </label>`;
  }

  function renderPicker() {
    const picker = state.picker;
    const view = pickerView();
    $("#picker-grid").innerHTML = view.length
      ? view.slice(0, picker.shown).map(pickerCard).join("")
      : `<p class="muted small">No video matches.</p>`;
    $("#picker-more").hidden = view.length <= picker.shown;
    $("#picker-more").textContent = `Show more (${view.length - picker.shown} left)`;
    $$("#picker-kinds button").forEach((b) => {
      b.classList.toggle("active", b.dataset.kind === picker.kind);
      b.setAttribute("aria-pressed", String(b.dataset.kind === picker.kind));
    });
    labelSubmit();
  }

  // "Select all" and "none" act on what the filter shows, not on the videos it hides.
  function pickShown(on) {
    pickerView().forEach((v) => state.picker.off[on ? "delete" : "add"](v.id));
    renderPicker();
  }

  // The part of a download request that says which videos of the list are wanted.
  function pickedOptions() {
    const everything = state.picker.items.every((v) => isDone(v) || !state.picker.off.has(v.id));
    return { playlist_all: true, ...(everything ? {} : { only: pickedIds() }) };
  }

  function initPicker() {
    $("#picker-grid").addEventListener("change", (e) => {
      const id = e.target.dataset.id;
      if (!id || !state.picker) return;
      state.picker.off[e.target.checked ? "delete" : "add"](id);
      labelSubmit();
    });
    $("#picker-kinds").addEventListener("click", (e) => {
      const button = e.target.closest("[data-kind]");
      if (!button) return;
      Object.assign(state.picker, { kind: button.dataset.kind, shown: PICKER_PAGE });
      renderPicker();
    });
    $("#picker-search").addEventListener("input", (e) => {
      Object.assign(state.picker, { find: e.target.value.trim(), shown: PICKER_PAGE });
      renderPicker();
    });
    // Enter in the search must not start the download.
    $("#picker-search").addEventListener("keydown", (e) => {
      if (e.key === "Enter") e.preventDefault();
    });
    $("#picker-all").addEventListener("click", () => pickShown(true));
    $("#picker-none").addEventListener("click", () => pickShown(false));
    $("#picker-more").addEventListener("click", () => {
      state.picker.shown += PICKER_PAGE;
      renderPicker();
    });
    $("#dl-url").addEventListener("input", closePicker);
  }

  function showContainerChoice() {
    $("#dl-container-wrap").hidden = $("#dl-profile").value !== "quality";
  }

  // The "entire list" boxes are left out on purpose: a box still ticked from last week
  // would download a whole channel.
  function saveChoices() {
    const choices = {
      mode: state.downloadMode,
      profile: $("#dl-profile").value,
      container: $("#dl-container").value,
    };
    localStorage.setItem(CHOICES_KEY, JSON.stringify(choices));
  }

  function restoreChoices() {
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem(CHOICES_KEY));
    } catch {
      // damaged: start with the defaults
    }
    if (!saved) return;
    if (DOWNLOAD_MODES.includes(saved.mode)) selectMode(saved.mode);
    if (["compatibility", "quality"].includes(saved.profile)) $("#dl-profile").value = saved.profile;
    if (["mkv", "mp4"].includes(saved.container)) $("#dl-container").value = saved.container;
    showContainerChoice();
  }

  const pastedUrls = () => [...new Set($("#dl-url").value.split(/\s+/).filter(Boolean))];

  function wantsWholeList() {
    const box = { mp4: "#dl-playlist-mp4", mp3: "#dl-playlist-mp3" }[state.downloadMode];
    return box ? $(box).checked : true;
  }

  // Say what each link holds. Nothing is downloaded and the links stay in the box.
  async function checkUrls() {
    const urls = pastedUrls();
    const btn = $("#dl-check");
    if (!urls.length || btn.disabled) return;
    const asked = { mode: state.downloadMode, playlist_all: wantsWholeList() };
    const box = $("#dl-checked");
    const lines = [];
    const show = (kind, title, ...rest) => {
      const text = [`<strong>${escapeHtml(title)}</strong>`, ...rest.filter(Boolean).map(escapeHtml)];
      lines.push(`<div class="summary-line ${kind}">${text.join("<br>")}</div>`);
      box.innerHTML = lines.join("");
    };
    closePicker();
    btn.disabled = true;
    btn.textContent = "Checking...";
    box.innerHTML = '<div class="summary-line info">Checking...</div>';
    box.hidden = false;
    try {
      for (const url of urls) {
        try {
          const found = await api("/api/check-url", { method: "POST", json: { url, ...asked } });
          show(found.note ? "warn" : "ok", found.title, found.channel, found.detail, found.note);
          // Not if the link or the mode was changed while the answer was on its way.
          const current = pastedUrls().join() === url && state.downloadMode === asked.mode;
          if (found.items?.length && current) showPicker(found);
        } catch (err) {
          show("error", url, err.message);
        }
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "Check URL";
    }
  }

  // Ask for every link with the same options. The refused ones stay in the box.
  async function startDownloads(urls, options) {
    const refused = [];
    let first = null;
    for (const url of urls) {
      try {
        const res = await api("/api/jobs/download", { method: "POST", json: { url, ...options } });
        first ??= res.job.id;
      } catch (err) {
        refused.push({ url, reason: err.message });
      }
    }
    closePicker();
    $("#dl-url").value = refused.map((r) => r.url).join("\n");
    const box = $("#dl-refused");
    box.innerHTML = refused
      .map(
        (r) =>
          `<div class="summary-line error"><strong>${escapeHtml(r.url)}</strong><br>${escapeHtml(r.reason)}</div>`
      )
      .join("");
    box.hidden = !refused.length;
    if (first) watchJob(first);
    loadJobsHistory();
  }

  function initDownloadForm() {
    $$("#dl-mode-grid .mode-card").forEach((card) => {
      card.addEventListener("click", () => {
        selectMode(card.dataset.mode);
        saveChoices();
      });
    });

    $("#dl-profile").addEventListener("change", () => {
      showContainerChoice();
      saveChoices();
    });
    $("#dl-container").addEventListener("change", saveChoices);
    restoreChoices();

    // The box takes several lines, but Enter goes on starting the download.
    $("#dl-url").addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
      e.preventDefault();
      $("#download-form").requestSubmit();
    });

    $("#dl-paste").addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (!text) return;
        closePicker();
        $("#dl-url").value = text.trim();
      } catch {
        toast("Clipboard paste blocked by browser; paste with Ctrl+V");
      }
    });

    $("#dl-check").addEventListener("click", checkUrls);
    initPicker();

    initPresetGrids();

    $("#download-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const urls = pastedUrls();
      const submitBtn = $("#dl-submit");
      if (!urls.length || submitBtn.disabled) return;

      const mode = state.downloadMode;
      const options = {
        mode,
        playlist_all: wantsWholeList(),
        mp4_profile: $("#dl-profile").value,
        container: $("#dl-container").value,
        ...(state.picker ? pickedOptions() : {}),
      };

      if (mode === "gif") {
        options.gif = collectGifOptions("url");
      }

      $("#dl-checked").hidden = true;
      submitBtn.disabled = true;
      try {
        await startDownloads(urls, options);
      } finally {
        submitBtn.disabled = false;
        labelSubmit();
      }
    });
  }

  // The saved default preset starts both forms, until the user picks another card.
  function applySavedGifPreset(saved) {
    $$(".preset-grid").forEach((grid) => {
      const scope = grid.dataset.scope;
      if (state.presetsTouched[scope]) return;
      const card = grid.querySelector(`.preset-card[data-preset="${saved}"]`);
      if (!card) return;
      state.presets[scope] = saved;
      grid.querySelectorAll(".preset-card").forEach((c) => c.classList.toggle("active", c === card));
      $(`#${scope}-gif-custom`).hidden = true;
    });
  }

  // The saved custom FPS and width start both forms too, until the user types others.
  function applySavedCustomGif(gif) {
    ["url", "local"].forEach((scope) => {
      if (state.customTouched[scope]) return;
      $(`#${scope}-gif-fps`).value = gif.fps;
      $(`#${scope}-gif-width`).value = gif.width ?? "";
    });
  }

  function initPresetGrids() {
    ["url", "local"].forEach((scope) => {
      ["fps", "width"].forEach((name) => {
        $(`#${scope}-gif-${name}`).addEventListener("input", () => {
          state.customTouched[scope] = true;
        });
      });
    });
    $$(".preset-grid").forEach((grid) => {
      const scope = grid.dataset.scope;
      grid.querySelectorAll(".preset-card").forEach((card) => {
        card.addEventListener("click", () => {
          const preset = card.dataset.preset;
          state.presets[scope] = preset;
          state.presetsTouched[scope] = true;
          grid.querySelectorAll(".preset-card").forEach((c) => c.classList.toggle("active", c === card));
          $(`#${scope}-gif-custom`).hidden = preset !== "custom";
        });
      });
    });
  }

  function collectGifOptions(scope) {
    const preset = state.presets[scope];
    const start = $(`#${scope}-gif-start`).value.trim();
    const end = $(`#${scope}-gif-end`).value.trim();
    const loop = $(`#${scope}-gif-loop`).checked ? 0 : -1;
    const keepSource = scope === "url" ? $("#url-gif-keep").checked : false;

    const allowLong = $(`#${scope}-gif-long`).checked;

    const opts = { preset, start, end, loop, keep_source: keepSource, allow_long: allowLong };
    if (preset === "custom") {
      opts.fps = Number($(`#${scope}-gif-fps`).value) || 15;
      const wVal = $(`#${scope}-gif-width`).value.trim();
      opts.width = wVal ? Number(wVal) : null;
      opts.dither = $(`#${scope}-gif-dither`).value;
    }
    return opts;
  }

  // ---------- Local Video -> GIF Tab ----------

  function showLocalPreview(srcUrl, info, labelName) {
    const box = $("#local-preview-box");
    const player = $("#local-video-player");
    player.src = srcUrl;
    box.hidden = false;

    const chips = [];
    if (labelName) chips.push(labelName);
    if (info?.width && info?.height) chips.push(`${info.width}×${info.height}`);
    if (info?.duration_formatted) chips.push(info.duration_formatted);
    if (info?.fps) chips.push(`${info.fps} fps`);
    if (info?.size_bytes) chips.push(formatBytes(info.size_bytes));
    $("#local-video-meta").innerHTML = chips
      .map((c) => `<span class="chip">${escapeHtml(c)}</span>`)
      .join("");
    $("#local-gif-submit").disabled = false;
    updateTrimDurationPill();
  }

  function updateTrimDurationPill() {
    const pill = $("#local-trim-duration");
    const s = parseTimeQuick($("#local-gif-start").value);
    const e = parseTimeQuick($("#local-gif-end").value);
    const total = state.localSource?.info?.duration ?? null;
    if (s === null && e === null) {
      pill.hidden = true;
      return;
    }
    const start = s ?? 0;
    const end = e ?? total;
    if (end !== null && end > start) {
      pill.textContent = `Clip length: ${(end - start).toFixed(1)}s`;
      pill.hidden = false;
    } else if (end !== null && end <= start) {
      pill.textContent = "End must be after start";
      pill.hidden = false;
    } else {
      pill.hidden = true;
    }
  }

  function uploadLocalFile(file) {
    if (!file) return;
    const barWrap = $("#upload-progress-wrap");
    const barFill = $("#upload-progress-fill");
    const barText = $("#upload-progress-text");
    barWrap.hidden = false;
    barFill.style.width = "0%";
    barText.textContent = `Uploading ${file.name}...`;

    const objectUrl = URL.createObjectURL(file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.setRequestHeader("X-Session-Token", SESSION_TOKEN);
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable) {
        const pct = Math.round((evt.loaded / evt.total) * 100);
        barFill.style.width = `${pct}%`;
        barText.textContent = `Uploading ${file.name} (${pct}%)`;
      }
    };

    xhr.onload = () => {
      barWrap.hidden = true;
      let data = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        // ignore
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        state.localSource = {
          type: "upload",
          uploadId: data.upload_id,
          filename: data.filename,
          info: data.info,
        };
        $("#local-path-input").value = "";
        showLocalPreview(objectUrl, data.info, data.filename);
        toast(`Loaded ${data.filename}`);
      } else {
        URL.revokeObjectURL(objectUrl);
        toast(data.error || "Upload failed");
      }
    };

    xhr.onerror = () => {
      barWrap.hidden = true;
      URL.revokeObjectURL(objectUrl);
      toast("Network error during upload");
    };

    xhr.send(file);
  }

  function initLocalGifTab() {
    const dropzone = $("#dropzone");
    const fileInput = $("#local-file-input");

    dropzone.addEventListener("click", () => fileInput.click());
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });

    fileInput.addEventListener("change", () => {
      if (fileInput.files?.[0]) uploadLocalFile(fileInput.files[0]);
      fileInput.value = "";
    });

    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      const file = e.dataTransfer?.files?.[0];
      if (file) uploadLocalFile(file);
    });

    $("#local-probe-btn").addEventListener("click", async () => {
      const path = $("#local-path-input").value.trim();
      if (!path) return;
      try {
        const res = await api("/api/probe", { method: "POST", json: { path } });
        state.localSource = {
          type: "path",
          path: res.path,
          filename: res.filename,
          info: res.info,
        };
        showLocalPreview(res.preview_url, res.info, res.filename);
        toast(`Loaded ${res.filename}`);
      } catch (err) {
        toast(err.message);
      }
    });

    const player = $("#local-video-player");
    $("#btn-mark-start").addEventListener("click", () => {
      $("#local-gif-start").value = formatTime(player.currentTime || 0);
      updateTrimDurationPill();
    });
    $("#btn-mark-end").addEventListener("click", () => {
      $("#local-gif-end").value = formatTime(player.currentTime || 0);
      updateTrimDurationPill();
    });
    $("#btn-clear-trim").addEventListener("click", () => {
      $("#local-gif-start").value = "";
      $("#local-gif-end").value = "";
      updateTrimDurationPill();
    });

    $("#local-gif-start").addEventListener("input", updateTrimDurationPill);
    $("#local-gif-end").addEventListener("input", updateTrimDurationPill);

    $("#local-gif-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.localSource) {
        toast("Drop a video or load a local path first");
        return;
      }
      const payload = { gif: collectGifOptions("local") };
      if (state.localSource.type === "upload") {
        payload.upload_id = state.localSource.uploadId;
      } else {
        payload.path = state.localSource.path;
      }
      try {
        const res = await api("/api/jobs/local-gif", { method: "POST", json: payload });
        watchJob(res.job.id);
        loadJobsHistory();
      } catch (err) {
        toast(err.message);
      }
    });
  }

  // ---------- Live Job Monitor & SSE ----------

  function escapeHtml(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function renderLogLine(line) {
    const low = line.toLowerCase();
    let cls = "";
    if (low.includes("error:") || low.includes("failed")) cls = "log-line-err";
    else if (low.includes("warning:")) cls = "log-line-warn";
    else if (line.startsWith("[gif]")) cls = "log-line-gif";
    else if (line.includes("Saved GIF") || line.includes("Command finished")) cls = "log-line-ok";
    return `<span class="${cls}">${escapeHtml(line)}</span>\n`;
  }

  function renderStatusBadge(status) {
    const badge = $("#job-status-badge");
    badge.textContent = status;
    badge.className = `status-badge ${status}`;
  }

  // "Downloading (mp4)... · Item 7 of 20 · 3.2MiB/s · ETA 01:10"
  function showStage(stage, detail) {
    $("#job-stage").textContent = [stage, detail].filter(Boolean).join(" · ");
  }

  function showProgress(msg) {
    if (msg.stage) showStage(msg.stage, msg.detail);
    if (msg.progress === null || msg.progress === undefined) return;
    const fill = $("#job-progress-fill");
    fill.classList.remove("indeterminate");
    fill.style.width = `${msg.progress}%`;
    $("#job-progress-pct").textContent = `${Math.round(msg.progress)}%`;
  }

  function gifCard(out, folderButton) {
    const meta = [
      out.width && out.height ? `${out.width}×${out.height}` : null,
      out.fps ? `${out.fps} fps` : null,
      out.size_bytes ? formatBytes(out.size_bytes) : null,
    ]
      .filter(Boolean)
      .join(" · ");
    return `
      <div class="gif-result-card">
        <img src="${escapeHtml(out.url)}" alt="${escapeHtml(out.filename)}" />
        <div class="gif-result-meta">
          <div class="gif-result-name">${escapeHtml(out.filename)}</div>
          <div class="muted small">${escapeHtml(meta)}</div>
          <div class="btn-group">
            <a class="btn btn-primary btn-sm" href="${escapeHtml(out.download_url)}" download>Download GIF</a>
            ${folderButton}
            <button type="button" class="btn btn-ghost btn-sm" data-copy="${escapeHtml(out.output)}">Copy Path</button>
          </div>
        </div>
      </div>`;
  }

  function fileCard(out, folderButton) {
    return `
      <div class="file-result-card">
        <div class="gif-result-name">${escapeHtml(out.filename)}</div>
        <div class="muted small">${out.size_bytes ? formatBytes(out.size_bytes) : ""}</div>
        <div class="btn-group">
          ${folderButton}
          <a class="btn btn-ghost btn-sm" href="${escapeHtml(out.download_url)}" download>Save to This Device</a>
          <button type="button" class="btn btn-ghost btn-sm" data-copy="${escapeHtml(out.output)}">Copy Path</button>
        </div>
      </div>`;
  }

  function renderOutputs(job) {
    const cards = (job.output_files || []).map((out, i) => {
      const reveal = `/api/jobs/${encodeURIComponent(job.id)}/files/${i}/reveal`;
      const folderButton = `<button type="button" class="btn btn-ghost btn-sm local-only" data-reveal="${escapeHtml(reveal)}">Open Folder</button>`;
      return out.kind === "gif" ? gifCard(out, folderButton) : fileCard(out, folderButton);
    });
    if (job.outputs_left_out) {
      cards.push(
        `<div class="muted small">${Number(job.outputs_left_out)} more files are in the download folder.</div>`
      );
    }
    $("#job-outputs").innerHTML = cards.join("");
  }

  function initJobPanel() {
    $("#job-outputs").addEventListener("click", async (e) => {
      const copy = e.target.closest("[data-copy]");
      if (copy) copyText(copy.dataset.copy);
      const reveal = e.target.closest("[data-reveal]");
      if (!reveal) return;
      try {
        await api(reveal.dataset.reveal, { method: "POST", json: {} });
      } catch (err) {
        toast(err.message);
      }
    });

    $("#job-history").addEventListener("click", (e) => {
      const row = e.target.closest(".history-item");
      if (row) watchJob(row.dataset.jobId, { picked: true });
    });

    $("#history-clear").addEventListener("click", async () => {
      if (!confirm("Clear the history? The downloaded files stay where they are.")) return;
      try {
        await api("/api/jobs/clear", { method: "POST", json: {} });
        loadJobsHistory();
      } catch (err) {
        toast(err.message);
      }
    });

    const retryBtn = $("#retry-job-btn");
    retryBtn.addEventListener("click", async () => {
      if (!state.activeJobId || retryBtn.disabled) return;
      retryBtn.disabled = true;
      try {
        const id = encodeURIComponent(state.activeJobId);
        const res = await api(`/api/jobs/${id}/retry`, { method: "POST", json: {} });
        watchJob(res.job.id);
        loadJobsHistory();
      } catch (err) {
        toast(err.message);
      } finally {
        retryBtn.disabled = false;
      }
    });
  }

  function showName({ name, thumb_id: thumbId }) {
    $("#job-name").textContent = name || "";
    $("#job-name").hidden = !name;
    const image = thumbUrl(thumbId);
    const thumb = $("#job-thumb");
    if (image && thumb.src !== image) thumb.src = image;
    thumb.hidden = !image;
  }

  function renderJob(job) {
    $("#active-job-empty").hidden = true;
    $("#active-job-box").hidden = false;
    renderStatusBadge(job.status);

    showStage(job.stage, job.detail);
    $("#job-title").textContent = job.title || "";
    showName(job);

    const running = isLive(job);
    $("#cancel-job-btn").hidden = !running;
    $("#retry-job-btn").hidden = !job.can_retry;

    const fill = $("#job-progress-fill");
    const pctEl = $("#job-progress-pct");
    if (job.progress !== null && job.progress !== undefined) {
      fill.classList.remove("indeterminate");
      fill.style.width = `${Math.min(100, Math.max(0, job.progress))}%`;
      pctEl.textContent = `${Math.round(job.progress)}%`;
    } else if (running) {
      fill.classList.add("indeterminate");
      fill.style.width = "35%";
      pctEl.textContent = "…";
    } else {
      fill.classList.remove("indeterminate");
      fill.style.width = job.status === "completed" ? "100%" : "0%";
      pctEl.textContent = job.status === "completed" ? "100%" : "—";
    }

    const summaryEl = $("#job-summary");
    const lines = [];
    if (job.summary?.length) {
      job.summary.forEach((s) => {
        lines.push(`<div class="summary-line ${escapeHtml(s.kind)}">${escapeHtml(s.text)}</div>`);
      });
    } else if (job.error) {
      lines.push(`<div class="summary-line error">${escapeHtml(job.error)}</div>`);
    }
    summaryEl.innerHTML = lines.join("");

    renderOutputs(job);

    if (Array.isArray(job.logs)) {
      const logEl = $("#job-logs");
      logEl.innerHTML = job.logs.map(renderLogLine).join("");
      logEl.scrollTop = logEl.scrollHeight;
    }
  }

  function isLive(job) {
    return job.status === "running" || job.status === "queued";
  }

  function watchJob(jobId, { picked = false } = {}) {
    if (state.activeEventSource) {
      state.activeEventSource.close();
      state.activeEventSource = null;
    }
    const resumed = state.activeJobId === jobId && state.activeJobUnfinished;
    state.activeJobId = jobId;
    state.activeJobPicked = picked;
    state.activeJobUnfinished = true;

    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
    state.activeEventSource = es;

    es.onmessage = (evt) => {
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch {
        return;
      }

      if (msg.type === "snapshot") {
        renderJob(msg.job);
        if (!isLive(msg.job)) {
          es.close();
          state.activeEventSource = null;
          state.activeJobUnfinished = false;
          if (resumed) {
            // It ended while this page was not connected.
            loadJobsHistory();
            loadGallery();
          }
        }
      } else if (msg.type === "log") {
        const logEl = $("#job-logs");
        logEl.insertAdjacentHTML("beforeend", renderLogLine(msg.line));
        logEl.scrollTop = logEl.scrollHeight;
        showProgress(msg);
      } else if (msg.type === "progress") {
        showProgress(msg);
      } else if (msg.type === "status") {
        if (msg.status) renderStatusBadge(msg.status);
        if (msg.name || msg.thumb_id) showName(msg);
        showProgress(msg);
      } else if (msg.type === "done") {
        es.close();
        state.activeEventSource = null;
        state.activeJobUnfinished = false;
        state.activeJobPicked = false;
        renderJob(msg.job);
        loadJobsHistory();
        loadGallery();
      }
    };

    es.onerror = () => {
      es.close();
      if (state.activeEventSource !== es) return;
      state.activeEventSource = null;
      $("#job-stage").textContent = "Connection lost, reconnecting...";
      // Soon, and then with the regular poll until the server answers.
      setTimeout(loadJobsHistory, 1000);
    };
  }

  // Connect to the job this page should be showing, unless it already is.
  function followJobs(jobs) {
    if (state.activeEventSource) return;
    if (state.activeJobUnfinished) {
      if (jobs.some((j) => j.id === state.activeJobId)) {
        watchJob(state.activeJobId, { picked: state.activeJobPicked });
        return;
      }
      state.activeJobUnfinished = false;
      state.activeJobPicked = false;
      $("#cancel-job-btn").hidden = true;
      $("#job-stage").textContent = "The server no longer has this job (it was restarted).";
    }
    // Auto-attach to a running job (super handy when opening from a phone to monitor the PC).
    if (state.activeJobPicked) return;
    // The list is newest first. Between two jobs of a line none runs: the oldest is next.
    const liveJob = jobs.find((j) => j.status === "running") || [...jobs].reverse().find(isLive);
    if (liveJob && state.activeJobId !== liveJob.id) watchJob(liveJob.id);
  }

  // Back from sleep, another app or no network. A connection from before may be dead
  // without the browser knowing, so it is replaced; the server sends the current state.
  function reconnect() {
    if (document.hidden) return;
    if (state.activeEventSource && state.activeJobUnfinished) {
      watchJob(state.activeJobId, { picked: state.activeJobPicked });
    } else loadJobsHistory();
  }

  async function loadJobsHistory() {
    try {
      const { jobs } = await api("/api/jobs");
      followJobs(jobs);
      const list = $("#job-history");
      $("#history-clear").hidden = !jobs.some((j) => !isLive(j));
      if (!jobs.length) {
        list.innerHTML = `<div class="muted small">Finished downloads are listed here.</div>`;
        return;
      }
      list.innerHTML = jobs
        .map(
          (j) => {
            const image = thumbUrl(j.thumb_id);
            const when = new Date(j.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
            return `
          <button type="button" class="history-item" data-job-id="${escapeHtml(j.id)}">
            <span class="history-thumb">${image ? `<img src="${escapeHtml(image)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ""}</span>
            <span class="history-text">
              <span class="history-item-title" title="${escapeHtml(j.title)}">${escapeHtml(j.name || j.title)}</span>
              <span class="muted small">${escapeHtml(MODE_NAMES[j.mode] || j.mode)}, ${escapeHtml(when)}</span>
            </span>
            <span class="status-badge ${escapeHtml(j.status)}">${escapeHtml(j.status)}</span>
          </button>`;
          }
        )
        .join("");
    } catch {
      // ignore
    }
  }

  // ---------- GIF Gallery ----------

  async function loadGallery() {
    try {
      const { gifs } = await api("/api/gifs");
      $("#gallery-count").textContent = String(gifs.length);
      const grid = $("#gallery-grid");
      const empty = $("#gallery-empty");
      if (!gifs.length) {
        grid.innerHTML = "";
        empty.hidden = false;
        return;
      }
      empty.hidden = true;
      grid.innerHTML = gifs
        .map(
          (g) => `
          <div class="gallery-card">
            <img class="gallery-thumb" src="${escapeHtml(g.url)}" alt="${escapeHtml(g.name)}" data-name="${escapeHtml(g.name)}" />
            <div class="gallery-info">
              <div class="gallery-name" title="${escapeHtml(g.name)}">${escapeHtml(g.name)}</div>
              <div class="gallery-actions">
                <span class="muted small">${formatBytes(g.size_bytes)}</span>
                <div class="btn-group">
                  <a class="btn btn-ghost btn-sm" href="${escapeHtml(g.download_url)}" download>Save</a>
                  <button type="button" class="btn btn-danger btn-sm del-gif-btn" data-name="${escapeHtml(g.name)}">Del</button>
                </div>
              </div>
            </div>
          </div>`
        )
        .join("");

      const byName = new Map(gifs.map((g) => [g.name, g]));
      grid.querySelectorAll(".gallery-thumb").forEach((img) => {
        img.addEventListener("click", () => openGifModal(byName.get(img.dataset.name)));
      });
      grid.querySelectorAll(".del-gif-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const name = btn.dataset.name;
          if (!confirm(`Delete ${name}?`)) return;
          try {
            await api(`/api/gifs/${encodeURIComponent(name)}`, { method: "DELETE" });
            toast(`Deleted ${name}`);
            loadGallery();
          } catch (err) {
            toast(err.message);
          }
        });
      });
    } catch (err) {
      toast(`Gallery error: ${err.message}`);
    }
  }

  function openGifModal(gif) {
    if (!gif) return;
    state.modalGif = gif;
    $("#modal-gif-name").textContent = gif.name;
    $("#modal-gif-img").src = gif.url;
    $("#modal-gif-meta").textContent = `${formatBytes(gif.size_bytes)} · ${gif.path}`;
    $("#modal-download").href = gif.download_url;
    $("#gif-modal").hidden = false;
  }

  function initModal() {
    const close = () => {
      $("#gif-modal").hidden = true;
      $("#modal-gif-img").src = "";
    };
    $("#modal-close").addEventListener("click", close);
    $("#gif-modal .modal-backdrop").addEventListener("click", close);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("#gif-modal").hidden) close();
    });
    $("#modal-copy-path").addEventListener("click", () => {
      if (state.modalGif) copyText(state.modalGif.path);
    });
  }

  // ---------- Phone / QR Access Modal ----------

  function renderPhoneModal() {
    const body = $("#phone-modal-body");
    const data = state.phoneData;
    if (!data) return;

    if (!data.allow_lan) {
      body.innerHTML = `
        <p class="note">Phone/network access is currently <strong>off</strong> (listening on localhost only).</p>
        <p class="note">Stop this server (the power button at the top), then start it with <code>bash run-gui.sh --lan</code>, <code>Run_GUI.bat --lan</code> or <code>python downloader.py gui --lan</code> to enable PIN-protected phone access with a QR code.</p>
      `;
      return;
    }

    const eps = data.endpoints || [];
    const idx = Math.min(state.phoneEpIndex, Math.max(eps.length - 1, 0));
    const active = eps[idx];

    const tabsHtml =
      eps.length > 1
        ? `<div class="ep-tabs">${eps
            .map(
              (ep, i) =>
                `<button type="button" class="ep-tab ${i === idx ? "active" : ""}" data-idx="${i}">${escapeHtml(ep.label)}</button>`
            )
            .join("")}</div>`
        : "";

    const qrHtml = active
      ? `
        <div class="muted small">${escapeHtml(active.label)}</div>
        <div class="qr-frame">${active.qr_svg || ""}</div>
        <div class="url-copy-box">
          <span>${escapeHtml(active.url)}</span>
          <button type="button" id="phone-copy-url" class="btn btn-ghost btn-sm">Copy Link</button>
        </div>`
      : `<p class="note">No LAN or Tailscale IP address was detected. Connect to Wi-Fi or Tailscale and reopen this window.</p>`;

    const wslHtml = data.wsl_portproxy_cmd
      ? `<details class="wsl-note">
          <summary>Using plain Wi-Fi without Tailscale on WSL2?</summary>
          <p style="margin:6px 0 0">Tailscale works automatically on Wi-Fi &amp; mobile data. To also expose port ${data.port} on Windows Wi-Fi, run once in an Administrator PowerShell:</p>
          <code>${escapeHtml(data.wsl_portproxy_cmd)}</code>
          <button type="button" id="phone-copy-wsl" class="btn btn-ghost btn-sm" style="margin-top:8px">Copy Command</button>
        </details>`
      : "";

    body.innerHTML = `
      <p class="note">Scan the QR code with your phone camera to open &amp; monitor <strong>yt-dlp Studio</strong> live.</p>
      ${tabsHtml}
      ${qrHtml}
      <div class="pin-box">
        <span class="muted small">6-Digit PIN</span>
        <span class="pin-code">${escapeHtml(data.pin || "------")}</span>
        <button type="button" id="phone-rotate-pin" class="btn btn-ghost btn-sm">New PIN</button>
      </div>
      ${wslHtml}
    `;

    body.querySelectorAll(".ep-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.phoneEpIndex = Number(btn.dataset.idx) || 0;
        renderPhoneModal();
      });
    });

    $("#phone-copy-url")?.addEventListener("click", () => {
      if (active) copyText(active.quick_url);
    });

    $("#phone-copy-wsl")?.addEventListener("click", () => {
      if (data.wsl_portproxy_cmd) copyText(data.wsl_portproxy_cmd);
    });

    $("#phone-rotate-pin")?.addEventListener("click", async () => {
      try {
        state.phoneData = await api("/api/phone/rotate-pin", { method: "POST", json: {} });
        renderPhoneModal();
        toast("Generated new PIN (old phone sessions logged out)");
      } catch (err) {
        toast(err.message);
      }
    });
  }

  function initPhoneModal() {
    const close = () => {
      $("#phone-modal").hidden = true;
    };
    $("#phone-modal-close").addEventListener("click", close);
    $("#phone-modal .modal-backdrop").addEventListener("click", close);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("#phone-modal").hidden) close();
    });

    $("#phone-btn").addEventListener("click", async () => {
      $("#phone-modal").hidden = false;
      $("#phone-modal-body").innerHTML = `<p class="muted">Loading network addresses...</p>`;
      try {
        state.phoneData = await api("/api/phone");
        state.phoneEpIndex = 0;
        renderPhoneModal();
      } catch (err) {
        $("#phone-modal-body").innerHTML = `<p class="summary-line error">${escapeHtml(err.message)}</p>`;
      }
    });
  }

  // ---------- Audit, Notifications & Settings ----------

  function initSettingsAndAudit() {
    $("#set-proxy").addEventListener("input", () => {
      state.proxyUntouched = false;
    });
    $("#notif-ntfy-token").addEventListener("input", () => {
      state.ntfyTokenUntouched = false;
    });
    $("#notif-tg-token").addEventListener("input", () => {
      state.tgTokenUntouched = false;
    });

    $("#notif-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        settings: {
          notifications: {
            enabled: $("#notif-enabled").checked,
            notify_on_success: $("#notif-on-success").checked,
            notify_on_failure: $("#notif-on-failure").checked,
            ntfy_topic: $("#notif-ntfy-topic").value.trim() || null,
            ntfy_server: $("#notif-ntfy-server").value.trim() || "https://ntfy.sh",
            ntfy_token: state.ntfyTokenUntouched
              ? "__KEEP__"
              : $("#notif-ntfy-token").value.trim() || null,
            telegram_bot_token: state.tgTokenUntouched
              ? "__KEEP__"
              : $("#notif-tg-token").value.trim() || null,
            telegram_chat_id: $("#notif-tg-chat").value.trim() || null,
          },
        },
      };
      try {
        const res = await api("/api/settings", { method: "POST", json: payload });
        applyStatus(res.status, { general: false });
        const fb = $("#notif-feedback");
        fb.textContent = res.issues?.length
          ? `Saved, except ${res.issues.length} invalid value(s): the saved ones were kept`
          : "Notification settings saved";
        toast(fb.textContent);
        setTimeout(() => {
          fb.textContent = "";
        }, 4000);
      } catch (err) {
        toast(err.message);
      }
    });

    $("#notif-test-btn").addEventListener("click", async () => {
      try {
        const res = await api("/api/notifications/test", { method: "POST", json: {} });
        const summary = (res.results || []).map((r) => `${r.channel}: ${r.detail}`).join(" | ");
        toast(summary || "Test notification sent!");
      } catch (err) {
        toast(err.message);
      }
    });

    $("#audit-check-btn").addEventListener("click", async () => {
      try {
        const { archives } = await api("/api/audit");
        const box = $("#audit-results");
        if (!archives.length) {
          box.innerHTML = `<p class="muted">No download archives found yet.</p>`;
          $("#audit-repair-btn").hidden = true;
          return;
        }
        state.missingRecords = archives.reduce((sum, a) => sum + a.missing, 0);
        $("#audit-repair-btn").hidden = !state.missingRecords;
        box.innerHTML = archives
          .map(
            (a) => `
            <div class="audit-row">
              <strong>${escapeHtml(a.name)}</strong>
              <span>${a.present} present · <strong>${a.missing} missing</strong> · ${a.unverified} unverified (${a.total} total)</span>
              ${
                a.unavailable
                  ? `<span class="muted small">${a.unavailable} cannot be checked: the download folder is missing or empty. If its drive is not connected, connect it and check again.</span>`
                  : ""
              }
            </div>`
          )
          .join("");
      } catch (err) {
        toast(err.message);
      }
    });

    $("#audit-repair-btn").addEventListener("click", async () => {
      if (
        !confirm(
          `Remove the ${state.missingRecords} record(s) of missing files so they can be downloaded again? A backup is created first.`
        )
      ) {
        return;
      }
      try {
        const res = await api("/api/audit/repair", { method: "POST", json: {} });
        const count = res.repaired.reduce((sum, r) => sum + r.removed, 0);
        toast(count ? `Repaired ${count} missing record(s) (backup created)` : "Nothing to repair");
        $("#audit-check-btn").click();
      } catch (err) {
        toast(err.message);
      }
    });

    $("#settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const maxH = $("#set-video-max-height").value;
      const gifW = $("#set-gif-width").value.trim();
      const proxyVal = state.proxyUntouched ? "__KEEP__" : $("#set-proxy").value.trim() || null;

      const payload = {
        folders: {
          videos_dir: $("#set-videos-dir").value.trim(),
          music_dir: $("#set-music-dir").value.trim(),
        },
        settings: {
          video: {
            max_height: maxH ? Number(maxH) : null,
            embed_thumbnail: $("#set-embed-thumb").checked,
            embed_subtitles: $("#set-embed-subs").checked,
          },
          audio: {
            audio_format: $("#set-audio-format").value,
            audio_quality: Number($("#set-audio-quality").value) || 0,
          },
          gif: {
            preset: $("#set-gif-preset").value,
            fps: Number($("#set-gif-fps").value) || 15,
            width: gifW ? Number(gifW) : null,
            keep_source: $("#set-gif-keep-source").checked,
          },
          download: {
            rate_limit: $("#set-rate-limit").value.trim() || null,
            proxy: proxyVal,
          },
        },
      };

      try {
        const res = await api("/api/settings", { method: "POST", json: payload });
        applyStatus(res.status, { notifications: false });
        const fb = $("#settings-feedback");
        fb.textContent = res.issues?.length
          ? `Saved, except ${res.issues.length} invalid value(s): the saved ones were kept`
          : "Settings saved to config.json";
        toast(fb.textContent);
        setTimeout(() => {
          fb.textContent = "";
        }, 4000);
      } catch (err) {
        toast(err.message);
      }
    });
  }

  // ---------- Boot ----------

  function init() {
    initTheme();
    initTabs();
    initSections();
    initDownloadForm();
    initJobPanel();
    initLocalGifTab();
    initModal();
    initPhoneModal();
    initSettingsAndAudit();

    $("#gallery-refresh").addEventListener("click", loadGallery);
    $("#shutdown-btn")?.addEventListener("click", async () => {
      if (!confirm("Stop yt-dlp Studio server?")) return;
      try {
        await api("/api/shutdown", { method: "POST", json: {} });
        document.body.innerHTML =
          '<div style="display:grid;place-items:center;min-height:100vh;font-family:sans-serif;text-align:center;padding:24px;">' +
          '<div><h2>yt-dlp Studio stopped</h2><p style="opacity:0.7">You can safely close this browser tab.</p></div></div>';
      } catch (err) {
        toast(err.message);
      }
    });
    $("#cancel-job-btn").addEventListener("click", async () => {
      if (!state.activeJobId) return;
      try {
        await api(`/api/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, {
          method: "POST",
          json: {},
        });
        toast("Cancel requested");
      } catch (err) {
        toast(err.message);
      }
    });

    refreshStatus();
    loadGallery();
    loadJobsHistory();
    // Poll gently when idle so a phone browser picks up jobs started on the PC automatically.
    setInterval(() => {
      if (!document.hidden && !state.activeEventSource) {
        loadJobsHistory();
      }
    }, 6000);
    document.addEventListener("visibilitychange", reconnect);
    window.addEventListener("online", reconnect);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
