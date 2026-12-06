import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT || 8765);
const HOST = process.env.HOST || "0.0.0.0";
const APP_HTML_PATH = path.join(__dirname, "Ciwidey_Thermal_Queue_App.html");
const STATE_FILE = process.env.CIWIDEY_STATE_FILE || path.join(__dirname, "queue_state.json");
const STATE_KEY = "ofi_ciwidey_queue_state_v1";
const VALID_DAYS = new Set([1, 2]);

let memoryState = null;

function defaultDayQueue() {
  return { next: 1, last: null, printed: 0, serving: 0, lastCalledAt: null, log: [] };
}

export function defaultState() {
  return {
    version: 1,
    updatedAt: new Date().toISOString(),
    activeDay: 1,
    days: {
      1: defaultDayQueue(),
      2: defaultDayQueue(),
    },
  };
}

export function normalizeState(raw) {
  const base = defaultState();
  if (!raw || typeof raw !== "object") return base;
  if (Number.isInteger(raw.version) && raw.version >= 1) base.version = raw.version;
  if (typeof raw.updatedAt === "string") base.updatedAt = raw.updatedAt;
  if (raw.activeDay === 1 || raw.activeDay === 2) base.activeDay = raw.activeDay;

  for (const d of [1, 2]) {
    const src = raw.days && (raw.days[d] || raw.days[String(d)]);
    if (!src || typeof src !== "object") continue;
    if (Number.isInteger(src.next) && src.next >= 1 && src.next <= 999) base.days[d].next = src.next;
    if (src.last === null || (Number.isInteger(src.last) && src.last >= 1 && src.last <= 999)) {
      base.days[d].last = src.last;
    }
    if (Number.isInteger(src.printed) && src.printed >= 0) base.days[d].printed = src.printed;
    if (Number.isInteger(src.serving) && src.serving >= 0 && src.serving <= 999) {
      base.days[d].serving = src.serving;
    }
    if (typeof src.lastCalledAt === "string" || src.lastCalledAt === null) {
      base.days[d].lastCalledAt = src.lastCalledAt;
    }
    if (Array.isArray(src.log)) {
      base.days[d].log = src.log.slice(0, 40);
    }
  }
  return base;
}

function fmtCode(num) {
  return String(num).padStart(3, "0");
}

function nowWibTime() {
  return new Date().toLocaleTimeString("id-ID", {
    timeZone: "Asia/Jakarta",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function applyAction(currentState, body) {
  const state = normalizeState(currentState);
  const action = String(body?.action || "");
  const day = Number(body?.day ?? state.activeDay);
  const timeStr = typeof body?.time === "string" && body.time.trim()
    ? body.time.trim().slice(0, 16)
    : nowWibTime();

  const result = {};

  if (!VALID_DAYS.has(day)) {
    return { error: "Invalid day (must be 1 or 2)", status: 400 };
  }

  const ds = state.days[day];

  if (action === "set_day") {
    state.activeDay = day;
  } else if (action === "clear_log") {
    ds.log = [];
  } else if (action === "issue") {
    const issuedNum = ds.next;
    const code = fmtCode(issuedNum);
    ds.last = issuedNum;
    ds.printed += 1;
    ds.next = Math.min(999, issuedNum + 1);
    ds.log.unshift({ num: issuedNum, code, kind: "new", time: timeStr });
    ds.log = ds.log.slice(0, 40);
    result.issuedNum = issuedNum;
    result.code = code;
  } else if (action === "reprint_log") {
    const num = Number(body?.num);
    if (!Number.isInteger(num) || num < 1 || num > 999) {
      return { error: "Invalid reprint number (1-999)", status: 400 };
    }
    const code = fmtCode(num);
    ds.log.unshift({ num, code, kind: "reprint", time: timeStr });
    ds.log = ds.log.slice(0, 40);
    result.code = code;
  } else if (action === "set_next") {
    const val = Number(body?.value);
    if (!Number.isInteger(val) || val < 1 || val > 999) {
      return { error: "Invalid next queue number (1-999)", status: 400 };
    }
    ds.next = val;
  } else if (action === "call_next") {
    const nextServe = Math.min(999, ds.serving + 1);
    ds.serving = nextServe;
    ds.lastCalledAt = timeStr;
    result.serving = nextServe;
    result.code = fmtCode(nextServe);
  } else if (action === "set_serving") {
    const val = Number(body?.value);
    if (!Number.isInteger(val) || val < 0 || val > 999) {
      return { error: "Invalid serving number (0-999)", status: 400 };
    }
    ds.serving = val;
    ds.lastCalledAt = val > 0 ? timeStr : null;
    result.serving = val;
  } else if (action === "reset_queue") {
    if (body?.scope === "serving") {
      ds.serving = 0;
      ds.lastCalledAt = null;
    } else {
      state.days[day] = defaultDayQueue();
    }
  } else {
    return { error: `Unknown action '${action}'`, status: 400 };
  }

  state.version += 1;
  state.updatedAt = new Date().toISOString();
  return { state, result, status: 200 };
}

function getRedisConfig() {
  const url = process.env.KV_REST_API_URL || process.env.UPSTASH_REDIS_REST_URL;
  const token = process.env.KV_REST_API_TOKEN || process.env.UPSTASH_REDIS_REST_TOKEN;
  if (url && token) return { url: url.replace(/\/+$/, ""), token };
  return null;
}

async function redisFetch(cfg, parts) {
  const resp = await fetch(cfg.url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${cfg.token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(parts),
  });
  if (!resp.ok) throw new Error(`Redis REST HTTP ${resp.status}`);
  return resp.json();
}

async function readStore() {
  const redis = getRedisConfig();
  if (redis) {
    const data = await redisFetch(redis, ["GET", STATE_KEY]);
    const parsed = typeof data.result === "string" ? JSON.parse(data.result) : null;
    return { state: normalizeState(parsed), storage: "redis" };
  }

  if (memoryState) {
    return { state: normalizeState(memoryState), storage: "file" };
  }

  try {
    const raw = fs.readFileSync(STATE_FILE, "utf-8");
    memoryState = normalizeState(JSON.parse(raw));
    return { state: memoryState, storage: "file" };
  } catch {
    memoryState = defaultState();
    return { state: memoryState, storage: "file" };
  }
}

async function writeStore(state) {
  const redis = getRedisConfig();
  if (redis) {
    await redisFetch(redis, ["SET", STATE_KEY, JSON.stringify(state)]);
    return "redis";
  }

  memoryState = state;
  try {
    const tmp = `${STATE_FILE}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(state, null, 2), "utf-8");
    fs.renameSync(tmp, STATE_FILE);
    return "file";
  } catch {
    // shortcut: Render free tier disk is ephemeral on redeploy/sleep; attach Upstash Redis env vars or Render Disk if persistence across cold restarts is needed
    return "memory";
  }
}

function sendJson(res, status, obj) {
  const raw = Buffer.from(JSON.stringify(obj), "utf-8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": raw.length,
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Cache-Control": "no-store, max-age=0",
  });
  res.end(raw);
}

function readBody(req, maxBytes = 8192) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new Error("Payload too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf-8")));
    req.on("error", reject);
  });
}

export function createServer() {
  return http.createServer(async (req, res) => {
    const urlPath = (req.url || "/").split("?", 1)[0];

    if (req.method === "OPTIONS") {
      res.writeHead(204, {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
      });
      res.end();
      return;
    }

    if (req.method === "GET" && urlPath === "/healthz") {
      sendJson(res, 200, { ok: true, service: "ofi-ciwidey-thermal-queue" });
      return;
    }

    if (
      req.method === "GET" &&
      (urlPath === "/" || urlPath === "/index.html" || urlPath === "/Ciwidey_Thermal_Queue_App.html")
    ) {
      try {
        const html = fs.readFileSync(APP_HTML_PATH);
        res.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Length": html.length,
          "Cache-Control": "no-cache, must-revalidate",
        });
        res.end(html);
      } catch (err) {
        sendJson(res, 500, { ok: false, error: err?.message || "Failed to load app HTML" });
      }
      return;
    }

    if (urlPath === "/api/state") {
      try {
        if (req.method === "GET") {
          const { state, storage } = await readStore();
          sendJson(res, 200, { ok: true, storage, state });
          return;
        }
        if (req.method === "POST") {
          const rawBody = await readBody(req);
          const body = rawBody ? JSON.parse(rawBody) : {};
          const { state: current } = await readStore();
          const outcome = applyAction(current, body);
          if (outcome.error) {
            sendJson(res, outcome.status || 400, { ok: false, error: outcome.error });
            return;
          }
          const storage = await writeStore(outcome.state);
          sendJson(res, 200, { ok: true, storage, state: outcome.state, ...outcome.result });
          return;
        }
        sendJson(res, 405, { ok: false, error: "Method not allowed" });
      } catch (err) {
        sendJson(res, 500, { ok: false, error: err?.message || "Internal server error" });
      }
      return;
    }

    sendJson(res, 404, { ok: false, error: "Not found" });
  });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const server = createServer();
  server.listen(PORT, HOST, () => {
    console.log(`[CIWIDEY-QUEUE] Listening on http://${HOST}:${PORT}`);
  });
}
