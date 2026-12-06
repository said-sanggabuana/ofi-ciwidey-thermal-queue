"""Zero-dependency local ESC/POS print & LAN queue-sync server for Ciwidey 58mm/80mm thermal printer (RPP02N).

Serves Ciwidey_Thermal_Queue_App.html on http://0.0.0.0:8765, synchronizes unified queue state
(no Desk 1 / Desk 2 split) across tablets via /api/state, and sends raw ESC/POS bytes to Windows printer 'RPP02N'.
"""

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import webbrowser

HOST = os.environ.get("CIWIDEY_THERMAL_HOST", "0.0.0.0")
PORT = int(os.environ.get("CIWIDEY_THERMAL_PORT", "8765"))
PRINTER_NAME = os.environ.get("CIWIDEY_THERMAL_PRINTER", "RPP02N")
APP_DIR = Path(__file__).resolve().parent
APP_HTML = APP_DIR / "Ciwidey_Thermal_Queue_App.html"
STATE_FILE = APP_DIR / "queue_state.json"

ESC = b"\x1b"
GS = b"\x1d"
SAFE_CODE_RE = re.compile(r"^[A-Z0-9-]{1,12}$")
STATE_LOCK = threading.Lock()


class DOC_INFO_1(ctypes.Structure):
  _fields_ = [
      ("pDocName", wintypes.LPWSTR),
      ("pOutputFile", wintypes.LPWSTR),
      ("pDatatype", wintypes.LPWSTR),
  ]


def _winspool():
  return ctypes.WinDLL("winspool.drv", use_last_error=True)


def get_lan_ip() -> str:
  """Best-effort LAN IPv4 address for tablet access on the same Wi-Fi/hotspot."""
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      s.connect(("8.8.8.8", 80))
      return s.getsockname()[0]
  except OSError:
    return "127.0.0.1"


def default_day_queue() -> dict:
  return {"next": 1, "last": None, "printed": 0, "serving": 0, "lastCalledAt": None, "log": []}


def default_state() -> dict:
  return {
      "version": 1,
      "updatedAt": datetime.now(timezone.utc).isoformat(),
      "activeDay": 1,
      "days": {
          "1": default_day_queue(),
          "2": default_day_queue(),
      },
  }


def normalize_state(raw) -> dict:
  base = default_state()
  if not isinstance(raw, dict):
    return base
  if isinstance(raw.get("version"), int) and raw["version"] >= 1:
    base["version"] = raw["version"]
  if isinstance(raw.get("updatedAt"), str):
    base["updatedAt"] = raw["updatedAt"]
  if raw.get("activeDay") in (1, 2):
    base["activeDay"] = raw["activeDay"]

  raw_days = raw.get("days") if isinstance(raw.get("days"), dict) else {}
  for d in ("1", "2"):
    src = raw_days.get(d) or raw_days.get(int(d))
    if not isinstance(src, dict):
      continue
    if isinstance(src.get("next"), int) and 1 <= src["next"] <= 999:
      base["days"][d]["next"] = src["next"]
    if src.get("last") is None or (isinstance(src.get("last"), int) and 1 <= src["last"] <= 999):
      base["days"][d]["last"] = src["last"]
    if isinstance(src.get("printed"), int) and src["printed"] >= 0:
      base["days"][d]["printed"] = src["printed"]
    if isinstance(src.get("serving"), int) and 0 <= src["serving"] <= 999:
      base["days"][d]["serving"] = src["serving"]
    if src.get("lastCalledAt") is None or isinstance(src.get("lastCalledAt"), str):
      base["days"][d]["lastCalledAt"] = src["lastCalledAt"]
    if isinstance(src.get("log"), list):
      base["days"][d]["log"] = src["log"][:40]
  return base


def read_state() -> dict:
  if not STATE_FILE.exists():
    return default_state()
  try:
    return normalize_state(json.loads(STATE_FILE.read_text(encoding="utf-8")))
  except Exception:
    return default_state()


def write_state(state: dict) -> None:
  tmp = STATE_FILE.with_suffix(".json.tmp")
  tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
  tmp.replace(STATE_FILE)


def fmt_code(num: int) -> str:
  return f"{num:03d}"


def apply_action(current_state: dict, body: dict) -> tuple[int, dict]:
  state = normalize_state(current_state)
  action = str(body.get("action", ""))
  day = body.get("day", state["activeDay"])
  try:
    day_int = int(day)
  except (TypeError, ValueError):
    day_int = -1
  if day_int not in (1, 2):
    return 400, {"ok": False, "error": "Invalid day (must be 1 or 2)"}

  day_key = str(day_int)
  ds = state["days"][day_key]
  raw_time = body.get("time")
  time_str = str(raw_time).strip()[:16] if isinstance(raw_time, str) and raw_time.strip() else datetime.now().strftime("%H:%M:%S")
  extra = {}

  if action == "set_day":
    state["activeDay"] = day_int
  elif action == "clear_log":
    ds["log"] = []
  elif action == "issue":
    issued_num = ds["next"]
    code = fmt_code(issued_num)
    ds["last"] = issued_num
    ds["printed"] += 1
    ds["next"] = min(999, issued_num + 1)
    ds["log"].insert(0, {"num": issued_num, "code": code, "kind": "new", "time": time_str})
    ds["log"] = ds["log"][:40]
    extra = {"issuedNum": issued_num, "code": code}
  elif action == "reprint_log":
    try:
      num = int(body.get("num", -1))
    except (TypeError, ValueError):
      num = -1
    if not (1 <= num <= 999):
      return 400, {"ok": False, "error": "Invalid reprint number"}
    code = fmt_code(num)
    ds["log"].insert(0, {"num": num, "code": code, "kind": "reprint", "time": time_str})
    ds["log"] = ds["log"][:40]
    extra = {"code": code}
  elif action == "set_next":
    try:
      val = int(body.get("value", -1))
    except (TypeError, ValueError):
      val = -1
    if not (1 <= val <= 999):
      return 400, {"ok": False, "error": "Invalid next number"}
    ds["next"] = val
  elif action == "call_next":
    next_serve = min(999, ds["serving"] + 1)
    ds["serving"] = next_serve
    ds["lastCalledAt"] = time_str
    extra = {"serving": next_serve, "code": fmt_code(next_serve)}
  elif action == "set_serving":
    try:
      val = int(body.get("value", -1))
    except (TypeError, ValueError):
      val = -1
    if not (0 <= val <= 999):
      return 400, {"ok": False, "error": "Invalid serving number"}
    ds["serving"] = val
    ds["lastCalledAt"] = time_str if val > 0 else None
    extra = {"serving": val}
  elif action == "reset_queue":
    if body.get("scope") == "serving":
      ds["serving"] = 0
      ds["lastCalledAt"] = None
    else:
      state["days"][day_key] = default_day_queue()
  else:
    return 400, {"ok": False, "error": f"Unknown action '{action}'"}

  state["version"] += 1
  state["updatedAt"] = datetime.now(timezone.utc).isoformat()
  return 200, {"ok": True, "storage": "local-file", "state": state, **extra}


def check_printer_available(printer_name: str = PRINTER_NAME) -> tuple[bool, str]:
  """Verify the Windows printer handle can be opened."""
  ws = _winspool()
  h_printer = wintypes.HANDLE()
  if not ws.OpenPrinterW(printer_name, ctypes.byref(h_printer), None):
    return False, f"Printer '{printer_name}' tidak ditemukan (WinError {ctypes.get_last_error()})"
  ws.ClosePrinter(h_printer)
  return True, printer_name


def build_escpos_ticket(
    code: str,
    day_no: int,
    date_label: str,
    paper_width: int = 58,
    font_scale: int = 3,
    feed_lines: int = 3,
    auto_cut: bool = False,
) -> bytes:
  """Build crisp monochrome ESC/POS commands for Ciwidey unified queue (no Desk 1 / Desk 2)."""
  cols = 48 if paper_width == 80 else 32
  rule = ("-" * cols + "\n").encode("ascii")
  cut_line = "- - - - POTONG / SOBEK - - - -\n".encode("ascii")
  scale_byte = {2: b"\x11", 3: b"\x22", 4: b"\x33"}.get(font_scale, b"\x22")
  feed_count = max(1, min(8, int(feed_lines)))

  safe_date = re.sub(r"[^A-Za-z0-9,.\- ]+", "", date_label)[:cols]
  ticket = (
      ESC + b"@"
      + ESC + b"a\x01"  # Center align
      + ESC + b"E\x01"  # Bold ON
      + b"OFI WEST JAVA - PREMI AAA 2025\n\n"
      + b"NOMOR ANTRIAN\n"
      + rule
      + GS + b"!" + scale_byte
      + f"{code}\n".encode("ascii")
      + GS + b"!\x00"  # Reset font size
      + rule
      + f"HARI {day_no} - {safe_date}\n".encode("ascii")
      + b"CIWIDEY\n"
      + ESC + b"E\x00"  # Bold OFF
      + b"Tunjukkan di Stasiun 1-2\n"
      + b"Jangan hilang\n\n"
      + cut_line
      + (b"\n" * feed_count)
  )
  if auto_cut:
    ticket += GS + b"V\x42\x00"
  return ticket


def send_raw_escpos(payload: bytes, doc_name: str, printer_name: str = PRINTER_NAME) -> int:
  """Send raw ESC/POS bytes to the Windows printer via winspool.drv RAW datatype."""
  ws = _winspool()
  h_printer = wintypes.HANDLE()
  if not ws.OpenPrinterW(printer_name, ctypes.byref(h_printer), None):
    raise OSError(f"Tidak dapat membuka printer '{printer_name}' (WinError {ctypes.get_last_error()})")
  try:
    di = DOC_INFO_1(doc_name, None, "RAW")
    job_id = ws.StartDocPrinterW(h_printer, 1, ctypes.byref(di))
    if job_id <= 0:
      raise OSError(f"StartDocPrinterW gagal (WinError {ctypes.get_last_error()})")
    try:
      if not ws.StartPagePrinter(h_printer):
        raise OSError(f"StartPagePrinter gagal (WinError {ctypes.get_last_error()})")
      written = wintypes.DWORD(0)
      if not ws.WritePrinter(h_printer, payload, len(payload), ctypes.byref(written)):
        raise OSError(f"WritePrinter gagal (WinError {ctypes.get_last_error()})")
      ws.EndPagePrinter(h_printer)
      return int(written.value)
    finally:
      ws.EndDocPrinter(h_printer)
  finally:
    ws.ClosePrinter(h_printer)


class ThermalHandler(BaseHTTPRequestHandler):
  def log_message(self, fmt: str, *args) -> None:
    print(f"[THERMAL] {self.address_string()} - {fmt % args}", flush=True)

  def _send_json(self, status: int, body: dict) -> None:
    raw = json.dumps(body).encode("utf-8")
    self.send_response(status)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Length", str(len(raw)))
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Cache-Control", "no-store")
    self.end_headers()
    self.wfile.write(raw)

  def do_OPTIONS(self) -> None:
    self.send_response(204)
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type")
    self.end_headers()

  def do_GET(self) -> None:
    path = self.path.split("?", 1)[0]
    if path in ("/", "/index.html", "/Ciwidey_Thermal_Queue_App.html"):
      data = APP_HTML.read_bytes()
      self.send_response(200)
      self.send_header("Content-Type", "text/html; charset=utf-8")
      self.send_header("Content-Length", str(len(data)))
      self.send_header("Cache-Control", "no-cache")
      self.end_headers()
      self.wfile.write(data)
      return

    if path == "/api/status":
      ok, msg = check_printer_available(PRINTER_NAME)
      self._send_json(200, {"ok": ok, "printer": PRINTER_NAME, "detail": msg, "lanUrl": f"http://{get_lan_ip()}:{PORT}/"})
      return

    if path == "/api/state":
      with STATE_LOCK:
        state = read_state()
      self._send_json(200, {"ok": True, "storage": "local-file", "state": state})
      return

    self._send_json(404, {"ok": False, "error": "Not found"})

  def do_POST(self) -> None:
    path = self.path.split("?", 1)[0]
    try:
      length = int(self.headers.get("Content-Length", "0"))
      if length <= 0 or length > 8192:
        self._send_json(400, {"ok": False, "error": "Invalid payload size"})
        return
      req = json.loads(self.rfile.read(length).decode("utf-8"))
    except Exception as exc:
      self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
      return

    if path == "/api/state":
      with STATE_LOCK:
        current = read_state()
        status, resp = apply_action(current, req)
        if status == 200:
          write_state(resp["state"])
      self._send_json(status, resp)
      return

    if path == "/api/print":
      try:
        code = str(req.get("code", "")).upper()
        day_no = int(req.get("dayNo", 1))
        date_label = str(req.get("dateLabel", "SENIN, 07-12-2026"))
        paper_width = 80 if int(req.get("paperWidth", 58)) == 80 else 58
        font_scale = int(req.get("fontScale", 3))
        feed_lines = int(req.get("feedLines", 3))
        auto_cut = bool(req.get("autoCut", False))
        copies = max(1, min(2, int(req.get("copies", 1))))

        if not SAFE_CODE_RE.match(code) or day_no not in (1, 2):
          self._send_json(400, {"ok": False, "error": "Invalid print parameters"})
          return

        payload = build_escpos_ticket(code, day_no, date_label, paper_width, font_scale, feed_lines, auto_cut)
        total_written = 0
        for _ in range(copies):
          total_written += send_raw_escpos(payload, f"Antrian Ciwidey {code}", PRINTER_NAME)
        self._send_json(200, {"ok": True, "printer": PRINTER_NAME, "code": code, "bytes": total_written, "copies": copies})
      except Exception as exc:
        self._send_json(500, {"ok": False, "error": str(exc)})
      return

    self._send_json(404, {"ok": False, "error": "Not found"})


def main() -> None:
  no_browser = "--no-browser" in sys.argv
  ok, detail = check_printer_available(PRINTER_NAME)
  lan_ip = get_lan_ip()
  print("[STARTUP] Ciwidey Thermal ESC/POS + LAN Sync Server")
  print(f"[LOCAL]   http://127.0.0.1:{PORT}/")
  print(f"[TABLET]  http://{lan_ip}:{PORT}/  (buka di tablet pada Wi-Fi/Hotspot yang sama)")
  print(f"[PRINTER] {PRINTER_NAME}: {'READY' if ok else detail}")

  server = ThreadingHTTPServer((HOST, PORT), ThermalHandler)
  if not no_browser:
    threading.Timer(0.6, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}/")).start()
  try:
    server.serve_forever()
  except KeyboardInterrupt:
    print("\n[STOP] Thermal server stopped.")
  finally:
    server.server_close()


if __name__ == "__main__":
  main()
