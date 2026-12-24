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
      classList: { add() {}, remove() {}, toggle() {} },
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

const documentHandlers = {};
const windowHandlers = {};
const document = {
  hidden: false,
  body: element("body"),
  documentElement: element("html"),
  querySelector: element,
  querySelectorAll: () => [],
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

const server = { online: true, jobs: [] };
async function fetch(path) {
  if (!server.online) throw new TypeError("Failed to fetch");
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

new Function(
  "document", "window", "localStorage", "navigator", "EventSource", "fetch",
  "setTimeout", "clearTimeout", "setInterval", "confirm", source
)(
  document, window, { getItem: () => null, setItem() {} }, {}, EventSource, fetch,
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

const scenarios = {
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
