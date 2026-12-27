// Runs the Web GUI's real app.js against a small stand-in for the browser.
// Used by test_web_reconnect.py: node webapp.js <app.js> <scenario>
"use strict";

const fs = require("fs");
const source = fs.readFileSync(process.argv[2], "utf8");
const settle = () => new Promise((resolve) => setImmediate(resolve));

const elements = new Map();
function element(name) {
  if (!elements.has(name)) {
    const handlers = {};
    elements.set(name, {
      handlers,
      style: {},
      dataset: {},
      hidden: false,
      textContent: "",
      innerHTML: "",
      className: "",
      value: "",
      checked: false,
      disabled: false,
      classes: new Set(),
      classList: {
        add: (c) => elements.get(name).classes.add(c),
        remove: (c) => elements.get(name).classes.delete(c),
        toggle: (c, on) => elements.get(name).classes[on ? "add" : "delete"](c),
      },
      requestSubmit() {
        this.submits = (this.submits || 0) + 1;
      },
      addEventListener: (type, fn) => (handlers[type] = fn),
      setAttribute() {},
      getAttribute: () => "token",
      insertAdjacentHTML() {},
      querySelector: () => null,
      querySelectorAll: () => [],
    });
  }
  return elements.get(name);
}

const modeCards = ["mp4", "mp3", "gif", "archive"].map((mode) => {
  const card = element(`card-${mode}`);
  card.dataset.mode = mode;
  return card;
});
// As index.html has them.
element("#dl-profile").value = "compatibility";
element("#dl-container").value = "mkv";
element("#dl-container-wrap").hidden = true;

const documentHandlers = {};
const windowHandlers = {};
const document = {
  hidden: false,
  body: element("body"),
  documentElement: element("html"),
  querySelector: element,
  querySelectorAll: (sel) => (sel === "#dl-mode-grid .mode-card" ? modeCards : []),
  addEventListener: (type, fn) => (documentHandlers[type] = fn),
};
const window = { addEventListener: (type, fn) => (windowHandlers[type] = fn) };

const streams = [];
class EventSource {
  constructor(url) {
    this.url = url;
    this.open = true;
    streams.push(this);
  }
  close() {
    this.open = false;
  }
  send(event) {
    if (this.open) this.onmessage({ data: JSON.stringify(event) });
  }
}

const server = { online: true, jobs: [], posts: [], refuse: {}, found: {}, status: null };
async function fetch(path, options = {}) {
  if (!server.online) throw new TypeError("Failed to fetch");
  if (options.method === "POST") {
    const asked = JSON.parse(options.body);
    server.posts.push({ path, ...asked });
    await settle();
    if (path === "/api/settings") {
      return { ok: true, status: 200, json: async () => ({ issues: [], status: server.status }) };
    }
    const error = server.refuse[asked.url];
    if (error) return { ok: false, status: 400, json: async () => ({ error }) };
    if (server.found[asked.url]) return { ok: true, status: 200, json: async () => server.found[asked.url] };
    const id = `job${server.posts.length}`;
    return { ok: true, status: 202, json: async () => ({ job: { id } }) };
  }
  if (path === "/api/status" && server.status) {
    return { ok: true, status: 200, json: async () => server.status };
  }
  const body = path === "/api/jobs" ? { jobs: server.jobs } : path === "/api/gifs" ? { gifs: [] } : {};
  return { ok: path === "/api/jobs" || path === "/api/gifs", status: 500, json: async () => body };
}

let timers = [];
let poll = null;
async function elapse() {
  const due = timers;
  timers = [];
  due.forEach((fn) => fn());
  await settle();
  poll();
  await settle();
}

const storage = new Map();
const localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
};

new Function(
  "document", "window", "localStorage", "navigator", "EventSource", "fetch",
  "setTimeout", "clearTimeout", "setInterval", "confirm", source
)(
  document, window, localStorage, {}, EventSource, fetch,
  (fn) => timers.push(fn), () => {}, (fn) => (poll = fn), () => true
);

const job = (id, status, more = {}) => ({
  id, status, mode: "mp4", title: id, stage: status, progress: 10, logs: [], summary: [],
  output_files: [], ...more,
});
const openStreams = () => streams.filter((s) => s.open).map((s) => s.url.split("/")[3]);
const drop = (stream) => stream.onerror({});
const last = () => streams[streams.length - 1];
const report = (data) => console.log(JSON.stringify(data));

async function boot(jobs) {
  server.jobs = jobs;
  documentHandlers.DOMContentLoaded();
  await settle();
  await settle();
}

async function submit(text) {
  element("#dl-url").value = text;
  const done = element("#download-form").handlers.submit({ preventDefault() {} });
  await done;
  await settle();
}
// A click on a button of a list whose rows are drawn as HTML.
const click = (list, dataset) =>
  element(list).handlers.click({ target: { closest: (sel) => (sel in dataset ? { dataset: dataset[sel] } : null) } });
const media = (filename, more = {}) => ({
  kind: "media", filename, output: `/v/${filename}`, size_bytes: 2 * 1024 * 1024,
  url: "/api/jobs/a/files/0", download_url: "/api/jobs/a/files/0?download=1", ...more,
});

const fullStatus = (gif) => ({
  version: "1", tools: {}, folders: { videos_dir: "/saved" }, allow_lan: false, local_client: true,
  settings: { video: {}, audio: { audio_format: "mp3" }, gif, download: {}, notifications: {} },
});

const scenarios = {
  async severalLinks() {
    await boot([]);
    await submit(" https://a/1\nhttps://a/2  https://a/3\n\nhttps://a/1 ");
    report({ posts: server.posts, box: element("#dl-url").value, open: openStreams() });
  },
  async refusedLink() {
    await boot([]);
    server.refuse["https://bad/<2>"] = "It is a whole list";
    await submit("https://a/1\nhttps://bad/<2>");
    const seen = {
      box: element("#dl-url").value,
      refused: element("#dl-refused").innerHTML,
      hidden: element("#dl-refused").hidden,
      open: openStreams(),
    };
    await submit("https://a/3");
    report({ ...seen, hiddenAfterNextTry: element("#dl-refused").hidden });
  },
  async checkUrl() {
    await boot([]);
    server.found["https://a/1"] = { title: "<Chan>", channel: "", detail: "Videos found: 25", note: "" };
    server.refuse["https://bad/2"] = "Private video";
    element("#dl-url").value = "https://a/1\nhttps://bad/2";
    const press = () => element("#dl-check").handlers.click();
    await Promise.all([press(), press()]);
    const box = element("#dl-checked");
    const seen = { posts: server.posts, html: box.innerHTML, hidden: box.hidden, box: element("#dl-url").value };
    const button = element("#dl-check");
    report({ ...seen, disabled: button.disabled, label: button.textContent, open: openStreams() });
  },
  async pick() {
    await boot([]);
    const url = "https://youtube.com/@a";
    const video = (id, more = {}) => ({ id, title: `T ${id}`, duration: 61, short: false, done: [], ...more });
    const items = [video("v1"), video("v2"), video("s1", { short: true }), video("d1", { done: ["mp4"] })];
    server.found[url] = { title: "Chan", channel: "", detail: "Videos found: 4", note: "", tab: false, items };
    const check = async () => {
      element("#dl-url").value = url;
      await element("#dl-check").handlers.click();
    };
    const downloads = () => server.posts.filter((p) => p.path === "/api/jobs/download");
    delete server.found[url].job;
    await check();
    const label = element("#dl-submit").textContent;
    const grid = element("#picker-grid").innerHTML;
    // Only the Shorts are shown; "none" leaves the hidden videos picked.
    element("#picker-kinds").handlers.click({ target: { closest: () => ({ dataset: { kind: "short" } }) } });
    const shorts = element("#picker-grid").innerHTML;
    element("#picker-none").handlers.click();
    element("#picker-grid").handlers.change({ target: { dataset: { id: "v2" }, checked: false } });
    const one = element("#dl-submit").textContent;
    // In another mode the choice stays, and what counts as downloaded changes.
    element("card-mp3").handlers.click();
    const otherMode = element("#dl-submit").textContent;
    element("card-mp4").handlers.click();
    const found = server.found[url];
    delete server.found[url];
    await submit(url);
    const closed = element("#dl-picker").hidden;
    server.found[url] = found;
    await check();
    delete server.found[url];
    await submit(url);
    server.found[url] = found;
    await check();
    element("#picker-none").handlers.click();
    const emptyDisabled = element("#dl-submit").disabled;
    element("#dl-url").handlers.input({ target: element("#dl-url") });
    report({
      label, one, otherMode, closed, emptyDisabled, usableAgain: !element("#dl-submit").disabled,
      doneDisabled: /data-id="d1"\s+disabled/.test(grid), shortsShown: (shorts.match(/data-id/g) || []).length,
      asked: downloads().map(({ playlist_all, only }) => ({ playlist_all, only: only ?? null })),
    });
  },
  async doubleSubmit() {
    await boot([]);
    element("#dl-url").value = "https://a/1";
    const press = () => element("#download-form").handlers.submit({ preventDefault() {} });
    await Promise.all([press(), press()]);
    report({ posts: server.posts.length, disabledAfter: element("#dl-submit").disabled });
  },
  async enterKey() {
    await boot([]);
    const prevented = [];
    for (const shiftKey of [false, true]) {
      let stopped = false;
      element("#dl-url").handlers.keydown({ key: "Enter", shiftKey, preventDefault: () => (stopped = true) });
      prevented.push(stopped);
    }
    report({ submitted: element("#download-form").submits, prevented });
  },
  async remember() {
    storage.set("ytdlp_choices", JSON.stringify({ mode: "mp4", profile: "quality", container: "mkv" }));
    await boot([]);
    const containerHidden = element("#dl-container-wrap").hidden;
    element("#dl-container").value = "mp4";
    element("#dl-container").handlers.change({ target: element("#dl-container") });
    await submit("https://a/1");
    report({ saved: JSON.parse(storage.get("ytdlp_choices")), post: server.posts[0], containerHidden });
  },
  async rememberMode() {
    await boot([]);
    element("card-mp3").handlers.click();
    // The next visit.
    element("card-mp4").handlers.click();
    storage.set("ytdlp_choices", JSON.stringify({ mode: "mp3" }));
    await boot([]);
    await submit("https://a/1");
    report({
      mode: server.posts[0].mode,
      audioHidden: element("#opts-mp3").hidden,
      videoHidden: element("#opts-mp4").hidden,
    });
  },
  async wholeListNotRemembered() {
    await boot([]);
    element("#dl-playlist-mp4").checked = true;
    element("#dl-profile").handlers.change({ target: element("#dl-profile") });
    element("#dl-playlist-mp4").checked = false;
    await boot([]);
    await submit("https://a/1");
    report({ playlist_all: server.posts[0].playlist_all });
  },
  async damagedMemory() {
    storage.set("ytdlp_choices", JSON.stringify({ mode: "exe", profile: 7, container: null }));
    await boot([]);
    storage.set("ytdlp_choices", "{");
    await boot([]);
    await submit("https://a/1");
    report({ mode: server.posts[0].mode, profile: server.posts[0].mp4_profile });
  },
  async resultCard() {
    await boot([job("a", "completed")]);
    scenarios.show(job("a", "completed", { output_files: [media("<b>.mp4")], outputs_left_out: 3 }));
    const html = element("#job-outputs").innerHTML;
    await click("#job-outputs", { "[data-reveal]": { reveal: "/api/jobs/a/files/0/reveal" } });
    await settle();
    report({ html, posts: server.posts.map((p) => p.path) });
  },
  async gifCard() {
    await boot([job("a", "completed")]);
    const gif = { kind: "gif", filename: "x.gif", output: "/v/x.gif", url: "/api/gifs/x.gif", download_url: "/api/gifs/x.gif?download=1" };
    scenarios.show(job("a", "completed", { output_files: [gif] }));
    report({ html: element("#job-outputs").innerHTML });
  },
  // Draw a job as the history would: the last stream, or a new one, sends it.
  show(record) {
    if (!openStreams().length) {
      element("#job-history").handlers.click({
        target: { closest: (sel) => (sel === ".history-item" ? { dataset: { jobId: record.id } } : null) },
      });
    }
    last().send({ type: "snapshot", job: record });
  },
  async localOnly() {
    const settings = {
      video: {}, audio: { audio_format: "mp3" }, gif: {}, download: {}, notifications: {},
    };
    const status = (local_client) => ({
      version: "1", tools: {}, folders: {}, settings, allow_lan: true, local_client,
    });
    const seen = [];
    for (const local of [true, false]) {
      server.status = status(local);
      await boot([]);
      seen.push(element("body").classes.has("local-client"));
    }
    report({ here: seen[0], phone: seen[1] });
  },
  async markTrim() {
    await boot([]);
    const marked = [];
    for (const at of [12.97, 59.96, 3599.99, 12.94, 12, 12.02]) {
      element("#local-video-player").currentTime = at;
      element("#btn-mark-start").handlers.click();
      marked.push(element("#local-gif-start").value);
    }
    report({ marked });
  },
  async savedCustomGif() {
    server.status = fullStatus({ preset: "balanced", fps: 24, width: null });
    await boot([]);
    const read = (scope) => [element(`#${scope}-gif-fps`).value, element(`#${scope}-gif-width`).value];
    const start = { url: read("url"), local: read("local") };
    // What the user typed is kept when the settings are saved meanwhile.
    element("#url-gif-fps").value = "30";
    element("#url-gif-fps").handlers.input();
    server.status = fullStatus({ preset: "balanced", fps: 10, width: 320 });
    await element("#settings-form").handlers.submit({ preventDefault() {} });
    report({ start, url: read("url"), local: read("local") });
  },
  // Each settings form saves only itself; the other one may hold unsaved changes.
  async twoSettingsForms() {
    server.status = fullStatus({ preset: "balanced", fps: 15, width: null });
    await boot([]);
    element("#set-videos-dir").value = "/unsaved";
    await element("#notif-form").handlers.submit({ preventDefault() {} });
    const folder = element("#set-videos-dir").value;
    element("#notif-ntfy-topic").value = "unsaved-topic";
    await element("#settings-form").handlers.submit({ preventDefault() {} });
    report({ folder, topic: element("#notif-ntfy-topic").value, saved: element("#set-videos-dir").value });
  },
  async retry() {
    await boot([job("a", "running")]);
    const offered = [];
    const show = (record) => {
      scenarios.show(record);
      offered.push(!element("#retry-job-btn").hidden);
    };
    show(job("a", "running", { can_retry: false }));
    show(job("a", "failed", { can_retry: true }));
    await element("#retry-job-btn").handlers.click();
    await settle();
    const open = openStreams();
    scenarios.show(job("job1", "running", { can_retry: false }));
    offered.push(!element("#retry-job-btn").hidden);
    report({ offered, posts: server.posts.map((p) => p.path), open });
  },
  // Looking at an old result while another job runs: the poll must not take it away.
  async pinned() {
    await boot([job("b", "running"), job("a", "completed")]);
    element("#job-history").handlers.click({
      target: { closest: (sel) => (sel === ".history-item" ? { dataset: { jobId: "a" } } : null) },
    });
    last().send({ type: "snapshot", job: job("a", "completed") });
    await elapse();
    const looking = openStreams();
    // A new download is followed again.
    await submit("https://a/1");
    last().send({ type: "done", job: job("job1", "completed") });
    await settle();
    report({ looking, after: openStreams() });
  },
  async between() {
    await boot([job("c", "queued"), job("b", "queued"), job("a", "completed")]);
    report({ open: openStreams() });
  },
  // The connection drops while the job goes on.
  async drop() {
    await boot([job("a", "running")]);
    last().send({ type: "snapshot", job: job("a", "running") });
    drop(last());
    const said = element("#job-stage").textContent;
    await elapse();
    last().send({ type: "snapshot", job: job("a", "running", { progress: 80 }) });
    report({ said, open: openStreams(), percent: element("#job-progress-pct").textContent });
  },
  // The network is away for a while: polls fail until it is back.
  async outage() {
    await boot([job("a", "running")]);
    last().send({ type: "snapshot", job: job("a", "running") });
    server.online = false;
    drop(last());
    for (let i = 0; i < 4; i++) await elapse();
    const during = openStreams();
    server.online = true;
    await elapse();
    report({ during, open: openStreams() });
  },
  // The job ends while the phone sleeps.
  async finishedMeanwhile() {
    await boot([job("a", "running")]);
    last().send({ type: "snapshot", job: job("a", "running") });
    drop(last());
    server.jobs = [job("a", "completed")];
    await elapse();
    last().send({ type: "snapshot", job: job("a", "completed", { progress: 100 }) });
    const badge = element("#job-status-badge").textContent;
    const count = streams.length;
    for (let i = 0; i < 4; i++) await elapse();
    report({ badge, open: openStreams(), reopened: streams.length - count });
  },
  // Waking up: the old connection is dead, but the browser has not noticed.
  async wake() {
    await boot([job("a", "running")]);
    last().send({ type: "snapshot", job: job("a", "running") });
    const before = streams.length;
    document.hidden = true;
    documentHandlers.visibilitychange();
    document.hidden = false;
    documentHandlers.visibilitychange();
    await settle();
    report({ opened: streams.length - before, open: openStreams() });
  },
  // The server was restarted and knows nothing of the job.
  async restarted() {
    await boot([job("a", "running")]);
    last().send({ type: "snapshot", job: job("a", "running") });
    drop(last());
    server.jobs = [];
    const count = streams.length;
    for (let i = 0; i < 4; i++) await elapse();
    report({ reopened: streams.length - count, stage: element("#job-stage").textContent });
  },
  // Several jobs in line: follow the one that runs, not the newest.
  async queue() {
    await boot([job("c", "queued"), job("b", "queued"), job("a", "running")]);
    report({ open: openStreams() });
  },
  // A waiting job starts: the badge must not go on saying "queued".
  async turn() {
    await boot([job("b", "queued")]);
    last().send({ type: "snapshot", job: job("b", "queued") });
    last().send({ type: "status", status: "running", stage: "Starting..." });
    report({ badge: element("#job-status-badge").textContent });
  },
  // Speed, time left and the item stand beside the stage, and go when they are over.
  async detail() {
    await boot([job("a", "running")]);
    const stage = "Downloading (mp4)...";
    last().send({ type: "snapshot", job: job("a", "running", { stage }) });
    last().send({ type: "progress", stage, progress: 35, detail: "Item 7 of 20 · ETA 01:10" });
    const live = element("#job-stage").textContent;
    last().send({ type: "log", line: "[Merger]", stage, progress: 35, detail: "" });
    const after = element("#job-stage").textContent;
    report({ live, after, percent: element("#job-progress-pct").textContent });
  },
};

scenarios[process.argv[3]]().catch((err) => {
  console.error(err);
  process.exit(1);
});
