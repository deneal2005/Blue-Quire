#!/usr/bin/env python3
"""Paired Blue Quire printer worker. Run on the shop computer beside its printer."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

AGENT_VERSION = "1.0.0"
PAGE_LIST = re.compile(r"^(?:\d+(?:-\d+)?)(?:,\d+(?:-\d+)?)*$")
MAX_DOCUMENT_BYTES = 100 * 1024 * 1024
DOWNLOAD_PIECE_BYTES = 4_000_000


def config_directory() -> Path:
    explicit = os.getenv("SMX_AGENT_HOME")
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.name == "nt":
        return Path(os.getenv("APPDATA", str(Path.home()))) / "SmartXerox"
    return Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "smarth-xerox"


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        temp.unlink(missing_ok=True)


def save_config(value: dict) -> Path:
    path = config_directory() / "agent.json"
    _write_json(path, value)
    return path


def load_config(path: Path | None = None) -> dict:
    target = path or config_directory() / "agent.json"
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError("Print Agent is not paired. Run `python print_agent/agent.py pair` first.") from exc
    if not all(isinstance(value.get(key), str) and value[key] for key in ("server_url", "agent_id", "shop_id", "token")):
        raise RuntimeError("Print Agent configuration is incomplete. Pair it again with the shop.")
    value["server_url"] = _require_safe_server(value["server_url"])
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A server redirect must not forward agent credentials elsewhere.
        return None


def _require_safe_server(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Print Agent requires HTTPS outside localhost.")
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or parsed.path not in ("", "/")
            or any(ord(c) < 33 or ord(c) == 127 for c in url)):
        raise ValueError("Enter a full server URL containing only the host (and optional port).")
    return url.rstrip("/")


def download_document(config_value: dict, job_id: str) -> bytes:
    """Fetch a file in pieces, because the server's host may limit one response."""
    path, data, total = f"/api/agent/jobs/{job_id}/document", b"", None
    while total is None or len(data) < total:
        progress: dict = {}
        piece = b""
        for attempt in range(3):
            try:
                _, piece = api_request(
                    config_value, "GET", path, max_bytes=MAX_DOCUMENT_BYTES, start=len(data), progress=progress,
                )
                break
            except (ConnectionError, TimeoutError):
                if attempt >= 2:
                    raise
                time.sleep(1.0 + attempt)
        data += piece
        total = progress.get("total", len(data))
        if not piece or len(data) > MAX_DOCUMENT_BYTES:
            raise RuntimeError("The document could not be downloaded completely.")
    return data


def api_request(config_value: dict, method: str, path: str, payload: dict | None = None, max_bytes: int = 1024 * 1024,
                start: int | None = None, progress: dict | None = None) -> tuple[dict | None, bytes]:
    if not path.startswith("/api/agent/") or "?" in path or "#" in path or ".." in path:
        raise ValueError("Invalid Print Agent API path.")
    url = _require_safe_server(config_value["server_url"]) + path
    headers = {"Authorization": f"Bearer {config_value['token']}", "Accept": "application/json"}
    data = None
    if start is not None:
        headers["Range"] = f"bytes={start}-{start + DOWNLOAD_PIECE_BYTES - 1}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=105 if path.endswith("/document") else 20) as response:
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise RuntimeError("Server response exceeded the configured size limit.")
            content_type = response.headers.get_content_type()
            span = re.fullmatch(r"bytes [0-9]+-[0-9]+/([0-9]{1,10})", response.headers.get("Content-Range", ""))
            if progress is not None and response.status == 206 and span:
                progress["total"] = int(span[1])
    except urllib.error.HTTPError as exc:
        raw = exc.read(65536)
        try:
            detail = json.loads(raw).get("error", {}).get("message", "Request rejected by the server.")
        except Exception:
            detail = "Request rejected by the server."
        raise RuntimeError(detail[:300]) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ConnectionError("Could not reach the Blue Quire server.") from exc
    if content_type == "application/json":
        return json.loads(body or b"{}"), b""
    return None, body


def _classify_printer_problem(text: str) -> tuple[str, str] | None:
    lower = (text or "").lower()
    if any(tok in lower for tok in ("media-jam", "paperjam", "paper jam", "jammed")):
        return "paper_jam", "Paper jam detected"
    if any(tok in lower for tok in ("media-empty", "media-needed", "paperout", "out of paper", "no paper", "outofpaper", "tray empty")):
        return "out_of_paper", "Out of paper — reload tray"
    if any(tok in lower for tok in ("cover-open", "door-open", "cover open", "door open", "dooropen", "coveropen", "interlock-open")):
        return "door_open", "Printer cover or door is open"
    if any(tok in lower for tok in ("toner-empty", "marker-supply-empty", "notoner", "no toner", "ink empty", "cartridge-empty")):
        return "toner_empty", "Toner or ink cartridge is empty"
    if any(tok in lower for tok in ("output-area-full", "outputbinfull", "bin full", "tray full")):
        return "bin_full", "Output tray is full"
    if any(tok in lower for tok in ("offline-report", "offline", "unplugged", "not connected", "disconnected", "power-off")):
        return "offline", "Printer is offline or disconnected"
    if "paused" in lower or "paused-by-user" in lower or "cupsdisable" in lower:
        return "paused", "Printer queue is paused"
    if any(tok in lower for tok in ("toner-low", "marker-supply-low", "tonerlow", "ink low")):
        return "ready", "Low toner/ink warning (still ready)"
    return None


def _classify_cups_health(base_state: str, detail_text: str) -> tuple[str, str]:
    alerts_m = re.search(r"^\s*Alerts:\s*(.+)$", detail_text, flags=re.IGNORECASE | re.MULTILINE)
    alerts = (alerts_m.group(1).strip() if alerts_m else "")
    combined = f"{alerts}\n{detail_text}"
    if alerts and alerts.lower() != "none":
        problem = _classify_printer_problem(alerts)
        if problem:
            return problem
    problem = _classify_printer_problem(combined)
    if problem and problem[0] != "ready":
        return problem
    if base_state == "disabled":
        return "offline", "CUPS queue is disabled or unplugged"
    if problem:
        return problem
    return ("ready", "Printing" if base_state == "printing" else "Ready")


def _recommended_role(name: str, driver_name: str, color: bool | None) -> str:
    if color is True:
        return "color"
    if color is False:
        return "bw"
    haystack = f"{name} {driver_name}".lower()
    if any(tok in haystack for tok in ("mono", "monochrome", "b&w", "black & white", "lbp2900", "lbp6030", "m1005", "hl-l23", "1020")):
        return "bw"
    if any(tok in haystack for tok in ("smart tank", "hp540", "hp 540", "color", "ink tank", "pixma g", "l3110", "ecotank")):
        return "color"
    return "both"


def _parse_cups_lpoptions(text: str) -> dict:
    paper_line = next(
        (entry for entry in text.splitlines() if entry.lower().startswith(("pagesize/", "media/"))),
        "",
    )
    paper_values = paper_line.partition(":")[2]
    paper_sizes = sorted({
        size.upper()
        for size in re.findall(r"\b(A4|A3|Legal|Letter)\b", paper_values, flags=re.IGNORECASE)
    })

    color: bool | None = None
    for entry in text.splitlines():
        key, sep, values = entry.partition(":")
        if not sep:
            continue
        key_l = key.lower()
        val_l = values.lower()
        if any(k in key_l for k in ("cngrayscale", "grayscaleonly")):
            if re.search(r"\b(false|off|no)\b", val_l):
                color = True
            elif re.search(r"\b(true|on|yes)\b", val_l):
                color = False
            break
        if any(k in key_l for k in ("colormodel", "cncolormode", "colormode", "outputmode", "processcolormodel", "arcmode")) or (
            "color" in key_l and "/" in key_l
        ):
            has_color = bool(re.search(r"\b(rgb|cmyk|cmy|srgb|adobergb|color|photo|true)\b", val_l))
            has_mono = bool(re.search(r"\b(gray|grayscale|mono|monochrome|black|konly|false)\b", val_l))
            if has_color:
                color = True
            elif has_mono:
                color = False
            break

    duplex: bool | None = None
    for entry in text.splitlines():
        key, sep, values = entry.partition(":")
        if not sep:
            continue
        key_l = key.lower()
        val_l = values.lower()
        if "duplex" in key_l or "2-sided" in key_l:
            if re.search(r"\b(duplexnotumble|duplextumble|longedge|shortedge|true|both)\b", val_l):
                duplex = True
            elif val_l.strip():
                duplex = False
            break

    return {"paper_sizes": paper_sizes, "color": color, "duplex": duplex}


def _parse_windows_printers(entries: list[dict]) -> list[dict]:
    wmi_error_map = {
        4: ("out_of_paper", "Out of paper — reload tray"),
        5: ("ready", "Low toner/ink warning (still ready)"),
        6: ("toner_empty", "Toner or ink cartridge is empty"),
        7: ("door_open", "Printer cover or door is open"),
        8: ("paper_jam", "Paper jam detected"),
        9: ("offline", "Printer is offline or disconnected"),
        11: ("bin_full", "Output tray is full"),
    }
    printers = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        state = str(item.get("status", "")).lower()
        err_code = int(item.get("error_state") or 0) if str(item.get("error_state") or "").isdigit() else 0
        if err_code in wmi_error_map and wmi_error_map[err_code][0] != "ready":
            health_status, health_detail = wmi_error_map[err_code]
        elif item.get("work_offline"):
            health_status, health_detail = "offline", "Windows printer is set to Use Printer Offline"
        else:
            classified = _classify_printer_problem(state)
            if classified and classified[0] != "ready":
                health_status, health_detail = classified
            elif "error" in state:
                health_status, health_detail = "offline", f"Windows printer error ({item.get('status')})"
            elif err_code in wmi_error_map:
                health_status, health_detail = wmi_error_map[err_code]
            elif classified:
                health_status, health_detail = classified
            else:
                health_status = "ready"
                health_detail = "Printing" if "printing" in state else "Warming up" if "warm" in state else "Ready"
        raw_sizes = item.get("paper_sizes")
        if isinstance(raw_sizes, list):
            sizes = [str(size).upper() for size in raw_sizes if str(size).strip()]
        elif raw_sizes:
            sizes = [str(raw_sizes).upper()]
        else:
            sizes = []
        norm_sizes = []
        for s in sizes:
            for cand in ("A4", "A3", "LEGAL", "LETTER"):
                if cand in s and cand not in norm_sizes:
                    norm_sizes.append(cand)
        driver_name = str(item.get("driver_name", "") or "").strip()[:120]
        color = item.get("color") if isinstance(item.get("color"), bool) else None
        duplex = item.get("duplex") if isinstance(item.get("duplex"), bool) else None
        printers.append({
            "name": name,
            "status": health_status,
            "status_detail": health_detail[:120],
            "is_default": bool(item.get("is_default")),
            "color": color,
            "duplex": duplex,
            "paper_sizes": norm_sizes,
            "driver_name": driver_name,
            "recommended_role": _recommended_role(name, driver_name, color),
        })
    return printers


def pair(server_url: str, device_name: str, *, pairing_code: str | None = None) -> dict:
    server_url = _require_safe_server(server_url)
    code = pairing_code.strip() if pairing_code else getpass.getpass("One-time pairing code from the owner dashboard: ").strip()
    if len(code) < 20:
        raise ValueError("The pairing code is invalid or incomplete.")
    request = urllib.request.Request(
        server_url + "/api/agent/pair",
        data=json.dumps({"pairing_code": code, "device_name": device_name}).encode(),
        method="POST", headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
            result = json.loads(response.read(65536))
    except urllib.error.HTTPError as exc:
        raise RuntimeError("Pairing code was rejected. Generate a fresh code and try again.") from exc
    credentials = result.get("agent", {})
    credentials.update({"server_url": server_url, "token": credentials.pop("token", ""),
                        "windows_pdf_printer": os.getenv("SMX_SUMATRA_PATH", "")})
    if not credentials.get("token"):
        raise RuntimeError("The server did not return agent credentials.")
    path = save_config(credentials)
    print(f"Paired with shop {credentials.get('shop_id', '')[:8]}. Credentials saved to {path}.")
    try:
        discovered = discover_printers()
        heartbeat(credentials, discovered, None)
        if discovered:
            print(f"Detected {len(discovered)} driver printer(s) and sent them to Blue Quire:")
            for p in discovered:
                cap = "Color" if p.get("color") else "B&W" if p.get("color") is False else "Auto"
                drv = f" · {p['driver_name']}" if p.get("driver_name") else ""
                print(f"  - {p['name']} [{p['status']}, {cap}, suggested={p.get('recommended_role', 'both')}{drv}]")
        else:
            print("No local OS printers detected right now. You can add or scan printers from the dashboard.")
    except (ConnectionError, RuntimeError, ValueError, OSError):
        print("Paired successfully; start the worker (`python3 print_agent/agent.py run`) to report printers.")
    print("Keep this user account private. Revoke this agent from the owner dashboard if the computer is replaced.")
    return credentials


def discover_printers(runner=subprocess.run) -> list[dict]:
    if os.name == "nt":
        script = (
            "Get-Printer | ForEach-Object { "
            "$c = Get-PrintConfiguration -PrinterName $_.Name -ErrorAction SilentlyContinue; "
            "$w = Get-CimInstance Win32_Printer -Filter (\"Name='\" + ($_.Name -replace \"'\",\"''\") + \"'\") -ErrorAction SilentlyContinue; "
            "$ps = @(); if ($c -and $c.PaperSize) { $ps = @($c.PaperSize.ToString()) }; "
            "[PSCustomObject]@{name=$_.Name; status=$_.PrinterStatus.ToString(); "
            "work_offline=$(if ($w) { [bool]$w.WorkOffline } else { $false }); "
            "error_state=$(if ($w -and $w.DetectedErrorState) { [int]$w.DetectedErrorState } else { 0 }); "
            "is_default=$_.Default; driver_name=$_.DriverName; "
            "color=$(if ($c) { $c.Color } else { $null }); "
            "duplex=$(if ($c -and $c.DuplexingMode) { $c.DuplexingMode -ne 'OneSided' } else { $null }); "
            "paper_sizes=$ps} } | ConvertTo-Json -Compress"
        )
        result = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                        capture_output=True, text=True, timeout=20, check=False)
        if result.returncode != 0:
            return []
        try:
            parsed = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            return []
        entries = parsed if isinstance(parsed, list) else [parsed]
        return _parse_windows_printers(entries)
    if not shutil.which("lpstat"):
        return []
    status = runner(["lpstat", "-p", "-d"], capture_output=True, text=True, timeout=10, check=False)
    default_match = re.search(r"system default destination:\s*(.+)", status.stdout)
    default_name = default_match.group(1).strip() if default_match else ""
    uri_map: dict[str, str] = {}
    uris = runner(["lpstat", "-v"], capture_output=True, text=True, timeout=10, check=False)
    for line in uris.stdout.splitlines():
        vm = re.match(r"device for (.+?):\s*(.+)", line)
        if vm:
            uri_map[vm.group(1).strip()] = vm.group(2).strip()
    auto_enable_cups = os.getenv("SMX_AUTO_ENABLE_CUPS", "").lower() in ("1", "true", "yes")
    discovered = []
    for line in status.stdout.splitlines():
        match = re.match(r"printer (.+?) (?:is (idle|printing|disabled)|now (printing)|disabled)(?:\b|[.\s]|$)", line)
        if not match:
            continue
        name = match.group(1)
        state = match.group(2) or match.group(3) or "disabled"
        options = runner(["lpoptions", "-p", name, "-l"], capture_output=True, text=True, timeout=10, check=False) if shutil.which("lpoptions") else None
        parsed_opts = _parse_cups_lpoptions(options.stdout if options else "")
        driver_name = ""
        detail = runner(["lpstat", "-l", "-p", name], capture_output=True, text=True, timeout=10, check=False)
        desc_m = re.search(r"^\s*Description:\s*(.+)$", detail.stdout, flags=re.MULTILINE)
        if desc_m:
            driver_name = desc_m.group(1).strip()[:120]
        elif name in uri_map:
            driver_name = uri_map[name][:120]
        health_status, health_detail = _classify_cups_health(state, f"{line}\n{detail.stdout}")
        if (auto_enable_cups and state == "disabled" and health_status == "offline"
                and "none" in detail.stdout.lower() and shutil.which("cupsenable")):
            runner(["cupsenable", name], capture_output=True, text=True, timeout=5, check=False)
            recheck = runner(["lpstat", "-l", "-p", name], capture_output=True, text=True, timeout=5, check=False)
            state_m = re.match(r"printer .+? (?:is (idle|printing|disabled)|now (printing)|disabled)", recheck.stdout)
            if state_m:
                new_state = state_m.group(1) or state_m.group(2) or "disabled"
                health_status, health_detail = _classify_cups_health(new_state, recheck.stdout)
        discovered.append({
            "name": name,
            "status": health_status,
            "status_detail": health_detail[:120],
            "is_default": name == default_name,
            "color": parsed_opts["color"],
            "duplex": parsed_opts["duplex"],
            "paper_sizes": parsed_opts["paper_sizes"],
            "driver_name": driver_name,
            "recommended_role": _recommended_role(name, driver_name, parsed_opts["color"]),
        })
    return discovered


def _page_count_hint(data: bytes) -> None:
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Downloaded document exceeded the Print Agent size limit.")
    if data.startswith(b"%PDF-") and b"%%EOF" in data[-2048:]:
        return
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return
    if data.startswith(b"\x89PNG\r\n\x1a\n") and b"IEND\xaeB`\x82" in data[-20:]:
        return
    raise ValueError("Downloaded document failed its file signature check.")


def print_document(config_value: dict, printer_name: str, settings: dict, ticket: str,
                   path: Path, runner=subprocess.run) -> str | None:
    if not isinstance(printer_name, str) or not printer_name or len(printer_name) > 160 or any(ord(c) < 32 or ord(c) == 127 for c in printer_name):
        raise ValueError("Invalid printer name.")
    if not isinstance(ticket, str) or not ticket or len(ticket) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in ticket):
        raise ValueError("Invalid order ticket.")
    if not isinstance(settings, dict) or settings.get("color", "bw") not in ("bw", "color")             or settings.get("sides", "single") not in ("single", "double")             or settings.get("paper_size", "A4") not in ("A4", "A3", "LEGAL", "LETTER")             or settings.get("orientation", "auto") not in ("auto", "portrait", "landscape"):
        raise ValueError("Unsupported printer settings.")
    copies = settings.get("copies", 1)
    if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= 99:
        raise ValueError("Invalid print copy count.")
    page_selection = settings.get("page_selection", "all")
    if not isinstance(page_selection, str) or len(page_selection) > 512 or (
            page_selection != "all" and not PAGE_LIST.fullmatch(page_selection.replace(" ", ""))):
        raise ValueError("Invalid page range supplied for printing.")
    if os.name == "nt":
        executable = config_value.get("windows_pdf_printer") or os.getenv("SMX_SUMATRA_PATH", "")
        if not executable or not Path(executable).is_file():
            raise RuntimeError("Install SumatraPDF and set SMX_SUMATRA_PATH before enabling Windows automatic printing.")
        settings_list = []
        if page_selection != "all":
            settings_list.append(str(page_selection).replace(" ", ""))
        settings_list.append(f"{copies}x")
        settings_list.append(("duplexshort" if settings.get("orientation") == "landscape" else "duplexlong")
                             if settings.get("sides") == "double" else "simplex")
        if settings.get("color") != "color":
            settings_list.append("monochrome")
        paper = {"A4": "A4", "A3": "A3", "LEGAL": "legal", "LETTER": "letter"}.get(settings.get("paper_size", "A4"))
        if paper:
            settings_list.append(f"paper={paper}")
        if settings.get("orientation") in ("portrait", "landscape"):
            settings_list.append(settings["orientation"])
        result = runner([executable, "-print-to", printer_name, "-print-settings", ",".join(settings_list),
                         "-silent", str(path)], capture_output=True, text=True, timeout=120, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"Windows print bridge exited with code {result.returncode}.")
        return None
    if not shutil.which("lp"):
        raise RuntimeError("CUPS `lp` is not installed on this computer.")
    args = ["lp", "-d", printer_name, "-n", str(copies), "-t", ticket]
    if page_selection != "all":
        args.extend(["-P", str(page_selection).replace(" ", "")])
    if settings.get("sides") == "double":
        sides = "two-sided-short-edge" if settings.get("orientation") == "landscape" else "two-sided-long-edge"
    else:
        sides = "one-sided"
    args.extend(["-o", f"sides={sides}"])
    if settings.get("pages_per_sheet") == 1:
        args.extend(["-o", "number-up=1", "-o", "Collate=True"])
    args.extend(["-o", "ColorModel=RGB" if settings.get("color") == "color" else "ColorModel=Gray"])
    if settings.get("orientation") in ("portrait", "landscape"):
        args.extend(["-o", "orientation-requested=" + ("4" if settings["orientation"] == "landscape" else "3")])
    args.extend(["-o", "media=" + str(settings.get("paper_size", "A4")), str(path)])
    result = runner(args, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "CUPS rejected the print job.").strip()[:300]
        raise RuntimeError(detail)
    match = re.search(r"request id is\s+([^\s]+)", result.stdout or "")
    return match.group(1) if match else None


def _ledger_path() -> Path:
    return config_directory() / "pending-reports.json"


def _read_ledger() -> dict:
    try:
        ledger = json.loads(_ledger_path().read_text(encoding="utf-8"))
        if not isinstance(ledger, dict) or any(
                not isinstance(key, str) or not re.fullmatch(r"[a-f0-9-]{36}", key) or not isinstance(report, dict)
                for key, report in ledger.items()):
            raise RuntimeError("Agent report ledger is invalid. Preserve it and contact support.")
        return ledger
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        raise RuntimeError("Agent report ledger is corrupted. Preserve the file and contact support before clearing it.")


def _save_ledger(ledger: dict) -> None:
    _write_json(_ledger_path(), ledger)


def _post_report(config_value: dict, job_id: str, state: str, detail: str = "",
                 spooler_job_id: str | None = None) -> None:
    api_request(config_value, "POST", f"/api/agent/jobs/{job_id}/report", {
        "state": state, "detail": detail[:500], "spooler_job_id": spooler_job_id,
    })


def flush_reports(config_value: dict, logger: logging.Logger) -> str | None:
    ledger = _read_ledger()
    active_id = None
    for job_id, report in list(ledger.items()):
        if report.get("state") == "submitting":
            # Reconcile only with authoritative server state; owner resolves
            # unknown physical outcomes before the agent will accept more work.
            try:
                response, _ = api_request(config_value, "GET", f"/api/agent/jobs/{job_id}/state")
                state = ((response or {}).get("job") or {}).get("status")
                if state in ("queued", "failed", "cancelled", "completed", "submitted", "spooler_reported"):
                    ledger.pop(job_id, None)
                    _save_ledger(ledger)
                    continue
                if state in ("claimed", "downloading"):
                    _post_report(config_value, job_id, "requeue", "No spooler submission started before agent restart; re-queuing safely.")
                    ledger.pop(job_id, None)
                    _save_ledger(ledger)
                    continue
            except (ConnectionError, RuntimeError, ValueError):
                pass
            active_id = job_id
            continue
        if report.get("state") not in ("submitted", "failed", "requeue"):
            active_id = job_id
            continue
        try:
            _post_report(config_value, job_id, report["state"], report.get("detail", ""), report.get("spooler_job_id"))
        except (ConnectionError, RuntimeError) as exc:
            logger.warning("Could not report job %s yet: %s", job_id[:8], exc)
            # An owner may already have resolved the job since the original
            # report was saved. Trust only the assigned-job state endpoint.
            try:
                response, _ = api_request(config_value, "GET", f"/api/agent/jobs/{job_id}/state")
                state = ((response or {}).get("job") or {}).get("status")
                if state in ("queued", "failed", "cancelled", "completed", "submitted", "spooler_reported"):
                    ledger.pop(job_id, None)
                    _save_ledger(ledger)
                    continue
            except (ConnectionError, RuntimeError, ValueError):
                pass
            active_id = job_id
            continue
        ledger.pop(job_id, None)
        _save_ledger(ledger)
    return active_id


def _store_report(job_id: str, state: str, detail: str = "", spooler_job_id: str | None = None) -> None:
    ledger = _read_ledger()
    ledger[job_id] = {"state": state, "detail": detail[:500], "spooler_job_id": spooler_job_id}
    _save_ledger(ledger)


def _remove_report(job_id: str) -> None:
    ledger = _read_ledger()
    if job_id in ledger:
        ledger.pop(job_id)
        _save_ledger(ledger)


def _verify_spooler_ready(config_value: dict) -> None:
    if os.name == "nt":
        executable = config_value.get("windows_pdf_printer") or os.getenv("SMX_SUMATRA_PATH", "")
        if not executable or not Path(executable).is_file():
            raise RuntimeError("Install SumatraPDF and set SMX_SUMATRA_PATH before enabling Windows automatic printing.")
    elif not shutil.which("lp"):
        raise RuntimeError("CUPS `lp` is not installed on this computer.")


def process_job(config_value: dict, job: dict, logger: logging.Logger) -> str | None:
    job_id = job.get("id", "")
    if not re.fullmatch(r"[a-f0-9-]{36}", job_id):
        raise ValueError("Server sent an invalid print job identifier.")
    ledger = _read_ledger()
    saved = ledger.get(job_id)
    if saved and saved.get("state") in ("submitted", "failed", "submitting", "requeue"):
        return flush_reports(config_value, logger)
    try:
        # Check spooler binary & download before marking submission_started.
        _verify_spooler_ready(config_value)
        # The job ID is a server-generated UUID; the download path is constrained to this agent API.
        data = download_document(config_value, job_id)
        _page_count_hint(data)
        # Re-check live hardware health right before invoking the OS spooler (catches sudden out-of-paper / jam / unplug).
        live_printers = discover_printers()
        target_name = str(job.get("printer", "")).strip().lower()
        live_match = next((p for p in live_printers if p.get("name", "").strip().lower() == target_name), None)
        if live_match and live_match.get("status") != "ready":
            issue_msg = live_match.get("status_detail") or live_match.get("status") or "printer not ready"
            logger.warning("Pre-flight halted job %s: %s (%s). Re-queuing for failover/paper reload.",
                           job_id[:8], job["printer"], issue_msg)
            try:
                heartbeat(config_value, live_printers, None, last_error=f"{job['printer']}: {issue_msg}")
            except Exception:
                pass
            _store_report(job_id, "requeue", f"Waiting: {job['printer']} — {issue_msg}")
            try:
                flush_reports(config_value, logger)
            except Exception:
                logger.exception("Could not requeue pre-flight halted job %s", job_id[:8])
            return None
        suffix = ".pdf" if data.startswith(b"%PDF-") else ".jpg" if data.startswith(b"\xff\xd8\xff") else ".png"
        with tempfile.TemporaryDirectory(prefix="smx-print-") as directory:
            document = Path(directory) / f"{job_id}{suffix}"
            document.write_bytes(data)
            _store_report(job_id, "submitting")
            _post_report(config_value, job_id, "submission_started")
            try:
                spooler_id = print_document(config_value, job["printer"], job["settings"], job["ticket"], document)
            except subprocess.TimeoutExpired:
                logger.error("Print command timed out for job %s; submission state requires owner review.", job_id[:8])
                return job_id
            except Exception:
                # A local process error/timeout after the server acknowledged
                # submission is not evidence of no physical output.
                logger.exception("Print command outcome uncertain for job %s; staff must check the spooler.", job_id[:8])
                return job_id
            _store_report(job_id, "submitted", spooler_job_id=spooler_id)
            try:
                pending = flush_reports(config_value, logger)
            except Exception:
                pending = job_id
                logger.exception("Job %s was submitted but its status report is queued locally.", job_id[:8])
            logger.info("Submitted job %s for ticket %s to printer %s.", job_id[:8], job["ticket"], job["printer"])
            return pending
    except (ConnectionError, RuntimeError, ValueError) as exc:
        # If no OS submission started, transient errors can requeue safely while deterministic config errors fail fast.
        current = _read_ledger().get(job_id)
        if not current or current.get("state") != "submitting":
            report_state = "requeue" if isinstance(exc, (ConnectionError, TimeoutError)) else "failed"
            _store_report(job_id, report_state, str(exc)[:500])
            try:
                flush_reports(config_value, logger)
            except Exception:
                logger.exception("Could not report job pre-submission status %s", job_id[:8])
        else:
            logger.error("Job %s has uncertain submission state; operator review is required: %s", job_id[:8], exc)
        return job_id if current and current.get("state") == "submitting" else None


def heartbeat(config_value: dict, printers: list[dict], active_job_id: str | None, last_error: str | None = None) -> dict:
    payload, _ = api_request(config_value, "POST", "/api/agent/heartbeat", {
        "version": AGENT_VERSION, "printers": printers, "active_job_id": active_job_id, "last_error": last_error,
    })
    return payload or {}


@contextmanager
def _single_worker_lock():
    directory = config_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # OS locks are released even after process crashes; a stale filename is OK.
    fd = os.open(directory / "agent.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("A Print Agent worker is already running on this account.") from exc
        yield
    finally:
        os.close(fd)


def run_agent(config_value: dict) -> None:
    with _single_worker_lock():
        _run_agent(config_value)


def _run_agent(config_value: dict) -> None:
    directory = config_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    logger = logging.getLogger("smarth_xerox.print_agent")
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(directory / "agent.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.addHandler(logging.StreamHandler())
    logger.info("Blue Quire Print Agent %s starting for shop %s.", AGENT_VERSION, config_value["shop_id"][:8])
    pending_active = flush_reports(config_value, logger)
    backoff = 2
    while True:
        try:
            printers = discover_printers()
            active_job = pending_active
            hb = heartbeat(config_value, printers, active_job)
            pending_active = flush_reports(config_value, logger)
            active_job = pending_active
            if active_job:
                time.sleep(5)
                continue
            result, _ = api_request(config_value, "GET", "/api/agent/jobs/next")
            job = result.get("job") if result else None
            if job:
                pending_active = process_job(config_value, job, logger)
                continue
            backoff = 2
            time.sleep(1 if hb.get("scan_requested") else 5)
        except KeyboardInterrupt:
            logger.info("Print Agent stopping.")
            return
        except (ConnectionError, TimeoutError) as exc:
            logger.warning("Server connection failed: %s; retrying in %s seconds.", exc, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
        except Exception:
            logger.exception("Print Agent cycle failed; reconnecting in %s seconds.", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


def make_test_pdf(*, color: bool = False, printer_name: str = "") -> bytes:
    safe_label = re.sub(r"[^A-Za-z0-9 _.-]+", "", printer_name)[:48]
    if color:
        stream = (
            b"0.09 0.35 0.65 rg 72 670 110 24 re f "
            b"0.16 0.62 0.39 rg 192 670 110 24 re f "
            b"0.85 0.36 0.16 rg 312 670 110 24 re f "
            b"0 0 0 rg BT /F1 18 Tf 72 720 Td (Blue Quire Color Printer Test"
            + (f" - {safe_label}".encode("ascii") if safe_label else b"")
            + b") Tj ET"
        )
    else:
        stream = (
            b"0 0 0 rg BT /F1 18 Tf 72 720 Td (Blue Quire B&W Print Agent Test"
            + (f" - {safe_label}".encode("ascii") if safe_label else b"")
            + b") Tj ET"
        )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, content in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + content + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(pdf)


def local_test_print(config_value: dict, *, printer_name: str | None = None, color: bool = False) -> None:
    printers = discover_printers()
    if not printers:
        raise RuntimeError("No printers were discovered. Check CUPS or Windows printer settings first.")
    ready = [printer for printer in printers if printer["status"] == "ready"]
    if not ready:
        raise RuntimeError("No ready printers were found.")
    if printer_name:
        printer = next((item for item in ready if item["name"].lower() == printer_name.strip().lower()), None)
        if printer is None:
            raise RuntimeError(f"Ready printer '{printer_name}' was not found among connected drivers.")
    else:
        print("Discovered ready printers:")
        for index, item in enumerate(ready, start=1):
            cap = "Color" if item.get("color") else "B&W" if item.get("color") is False else "Auto"
            print(f"{index}. {item['name']} [{cap}, suggested={item.get('recommended_role', 'both')}]" + (" (default)" if item["is_default"] else ""))
        if color:
            printer = next((item for item in ready if item.get("color") is True), None) or next((item for item in ready if item["is_default"]), ready[0])
        else:
            printer = next((item for item in ready if item.get("color") is False), None) or next((item for item in ready if item["is_default"]), ready[0])
    mode_label = "color" if color else "B&W"
    answer = input(f"Send a one-page {mode_label} test print to {printer['name']}? Type YES to continue: ")
    if answer != "YES":
        print("Test print cancelled.")
        return
    with tempfile.TemporaryDirectory(prefix="smx-test-print-") as directory:
        path = Path(directory) / "smarth-xerox-test.pdf"
        path.write_bytes(make_test_pdf(color=color, printer_name=printer["name"]))
        spooler_id = print_document(config_value, printer["name"], {
            "copies": 1, "page_selection": "all", "sides": "single", "color": "color" if color else "bw", "paper_size": "A4",
        }, "TEST", path)
    print(f"Submitted to the local print service ({printer['name']}). Spooler reference: {spooler_id or 'not returned'}.")
    print("Confirm that paper came out correctly at the shop printer.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Blue Quire local printer agent")
    sub = parser.add_subparsers(dest="command", required=True)
    pair_parser = sub.add_parser("pair", help="pair this computer with a shop")
    pair_parser.add_argument("--url", required=True, help="shop system URL")
    pair_parser.add_argument("--name", default=platform.node() or "Shop printer computer")
    sub.add_parser("run", help="run the automatic print worker")
    disc_parser = sub.add_parser("discover", help="inspect connected OS printer drivers and capabilities")
    disc_parser.add_argument("--json", action="store_true", help="output JSON printer list")
    test_parser = sub.add_parser("test", help="discover a printer and send a confirmed test page")
    test_parser.add_argument("--printer", help="specific connected printer name to test")
    test_parser.add_argument("--color", action="store_true", help="send a color test page instead of B&W")
    args = parser.parse_args()
    if args.command == "pair":
        with _single_worker_lock():
            if _read_ledger():
                raise RuntimeError("Resolve the existing worker's pending job reports before pairing this computer again.")
            pair(args.url, args.name)
    elif args.command == "discover":
        printers = discover_printers()
        if args.json:
            print(json.dumps({"printers": printers}, indent=2))
        elif not printers:
            print("No OS printers detected by driver probe.")
        else:
            for item in printers:
                cap = "Color" if item.get("color") else "B&W" if item.get("color") is False else "Unknown color"
                dup = "Duplex" if item.get("duplex") else "Simplex" if item.get("duplex") is False else "Unknown duplex"
                sizes = ",".join(item.get("paper_sizes") or []) or "A4"
                print(f"- {item['name']} ({item['status']}, {cap}, {dup}, sizes={sizes}, role={item.get('recommended_role', 'both')})"
                      + (" [default]" if item["is_default"] else ""))
    elif args.command == "test":
        local_test_print(load_config(), printer_name=args.printer, color=args.color)
    else:
        run_agent(load_config())


if __name__ == "__main__":
    main()
