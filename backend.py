#!/usr/bin/env python3
"""CodexSwapper backend API bridge for pywebview (WebView2)."""

from __future__ import annotations

import base64
import ctypes
import datetime as dt
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
OPENAI_AUTH_CLAIM = "https://api.openai.com/auth"
OPENAI_PROFILE_CLAIM = "https://api.openai.com/profile"
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
AUTH_URL = "https://chatgpt.com/auth/login"
MAX_BACKUPS = 25


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel


def get_codex_home() -> Path:
    env = os.environ.get("CODEX_HOME")
    return Path(env).expanduser() if env else Path.home() / ".codex"


def get_store_dir() -> Path:
    env = os.environ.get("CODEX_SWAP_HOME")
    return Path(env).expanduser() if env else Path.home() / ".codex-accounts"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def decode_jwt_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    pad = "=" * (-len(payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload + pad)
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def make_initials(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-zА-Яа-яЁё0-9\s._-]", "", text).strip()
    parts = [p for p in re.split(r"[\s._-]+", cleaned) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "CX"


RU_MONTHS_SHORT = ("", "янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def find_codex_bin() -> str | None:
    on_path = shutil.which("codex")
    if on_path:
        return on_path
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            bin_root = Path(local_app) / "OpenAI" / "Codex" / "bin"
            if bin_root.exists():
                found = sorted(
                    bin_root.glob("*/codex.exe"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if found:
                    return str(found[0])
    return None


def format_reset_clock(reset_at: Any) -> str:
    if not isinstance(reset_at, (int, float)) or reset_at <= 0:
        return ""
    try:
        d = dt.datetime.fromtimestamp(reset_at)
        return f"{d.day} {RU_MONTHS_SHORT[d.month]}, {d.strftime('%H:%M')}"
    except Exception:
        return ""


def format_reset_delta(reset_at: Any, reset_after_seconds: Any) -> str:
    now = time.time()
    seconds: float | None = None
    if isinstance(reset_at, (int, float)) and reset_at > now:
        seconds = reset_at - now
    elif isinstance(reset_after_seconds, (int, float)) and reset_after_seconds > 0:
        seconds = float(reset_after_seconds)
    elif isinstance(reset_at, (int, float)) and reset_at <= now:
        return "скоро"
    if seconds is None:
        return ""
    total_min = max(1, int(round(seconds / 60)))
    days, rem_min = divmod(total_min, 1440)
    hours, mins = divmod(rem_min, 60)
    if days >= 1:
        if hours > 0:
            return f"через {days}д {hours}ч"
        return f"через {days}д"
    if hours >= 1:
        if mins > 0:
            return f"через {hours}ч {mins}м"
        return f"через {hours}ч"
    return f"через {mins}м"


def is_window_untouched(used_pct: int, reset_after: Any, window_seconds: Any) -> bool:
    if used_pct > 0:
        return False
    if isinstance(reset_after, (int, float)) and isinstance(window_seconds, (int, float)) and window_seconds > 0:
        return reset_after >= window_seconds - 120
    return True


def parse_usage_payload(payload: dict[str, Any]) -> dict[str, Any]:
    rl = payload.get("rate_limit") if isinstance(payload.get("rate_limit"), dict) else {}
    primary = rl.get("primary_window") if isinstance(rl.get("primary_window"), dict) else None
    secondary = rl.get("secondary_window") if isinstance(rl.get("secondary_window"), dict) else None
    limit_reached = bool(rl.get("limit_reached")) or (rl.get("allowed") is False)

    def normalize_window(win: dict[str, Any] | None, fallback_label: str) -> dict[str, Any] | None:
        if not win:
            return None
        used = win.get("used_percent")
        if used is None:
            return None
        try:
            used_f = max(0.0, min(100.0, float(used)))
            used_pct = int(round(used_f))
            remaining_pct = max(0, min(100, int(round(100.0 - used_f))))
        except Exception:
            return None
        if limit_reached and used_pct >= 99:
            remaining_pct = 0
            used_pct = 100
        secs = win.get("limit_window_seconds")
        label = fallback_label
        if isinstance(secs, (int, float)):
            if secs <= 21600:
                label = "5ч"
            elif secs <= 90000:
                label = "24ч"
            elif secs >= 500000:
                label = "7д"
        reset_at = win.get("reset_at")
        reset_after = win.get("reset_after_seconds")
        untouched = is_window_untouched(used_pct, reset_after, secs)
        reset_clock = "" if untouched else format_reset_clock(reset_at)
        reset_text = "не начато" if untouched else format_reset_delta(reset_at, reset_after)
        return {
            "label": label,
            "used_percent": used_pct,
            "remaining_percent": remaining_pct,
            "untouched": untouched,
            "reset_at": reset_at if isinstance(reset_at, (int, float)) else None,
            "reset_after_seconds": reset_after if isinstance(reset_after, (int, float)) else None,
            "reset_clock": reset_clock,
            "reset_text": reset_text,
            "window_seconds": secs if isinstance(secs, (int, float)) else None,
        }

    w1 = normalize_window(primary, "5ч")
    w2 = normalize_window(secondary, "7д")

    # Sort windows so short (5h) comes before long (7d)
    windows = [w for w in (w1, w2) if w is not None]
    windows.sort(key=lambda w: w["window_seconds"] or 0)

    short_win = next((w for w in windows if (w["window_seconds"] or 0) < 400000), None)
    long_win = next((w for w in windows if (w["window_seconds"] or 0) >= 400000), None)
    if not short_win and not long_win and windows:
        short_win = windows[0]

    credits = payload.get("credits") if isinstance(payload.get("credits"), dict) else {}
    balance = credits.get("balance")

    return {
        "ok": True,
        "expired": False,
        "limit_reached": limit_reached,
        "plan_type": str(payload.get("plan_type") or ""),
        "window_5h": short_win,
        "window_7d": long_win,
        "credits_balance": str(balance) if balance is not None else None,
        "fetched_at": int(time.time()),
        "error": None,
    }


def extract_auth_info(auth_data: dict[str, Any]) -> dict[str, Any]:
    tokens = auth_data.get("tokens") if isinstance(auth_data.get("tokens"), dict) else {}
    id_token = tokens.get("id_token") if isinstance(tokens.get("id_token"), str) else ""
    access_token = tokens.get("access_token") if isinstance(tokens.get("access_token"), str) else ""

    id_claims = decode_jwt_payload(id_token) if id_token else {}
    acc_claims = decode_jwt_payload(access_token) if access_token else {}
    auth_claim = id_claims.get(OPENAI_AUTH_CLAIM) if isinstance(id_claims.get(OPENAI_AUTH_CLAIM), dict) else {}
    prof_claim = id_claims.get(OPENAI_PROFILE_CLAIM) if isinstance(id_claims.get(OPENAI_PROFILE_CLAIM), dict) else {}

    email = str(id_claims.get("email") or prof_claim.get("email") or acc_claims.get("email") or "")
    display_name = str(id_claims.get("name") or prof_claim.get("name") or "")
    if not display_name and email:
        display_name = email.split("@")[0].replace(".", " ").replace("_", " ").title()
    if not email and auth_data.get("OPENAI_API_KEY"):
        email = "API key"
        display_name = display_name or "OpenAI API"

    picture = str(id_claims.get("picture") or prof_claim.get("picture") or "")
    plan = str(auth_claim.get("chatgpt_plan_type") or "").capitalize()
    if not plan and auth_data.get("OPENAI_API_KEY"):
        plan = "API"

    account_id = str(tokens.get("account_id") or auth_claim.get("chatgpt_account_id") or "")
    last_refresh = str(auth_data.get("last_refresh") or "")

    # Local expiry hint from access_token/id_token exp (only flag clearly expired if no refresh token)
    exp_ts = acc_claims.get("exp") or id_claims.get("exp")
    has_refresh = bool(tokens.get("refresh_token"))
    local_expired = False
    if isinstance(exp_ts, (int, float)) and exp_ts < time.time() and not has_refresh:
        local_expired = True

    return {
        "display_name": display_name or "ChatGPT Account",
        "email": email or "—",
        "plan": plan,
        "account_id": account_id,
        "picture": picture,
        "auth_mode": str(auth_data.get("auth_mode") or "chatgpt"),
        "last_refresh": last_refresh[:19].replace("T", " ") if last_refresh else "",
        "exp_ts": exp_ts if isinstance(exp_ts, (int, float)) else None,
        "local_expired": local_expired,
        "has_access_token": bool(access_token),
        "is_api_key": bool(auth_data.get("OPENAI_API_KEY")) and not access_token,
    }


def apply_windows_titlebar_theme(window: Any, is_dark: bool) -> None:
    if sys.platform != "win32" or window is None:
        return
    try:
        hwnd = None
        if hasattr(window, "native") and window.native is not None:
            handle = getattr(window.native, "Handle", None)
            if handle is not None:
                hwnd = int(handle.ToInt64())
        if hwnd:
            val = ctypes.c_int(1 if is_dark else 0)
            for attr in (20, 19):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val)
                )
    except Exception:
        pass


def get_system_is_dark() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return val == 0
    except Exception:
        return True


# Process knowledge base for VPN & bypass diagnostics
DPI_BYPASS_PROCS = {
    "winws.exe": ("zapret (winws)", "DPI-обход"),
    "goodbyedpi.exe": ("GoodbyeDPI", "DPI-обход"),
    "ciadpi.exe": ("ByeDPI", "DPI-обход"),
    "byedpi.exe": ("ByeDPI", "DPI-обход"),
    "powertunnel.exe": ("PowerTunnel", "DPI-обход"),
}

VPN_PROXY_PROCS = {
    "xray.exe": ("Xray Core", "Прокси-ядро"),
    "sing-box.exe": ("sing-box", "Прокси-ядро"),
    "v2ray.exe": ("v2ray Core", "Прокси-ядро"),
    "v2rayn.exe": ("v2rayN", "Прокси-клиент"),
    "nekobox.exe": ("NekoBox", "Прокси-клиент"),
    "nekoray.exe": ("NekoRay", "Прокси-клиент"),
    "hiddify.exe": ("Hiddify", "VPN / прокси"),
    "hiddifynext.exe": ("Hiddify Next", "VPN / прокси"),
    "happ.exe": ("Happ", "VPN / прокси"),
    "clash-verge.exe": ("Clash Verge", "Прокси-клиент"),
    "clash-meta.exe": ("Clash Meta (Mihomo)", "Прокси-ядро"),
    "mihomo.exe": ("Mihomo", "Прокси-ядро"),
    "flclash.exe": ("FlClash", "Прокси-клиент"),
    "amneziawg.exe": ("AmneziaWG", "VPN"),
    "amneziavpn.exe": ("AmneziaVPN", "VPN"),
    "wireguard.exe": ("WireGuard", "VPN"),
    "openvpn.exe": ("OpenVPN", "VPN"),
    "openvpn-gui.exe": ("OpenVPN GUI", "VPN"),
    "warp-svc.exe": ("Cloudflare WARP", "VPN / WARP"),
    "cloudflare warp.exe": ("Cloudflare WARP", "VPN / WARP"),
    "outline.exe": ("Outline", "VPN"),
    "protonvpn.exe": ("Proton VPN", "VPN"),
    "nordvpn.exe": ("NordVPN", "VPN"),
    "mullvad-vpn.exe": ("Mullvad VPN", "VPN"),
    "tailscaled.exe": ("Tailscale", "Mesh VPN"),
    "zerotier-one_x64.exe": ("ZeroTier", "Mesh VPN"),
    "proxifier.exe": ("Proxifier", "Перехват трафика"),
    "adguardsvc.exe": ("AdGuard", "Фильтрация трафика"),
}

VPN_ADAPTER_KEYWORDS = (
    "wintun", "wireguard", "tap-windows", "tun", "openvpn", "amnezia",
    "cloudflare", "warp", "tailscale", "zerotier", "proton", "nordlynx",
    "mullvad", "outline", "sing-box", "singbox", "clash", "mihomo",
    "hiddify", "happ", "nekobox", "v2ray", "vpn", "fortinet", "cisco",
)


def _list_running_processes() -> list[dict[str, Any]]:
    """Return list of running processes via Windows tasklist without extra deps."""
    if sys.platform != "win32":
        return []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            creationflags=flags,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        # Try utf-8 then cp866/cp1251 fallback for Russian Windows
        text = None
        for enc in ("utf-8", "cp866", "cp1251"):
            try:
                text = out.decode(enc)
                break
            except Exception:
                continue
        if not text:
            return []
        import csv
        procs = []
        for row in csv.reader(text.splitlines()):
            if len(row) >= 2:
                name = row[0].strip()
                try:
                    pid = int(row[1].strip())
                except Exception:
                    continue
                procs.append({"name": name, "lower": name.lower(), "pid": pid})
        return procs
    except Exception:
        return []


def _get_system_proxy() -> dict[str, Any]:
    env_proxies = urllib.request.getproxies()
    result = {"enabled": False, "server": "", "source": ""}
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server = ""
                try:
                    server, _ = winreg.QueryValueEx(key, "ProxyServer")
                except FileNotFoundError:
                    pass
                if enabled and server:
                    return {"enabled": True, "server": str(server), "source": "Windows"}
        except Exception:
            pass
    for proto in ("https", "http", "all"):
        val = env_proxies.get(proto)
        if val:
            return {"enabled": True, "server": str(val), "source": "ENV"}
    return result


def _detect_vpn_adapters() -> list[str]:
    if sys.platform != "win32":
        return []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    found: list[str] = []
    try:
        ps_cmd = (
            "Get-NetAdapter | Where-Object {$_.Status -eq 'Up'} | "
            "ForEach-Object {\"$($_.Name)|$($_.InterfaceDescription)\"}"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            creationflags=flags,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        text = out.decode("utf-8", "replace")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            low = line.lower()
            if any(k in low for k in VPN_ADAPTER_KEYWORDS):
                name = line.split("|", 1)[0].strip()
                if name and name not in found:
                    found.append(name)
    except Exception:
        pass
    return found


def _probe_url(url: str, label: str, purpose: str, timeout: float = 5.0) -> dict[str, Any]:
    start = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": "CodexSwapper/3.0"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ms = int((time.perf_counter() - start) * 1000)
            code = getattr(resp, "status", 200)
            body = resp.read(2048).decode("utf-8", "replace") if "cdn-cgi/trace" in url else ""
            return {
                "label": label,
                "purpose": purpose,
                "url": url,
                "reachable": True,
                "blocked": False,
                "status_code": code,
                "latency_ms": ms,
                "error": None,
                "body": body,
            }
    except urllib.error.HTTPError as exc:
        ms = int((time.perf_counter() - start) * 1000)
        code = exc.code
        # Read small snippet to detect OpenAI geo/country restriction vs normal 401/403 challenge
        snippet = ""
        try:
            snippet = exc.read(1024).decode("utf-8", "replace").lower()
        except Exception:
            pass
        geo_blocked = (
            code == 403
            and any(w in snippet for w in ("unsupported_country", "country_not_supported", "region", "not available in your country"))
        )
        # Normal 401 on /v1/models or 403 Cloudflare challenge on chatgpt.com still means TCP+TLS reached OpenAI
        cf_challenge = code == 403 and ("just a moment" in snippet or "cloudflare" in snippet or "cf-ray" in str(exc.headers).lower())
        reachable = not geo_blocked
        return {
            "label": label,
            "purpose": purpose,
            "url": url,
            "reachable": reachable,
            "blocked": geo_blocked,
            "cf_challenge": cf_challenge,
            "status_code": code,
            "latency_ms": ms,
            "error": "Регион не поддерживается" if geo_blocked else None,
            "body": "",
        }
    except Exception as exc:
        ms = int((time.perf_counter() - start) * 1000)
        reason = str(exc)
        if "timed out" in reason.lower():
            short = "Таймаут соединения"
        elif "ssl" in reason.lower() or "eof" in reason.lower() or "handshake" in reason.lower():
            short = "Сброс TLS / блокировка DPI"
        elif "name or service" in reason.lower() or "getaddrinfo" in reason.lower():
            short = "Ошибка DNS"
        elif "refused" in reason.lower():
            short = "Соединение отклонено"
        else:
            short = "Нет соединения"
        return {
            "label": label,
            "purpose": purpose,
            "url": url,
            "reachable": False,
            "blocked": False,
            "status_code": None,
            "latency_ms": ms,
            "error": short,
            "body": "",
        }


def _parse_cf_trace(body: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in body.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip()
    return info


class SwapperAPI:
    def __init__(self) -> None:
        self._window = None
        self._lock = threading.Lock()
        self._avatar_cache_mem: dict[str, str] = {}
        self._avatar_inflight: set[str] = set()
        self._auth_watching = False
        self._auth_prev_mtime = 0.0
        self._auth_mode: str | None = None
        self._auth_target_name: str | None = None
        self._compact = False

    def attach_window(self, window: Any) -> None:
        self._window = window

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------
    def _auth_path(self) -> Path:
        return get_codex_home() / "auth.json"

    def _profiles_dir(self) -> Path:
        return get_store_dir() / "profiles"

    def _avatars_dir(self) -> Path:
        return get_store_dir() / "avatars"

    def _backups_dir(self) -> Path:
        return get_store_dir() / "backups"

    def _meta_path(self) -> Path:
        return get_store_dir() / "meta.json"

    def _settings_path(self) -> Path:
        return get_store_dir() / "settings.json"

    def _usage_cache_path(self) -> Path:
        return get_store_dir() / "usage_cache.json"

    def _last_backup_path(self) -> Path:
        return get_store_dir() / "last_backup.json"

    def _ensure_dirs(self) -> None:
        self._profiles_dir().mkdir(parents=True, exist_ok=True)
        self._avatars_dir().mkdir(parents=True, exist_ok=True)
        self._backups_dir().mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Metadata, Settings & Cache
    # ------------------------------------------------------------------
    def _load_meta(self) -> dict[str, Any]:
        p = self._meta_path()
        if p.exists():
            try:
                return load_json(p)
            except Exception:
                pass
        return {}

    def _save_meta(self, meta: dict[str, Any]) -> None:
        self._ensure_dirs()
        atomic_write_json(self._meta_path(), meta)

    def _load_settings(self) -> dict[str, Any]:
        defaults = {
            "theme": "dark",  # dark | light | oled | system
            "auto_sync": True,
            "auto_fetch_limits": True,
        }
        p = self._settings_path()
        if p.exists():
            try:
                stored = load_json(p)
                defaults.update({k: stored[k] for k in defaults if k in stored})
            except Exception:
                pass
        if defaults["theme"] not in {"dark", "light", "oled", "system"}:
            defaults["theme"] = "dark"
        return defaults

    def _save_settings(self, data: dict[str, Any]) -> None:
        self._ensure_dirs()
        atomic_write_json(self._settings_path(), data)

    def _load_usage_cache(self) -> dict[str, Any]:
        p = self._usage_cache_path()
        if p.exists():
            try:
                return load_json(p)
            except Exception:
                pass
        return {}

    def _save_usage_cache(self, cache: dict[str, Any]) -> None:
        self._ensure_dirs()
        atomic_write_json(self._usage_cache_path(), cache)

    def _usage_key(self, info: dict[str, Any], name: str) -> str:
        return info["account_id"] or info["email"] or name

    def _safe_profile_path(self, name: str) -> Path | None:
        clean = (name or "").strip()
        if not clean or not NAME_RE.match(clean) or clean in {".", ".."}:
            return None
        pdir = self._profiles_dir().resolve()
        candidate = (pdir / f"{clean}.json").resolve()
        if candidate.parent != pdir:
            return None
        return candidate

    @staticmethod
    def _detect_image_mime(raw: bytes) -> str | None:
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if raw[:3] == b"\xff\xd8\xff":
            return "image/jpeg"
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return "image/webp"
        if raw[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
        return None

    def _avatar_data_url(self, info: dict[str, Any]) -> str | None:
        url = info.get("picture") or ""
        if not url or not url.startswith("http"):
            return None
        digest = hashlib.md5((info["account_id"] or info["email"] or url).encode("utf-8", "ignore")).hexdigest()[:16]
        if digest in self._avatar_cache_mem:
            return self._avatar_cache_mem[digest]

        dest = self._avatars_dir() / f"{digest}.img"
        if dest.exists():
            try:
                raw = dest.read_bytes()
                mime = self._detect_image_mime(raw)
                if mime:
                    data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
                    self._avatar_cache_mem[digest] = data_url
                    return data_url
                dest.unlink(missing_ok=True)
            except Exception:
                pass

        if digest not in self._avatar_inflight:
            self._avatar_inflight.add(digest)
            threading.Thread(target=self._download_avatar, args=(url, dest, digest), daemon=True).start()
        return None

    def _download_avatar(self, url: str, dest: Path, digest: str) -> None:
        try:
            self._ensure_dirs()
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                raw = resp.read(2 * 1024 * 1024 + 1)
            if not raw or len(raw) > 2 * 1024 * 1024:
                return
            mime = self._detect_image_mime(raw)
            if not mime:
                return
            dest.write_bytes(raw)
            self._avatar_cache_mem[digest] = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        except Exception:
            pass
        finally:
            self._avatar_inflight.discard(digest)

    def _create_backup(self, live_data: dict[str, Any], label: str = "auto") -> None:
        self._ensure_dirs()
        # Keep backwards-compatible last_backup.json
        atomic_write_json(self._last_backup_path(), live_data)
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-") or "session"
        snap = self._backups_dir() / f"{ts}_{safe_label}.json"
        counter = 1
        while snap.exists():
            snap = self._backups_dir() / f"{ts}_{counter}_{safe_label}.json"
            counter += 1
        atomic_write_json(snap, live_data)
        # Prune old backups
        snaps = sorted(self._backups_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in snaps[MAX_BACKUPS:]:
            try:
                old.unlink()
            except Exception:
                pass

    def _sync_live_if_enabled(self, live_data: dict[str, Any]) -> str | None:
        settings = self._load_settings()
        if not settings.get("auto_sync", True):
            return None
        live_info = extract_auth_info(live_data)
        if not live_info["account_id"]:
            return None
        pdir = self._profiles_dir()
        if not pdir.exists():
            return None
        for p in sorted(pdir.glob("*.json")):
            try:
                saved = load_json(p)
                if extract_auth_info(saved)["account_id"] == live_info["account_id"]:
                    atomic_write_json(p, live_data)
                    return p.stem
            except Exception:
                continue
        return None

    def _refresh_usage_texts(self, usage: dict[str, Any] | None) -> dict[str, Any] | None:
        if not usage or not isinstance(usage, dict):
            return None
        copy = dict(usage)
        for k in ("window_5h", "window_7d"):
            win = copy.get(k)
            if isinstance(win, dict):
                w = dict(win)
                used_pct = max(0, min(100, int(round(float(w.get("used_percent") or 0)))))
                w["used_percent"] = used_pct
                w["remaining_percent"] = max(0, min(100, 100 - used_pct))
                untouched = is_window_untouched(used_pct, w.get("reset_after_seconds"), w.get("window_seconds"))
                w["untouched"] = untouched
                if untouched:
                    w["reset_text"] = "не начато"
                    w["reset_clock"] = ""
                else:
                    w["reset_text"] = format_reset_delta(w.get("reset_at"), w.get("reset_after_seconds"))
                    w["reset_clock"] = format_reset_clock(w.get("reset_at"))
                copy[k] = w
        return copy

    def _build_account_record(
        self,
        key: str,
        name: str,
        data: dict[str, Any],
        is_active: bool,
        saved: bool,
        usage_cache: dict[str, Any],
    ) -> dict[str, Any]:
        info = extract_auth_info(data)
        ukey = self._usage_key(info, name)
        usage = self._refresh_usage_texts(usage_cache.get(ukey))
        plan = info["plan"]
        if not plan and usage and usage.get("plan_type"):
            plan = str(usage["plan_type"]).capitalize()

        # Determine semantic status
        status = "ok"
        if info["local_expired"] or (usage and usage.get("expired")):
            status = "expired"
        elif usage and usage.get("limit_reached"):
            status = "exhausted"
        else:
            w5 = usage.get("window_5h") if usage else None
            w7 = usage.get("window_7d") if usage else None
            max_pct = max(
                int(w5["used_percent"]) if w5 else 0,
                int(w7["used_percent"]) if w7 else 0,
            )
            if max_pct >= 95:
                status = "exhausted"
            elif max_pct >= 75:
                status = "warning"

        return {
            "key": key,
            "name": name,
            "display_name": info["display_name"],
            "email": info["email"],
            "initials": make_initials(name if saved else info["display_name"]),
            "plan": plan,
            "account_id": info["account_id"],
            "account_id_masked": (
                f"{info['account_id'][:6]}…{info['account_id'][-4:]}"
                if len(info["account_id"]) > 12
                else info["account_id"]
            ),
            "avatar_url": self._avatar_data_url(info),
            "last_refresh": info["last_refresh"],
            "is_active": is_active,
            "saved": saved,
            "is_api_key": info["is_api_key"],
            "status": status,
            "usage": usage,
        }

    # ------------------------------------------------------------------
    # Public JS API
    # ------------------------------------------------------------------
    def get_state(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_dirs()
            meta = self._load_meta()
            settings = self._load_settings()
            usage_cache = self._load_usage_cache()
            active_meta_name = meta.get("active") if isinstance(meta.get("active"), str) else None

            live_data: dict[str, Any] | None = None
            live_info: dict[str, Any] | None = None
            live_error: str | None = None
            auth_path = self._auth_path()
            if auth_path.exists():
                try:
                    live_data = load_json(auth_path)
                    live_info = extract_auth_info(live_data)
                except Exception as exc:
                    live_error = str(exc)

            accounts: list[dict[str, Any]] = []
            matched_live = False
            pdir = self._profiles_dir()
            for p in sorted(pdir.glob("*.json")):
                try:
                    data = load_json(p)
                    info = extract_auth_info(data)
                except Exception:
                    continue
                is_active = False
                if live_info and live_info["account_id"] and info["account_id"] == live_info["account_id"]:
                    if active_meta_name == p.stem or not matched_live:
                        is_active = True
                        matched_live = True
                elif active_meta_name == p.stem and live_info is None:
                    is_active = True
                accounts.append(
                    self._build_account_record(
                        f"profile:{p.stem}",
                        p.stem,
                        data,
                        is_active,
                        True,
                        usage_cache,
                    )
                )

            if live_data is not None and live_info is not None and not matched_live:
                accounts.insert(
                    0,
                    self._build_account_record(
                        "live:__current__",
                        live_info["display_name"],
                        live_data,
                        True,
                        False,
                        usage_cache,
                    ),
                )

            accounts.sort(key=lambda a: (0 if a["is_active"] else 1, a["name"].lower()))
            active_key = next((a["key"] for a in accounts if a["is_active"]), None)
            backups_count = len(list(self._backups_dir().glob("*.json")))

            return {
                "accounts": accounts,
                "active_key": active_key,
                "settings": settings,
                "system_is_dark": get_system_is_dark(),
                "codex_home": str(get_codex_home()),
                "profiles_dir": str(self._profiles_dir()),
                "backups_count": backups_count,
                "auth_watching": self._auth_watching,
                "auth_mode": self._auth_mode,
                "live_exists": auth_path.exists(),
                "live_error": live_error,
                "has_codex_cli": bool(find_codex_bin()),
                "compact": self._compact,
            }

    def swap_account(self, key: str) -> dict[str, Any]:
        if not key or not key.startswith("profile:"):
            return {"ok": False, "error": "Выберите сохранённый профиль для переключения."}
        name = key.split(":", 1)[1]
        target_path = self._safe_profile_path(name)
        if target_path is None:
            return {"ok": False, "error": "Некорректное имя профиля."}
        if not target_path.exists():
            return {"ok": False, "error": f"Профиль «{name}» не найден."}

        try:
            auth_path = self._auth_path()
            if auth_path.exists():
                live_data = load_json(auth_path)
                active_name = self._load_meta().get("active") or "prev"
                self._create_backup(live_data, str(active_name))
                self._sync_live_if_enabled(live_data)

            target_data = load_json(target_path)
            atomic_write_json(auth_path, target_data)
            meta = self._load_meta()
            meta["active"] = name
            self._save_meta(meta)
            return {
                "ok": True,
                "message": f"Переключено на «{name}». Перезапустите Codex.",
                "state": self.get_state(),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка переключения: {exc}"}

    def save_current_profile(self, name: str) -> dict[str, Any]:
        clean = (name or "").strip()
        dest = self._safe_profile_path(clean)
        if dest is None:
            return {"ok": False, "error": "Допустимы латиница, цифры, точка, '_' и '-'."}
        auth_path = self._auth_path()
        if not auth_path.exists():
            return {"ok": False, "error": "Файл auth.json не найден."}
        try:
            live_data = load_json(auth_path)
            self._ensure_dirs()
            atomic_write_json(dest, live_data)
            meta = self._load_meta()
            meta["active"] = clean
            self._save_meta(meta)
            return {"ok": True, "message": f"Профиль «{clean}» сохранён.", "state": self.get_state()}
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка сохранения: {exc}"}

    def rename_profile(self, old_name: str, new_name: str) -> dict[str, Any]:
        clean = (new_name or "").strip()
        src = self._safe_profile_path(old_name)
        dst = self._safe_profile_path(clean)
        if dst is None:
            return {"ok": False, "error": "Допустимы латиница, цифры, точка, '_' и '-'."}
        if src is None or not src.exists():
            return {"ok": False, "error": f"Профиль «{old_name}» не найден."}
        if dst.exists() and dst != src:
            return {"ok": False, "error": f"Имя «{clean}» уже занято."}
        try:
            src.rename(dst)
            meta = self._load_meta()
            if meta.get("active") == old_name:
                meta["active"] = clean
                self._save_meta(meta)
            return {"ok": True, "message": f"Переименовано в «{clean}».", "state": self.get_state()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_profile(self, name: str) -> dict[str, Any]:
        target_path = self._safe_profile_path(name)
        if target_path is None:
            return {"ok": False, "error": "Некорректное имя профиля."}
        state = self.get_state()
        target = next((a for a in state["accounts"] if a["saved"] and a["name"] == name), None)
        if not target:
            return {"ok": False, "error": "Профиль не найден."}
        if target["is_active"]:
            return {"ok": False, "error": "Сначала переключитесь на другой аккаунт."}
        try:
            target_path.unlink(missing_ok=True)
            return {"ok": True, "message": f"Профиль «{name}» удалён.", "state": self.get_state()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def add_account(self) -> dict[str, Any]:
        state = self.get_state()
        has_unsaved = any((not a["saved"]) and a["is_active"] for a in state["accounts"])
        saved = [a for a in state["accounts"] if a["saved"]]

        if state["live_exists"] and has_unsaved:
            active_acc = next((a for a in state["accounts"] if a["is_active"]), None)
            suggested = "account"
            if active_acc and active_acc.get("email") and "@" in active_acc["email"]:
                suggested = re.sub(r"[^A-Za-z0-9._-]+", "-", active_acc["email"].split("@")[0]).strip("-") or "account"
            return {"ok": True, "action": "prompt_save", "suggested": suggested}

        # >= 1 account already saved (or no live auth.json): backup/sync & open ChatGPT auth
        if saved and self._auth_path().exists():
            try:
                live_data = load_json(self._auth_path())
                self._create_backup(live_data, str(self._load_meta().get("active") or "pre_add"))
                self._sync_live_if_enabled(live_data)
            except Exception:
                pass

        return self._start_auth(target_name=None)

    def relogin_account(self, name: str) -> dict[str, Any]:
        return self._start_auth(target_name=name)

    def _start_auth(self, target_name: str | None) -> dict[str, Any]:
        auth_path = self._auth_path()
        self._auth_prev_mtime = auth_path.stat().st_mtime_ns if auth_path.exists() else 0
        self._auth_watching = True
        self._auth_target_name = target_name

        codex_bin = find_codex_bin()
        if codex_bin:
            self._auth_mode = "cli"
            cmd = (
                ["cmd", "/c", codex_bin, "login"]
                if sys.platform == "win32" and codex_bin.lower().endswith((".cmd", ".bat"))
                else [codex_bin, "login"]
            )

            def run_cli() -> None:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                try:
                    res = subprocess.run(cmd, creationflags=flags, check=False)
                    if res.returncode != 0:
                        cur_mtime = auth_path.stat().st_mtime_ns if auth_path.exists() else 0
                        if cur_mtime <= self._auth_prev_mtime:
                            self._auth_watching = False
                            self._auth_mode = None
                            self._auth_target_name = None
                except Exception:
                    webbrowser.open(AUTH_URL)

            threading.Thread(target=run_cli, daemon=True).start()
            return {"ok": True, "action": "auth_started", "mode": "cli", "state": self.get_state()}

        self._auth_mode = "browser"
        webbrowser.open(AUTH_URL)
        return {"ok": True, "action": "auth_started", "mode": "browser", "state": self.get_state()}

    def cancel_auth_watch(self) -> dict[str, Any]:
        self._auth_watching = False
        self._auth_mode = None
        self._auth_target_name = None
        return {"ok": True, "state": self.get_state()}

    def poll_auth_update(self) -> dict[str, Any]:
        if not self._auth_watching:
            return {"changed": False, "watching": False}
        auth_path = self._auth_path()
        if not auth_path.exists():
            return {"changed": False, "watching": True}
        try:
            mtime = auth_path.stat().st_mtime_ns
        except Exception:
            return {"changed": False, "watching": True}
        if mtime <= self._auth_prev_mtime:
            return {"changed": False, "watching": True}

        self._auth_watching = False
        self._auth_mode = None
        target = self._auth_target_name
        self._auth_target_name = None

        if target:
            target_path = self._safe_profile_path(target)
            if target_path is not None:
                try:
                    if target_path.exists():
                        self._create_backup(load_json(target_path), f"relogin_{target}")
                    live_data = load_json(auth_path)
                    atomic_write_json(target_path, live_data)
                    meta = self._load_meta()
                    meta["active"] = target
                    self._save_meta(meta)
                    return {
                        "changed": True,
                        "watching": False,
                        "updated_profile": target,
                        "state": self.get_state(),
                    }
                except Exception:
                    pass

        state = self.get_state()
        has_unsaved = any((not a["saved"]) and a["is_active"] for a in state["accounts"])
        return {
            "changed": True,
            "watching": False,
            "prompt_save": has_unsaved,
            "state": state,
        }

    # ------------------------------------------------------------------
    # Real Rate-Limit Usage Fetching (read-only /backend-api/wham/usage)
    # ------------------------------------------------------------------
    def _fetch_single_usage(self, data: dict[str, Any]) -> dict[str, Any]:
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
        access_token = tokens.get("access_token") if isinstance(tokens.get("access_token"), str) else ""
        account_id = str(tokens.get("account_id") or "")
        if not access_token:
            return {
                "ok": False,
                "expired": False,
                "error": "Нет OAuth-токена",
                "fetched_at": int(time.time()),
            }

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "codex-cli",
        }
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id

        req = urllib.request.Request(USAGE_URL, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", "replace")
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    return parse_usage_payload(payload)
                return {"ok": False, "expired": False, "error": "Некорректный ответ", "fetched_at": int(time.time())}
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return {"ok": False, "expired": True, "error": "Токен истёк", "fetched_at": int(time.time())}
            if exc.code == 403:
                snippet = ""
                try:
                    snippet = exc.read(1024).decode("utf-8", "replace").lower()
                except Exception:
                    pass
                is_cf_or_geo = any(
                    w in snippet
                    for w in ("unsupported_country", "country_not_supported", "cloudflare", "just a moment", "attention required")
                )
                if is_cf_or_geo:
                    return {"ok": False, "expired": False, "error": "Доступ ограничен (VPN / 403)", "fetched_at": int(time.time())}
                is_token_err = any(
                    w in snippet for w in ("token_expired", "invalid_token", "unauthorized", "revoked")
                )
                if is_token_err:
                    return {"ok": False, "expired": True, "error": "Токен истёк", "fetched_at": int(time.time())}
                return {"ok": False, "expired": False, "error": "HTTP 403", "fetched_at": int(time.time())}
            return {"ok": False, "expired": False, "error": f"HTTP {exc.code}", "fetched_at": int(time.time())}
        except Exception:
            return {"ok": False, "expired": False, "error": "Не удалось загрузить", "fetched_at": int(time.time())}

    def fetch_limits(self, target_key: str | None = None) -> dict[str, Any]:
        targets: list[tuple[str, dict[str, Any]]] = []
        auth_path = self._auth_path()
        pdir = self._profiles_dir()

        if target_key is None or target_key.startswith("profile:"):
            only_name = target_key.split(":", 1)[1] if target_key else None
            if pdir.exists():
                for p in sorted(pdir.glob("*.json")):
                    if only_name and p.stem != only_name:
                        continue
                    try:
                        data = load_json(p)
                        info = extract_auth_info(data)
                        if not info["is_api_key"]:
                            targets.append((self._usage_key(info, p.stem), data))
                    except Exception:
                        continue

        if auth_path.exists() and (target_key is None or target_key == "live:__current__"):
            try:
                live = load_json(auth_path)
                info = extract_auth_info(live)
                ukey = self._usage_key(info, "current")
                if not info["is_api_key"] and all(k != ukey for k, _ in targets):
                    targets.append((ukey, live))
            except Exception:
                pass

        if not targets:
            return {"ok": True, "updated": 0, "targets_count": 0, "state": self.get_state()}

        cache = self._load_usage_cache()
        updated = 0
        with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
            futs = {pool.submit(self._fetch_single_usage, data): ukey for ukey, data in targets}
            for fut in as_completed(futs):
                ukey = futs[fut]
                try:
                    res = fut.result()
                    if res.get("ok") or res.get("expired"):
                        cache[ukey] = res
                        updated += 1
                    elif ukey not in cache:
                        cache[ukey] = res
                except Exception:
                    pass

        self._save_usage_cache(cache)
        return {"ok": True, "updated": updated, "targets_count": len(targets), "state": self.get_state()}

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    def get_backups(self) -> dict[str, Any]:
        self._ensure_dirs()
        items = []
        for p in sorted(self._backups_dir().glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                st = p.stat()
                data = load_json(p)
                info = extract_auth_info(data)
                items.append(
                    {
                        "filename": p.name,
                        "time": dt.datetime.fromtimestamp(st.st_mtime).strftime("%d.%m.%Y  %H:%M:%S"),
                        "email": info["email"],
                        "display_name": info["display_name"],
                        "plan": info["plan"],
                        "size_kb": round(st.st_size / 1024, 1),
                    }
                )
            except Exception:
                continue
        return {"ok": True, "backups": items}

    def restore_backup(self, filename: str) -> dict[str, Any]:
        safe = Path(filename).name
        src = self._backups_dir() / safe
        if not src.exists():
            return {"ok": False, "error": "Файл бэкапа не найден."}
        try:
            auth_path = self._auth_path()
            if auth_path.exists():
                self._create_backup(load_json(auth_path), "before_restore")
            data = load_json(src)
            atomic_write_json(auth_path, data)
            # Match saved profile if possible
            info = extract_auth_info(data)
            matched_name = None
            if info["account_id"]:
                for p in self._profiles_dir().glob("*.json"):
                    try:
                        if extract_auth_info(load_json(p))["account_id"] == info["account_id"]:
                            matched_name = p.stem
                            break
                    except Exception:
                        continue
            meta = self._load_meta()
            if matched_name:
                meta["active"] = matched_name
            else:
                meta.pop("active", None)
            self._save_meta(meta)
            return {
                "ok": True,
                "message": "Снимок auth.json восстановлен. Перезапустите Codex.",
                "state": self.get_state(),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка восстановления: {exc}"}

    # ------------------------------------------------------------------
    # Settings, Folders & Window Controls
    # ------------------------------------------------------------------
    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        settings = self._load_settings()
        if isinstance(patch, dict):
            if patch.get("theme") in {"dark", "light", "oled", "system"}:
                settings["theme"] = patch["theme"]
            if "auto_sync" in patch:
                settings["auto_sync"] = bool(patch["auto_sync"])
            if "auto_fetch_limits" in patch:
                settings["auto_fetch_limits"] = bool(patch["auto_fetch_limits"])
        self._save_settings(settings)
        eff_dark = settings["theme"] != "light"
        if settings["theme"] == "system":
            eff_dark = get_system_is_dark()
        apply_windows_titlebar_theme(self._window, eff_dark)
        return {"ok": True, "settings": settings, "system_is_dark": get_system_is_dark()}

    def sync_titlebar(self, is_dark: bool) -> None:
        apply_windows_titlebar_theme(self._window, bool(is_dark))

    def open_folder(self, which: str) -> dict[str, Any]:
        self._ensure_dirs()
        target = get_codex_home() if which == "codex" else self._profiles_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(target))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def toggle_compact(self) -> dict[str, Any]:
        self._compact = not self._compact
        if self._window is not None:
            try:
                if self._compact:
                    self._window.resize(356, 470)
                else:
                    self._window.resize(880, 580)
            except Exception:
                pass
        return {"ok": True, "compact": self._compact}

    # ------------------------------------------------------------------
    # VPN & Bypass Diagnostics
    # ------------------------------------------------------------------
    def check_vpn(self) -> dict[str, Any]:
        """Run real connectivity probes to OpenAI/Codex and detect conflicting VPN/bypass processes."""
        probes_spec = [
            ("https://chatgpt.com/cdn-cgi/trace", "chatgpt.com", "Веб-интерфейс, Codex и лимиты"),
            ("https://auth.openai.com", "auth.openai.com", "Авторизация и обновление токенов"),
            ("https://api.openai.com/v1/models", "api.openai.com", "API-шлюз OpenAI"),
        ]

        results_map: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_procs = pool.submit(_list_running_processes)
            f_proxy = pool.submit(_get_system_proxy)
            f_adapters = pool.submit(_detect_vpn_adapters)
            f_probes = {
                pool.submit(_probe_url, url, label, purpose): label
                for url, label, purpose in probes_spec
            }
            for fut, label in f_probes.items():
                try:
                    results_map[label] = fut.result()
                except Exception:
                    results_map[label] = {
                        "label": label,
                        "purpose": "",
                        "reachable": False,
                        "blocked": False,
                        "status_code": None,
                        "latency_ms": None,
                        "error": "Ошибка проверки",
                        "body": "",
                    }
            procs = f_procs.result()
            proxy = f_proxy.result()
            adapters = f_adapters.result()

        # Check active auth.json access to wham/usage (does not expose tokens)
        codex_api_status: dict[str, Any] = {"checked": False, "ok": None, "status_code": None, "note": "Нет активной сессии"}
        auth_path = self._auth_path()
        if auth_path.exists():
            try:
                live = load_json(auth_path)
                info = extract_auth_info(live)
                if info["has_access_token"]:
                    usage_res = self._fetch_single_usage(live)
                    if usage_res.get("ok"):
                        codex_api_status = {"checked": True, "ok": True, "status_code": 200, "note": "Доступ к Codex API подтверждён"}
                    elif usage_res.get("expired"):
                        codex_api_status = {"checked": True, "ok": False, "status_code": 401, "note": "Токен активного аккаунта истёк"}
                    else:
                        codex_api_status = {"checked": True, "ok": False, "status_code": None, "note": usage_res.get("error") or "Не отвечает"}
            except Exception:
                pass

        # Parse exit IP & country code from chatgpt.com/cdn-cgi/trace
        trace = _parse_cf_trace(results_map.get("chatgpt.com", {}).get("body", ""))
        exit_ip = trace.get("ip", "")
        country = trace.get("loc", "")
        warp = trace.get("warp", "")

        # Classify running VPN / proxy / bypass processes (deduplicated by image name)
        seen_names: dict[str, dict[str, Any]] = {}
        for p in procs:
            low = p["lower"]
            if low not in seen_names:
                seen_names[low] = {"name": p["name"], "lower": low, "pids": [p["pid"]]}
            else:
                seen_names[low]["pids"].append(p["pid"])

        bypass_active = []
        vpn_active = []
        for low, entry in seen_names.items():
            if low in DPI_BYPASS_PROCS:
                title, role = DPI_BYPASS_PROCS[low]
                bypass_active.append({"name": entry["name"], "title": title, "role": role, "pids": entry["pids"]})
            elif low in VPN_PROXY_PROCS:
                title, role = VPN_PROXY_PROCS[low]
                vpn_active.append({"name": entry["name"], "title": title, "role": role, "pids": entry["pids"]})

        # Compute genuinely conflicting processes with clear human explanations
        conflicts: list[dict[str, Any]] = []
        has_vpn_layer = bool(adapters) or bool(vpn_active) or bool(proxy["enabled"]) or warp == "on"

        # Case 1: DPI bypass running together with a VPN/proxy adapter
        if has_vpn_layer and bypass_active:
            for b in bypass_active:
                conflicts.append({
                    "name": b["name"],
                    "title": b["title"],
                    "pids": b["pids"],
                    "reason": "DPI-обход работает одновременно с VPN и может ломать маршрутизацию или TLS-рукопожатия.",
                })

        # Case 2: Proxifier or AdGuard interfering with TLS/proxy routing
        for low in ("proxifier.exe", "adguardsvc.exe"):
            if low in seen_names and has_vpn_layer:
                title, _ = VPN_PROXY_PROCS[low]
                conflicts.append({
                    "name": seen_names[low]["name"],
                    "title": title,
                    "pids": seen_names[low]["pids"],
                    "reason": "Перехватывает системные сокеты и может конфликтовать с TUN-адаптером или сертификатами VPN.",
                })

        # Case 3: Multiple distinct VPN/TUN clients active at the same time
        multi_vpn_names = {
            "amneziawg.exe", "amneziavpn.exe", "wireguard.exe", "openvpn.exe",
            "warp-svc.exe", "protonvpn.exe", "nordvpn.exe", "mullvad-vpn.exe",
            "outline.exe", "hiddify.exe", "hiddifynext.exe", "happ.exe",
            "clash-verge.exe", "flclash.exe", "nekobox.exe", "nekoray.exe", "v2rayn.exe",
        }
        vpn_families = {v["name"].lower() for v in vpn_active if v["name"].lower() in multi_vpn_names}
        if len(vpn_families) >= 2:
            for v in vpn_active:
                if v["name"].lower() in vpn_families:
                    conflicts.append({
                        "name": v["name"],
                        "title": v["title"],
                        "pids": v["pids"],
                        "reason": "Запущено несколько VPN/прокси-клиентов одновременно — они делят таблицу маршрутов и DNS.",
                    })

        # Deduplicate conflicts by process name
        uniq_conflicts = []
        seen_c = set()
        for c in conflicts:
            k = c["name"].lower()
            if k not in seen_c:
                seen_c.add(k)
                uniq_conflicts.append(c)

        # Strip raw body before sending to JS
        endpoints = []
        for _, label, _ in probes_spec:
            r = dict(results_map[label])
            r.pop("body", None)
            endpoints.append(r)

        ok_count = sum(1 for e in endpoints if e["reachable"])
        any_geo_blocked = any(e.get("blocked") for e in endpoints)
        chatgpt_ok = results_map.get("chatgpt.com", {}).get("reachable", False)
        avg_latency = None
        lats = [e["latency_ms"] for e in endpoints if e["reachable"] and isinstance(e.get("latency_ms"), int)]
        if lats:
            avg_latency = int(round(sum(lats) / len(lats)))

        # Build honest human verdict
        if any_geo_blocked:
            status = "err"
            title = "Регион заблокирован OpenAI"
            detail = (
                f"Соединение проходит, но сервер отклоняет доступ для региона {country or '??'}. "
                "Переключите локацию VPN на поддерживаемую страну (например, NL, DE, US)."
            )
        elif ok_count == len(endpoints) and (codex_api_status["ok"] is not False or codex_api_status["status_code"] == 401):
            status = "ok"
            if adapters or vpn_active or warp == "on":
                title = "VPN работает — доступ к Codex открыт"
                detail = (
                    f"Все ключевые узлы OpenAI отвечают ({avg_latency or '—'} мс). "
                    + (f"Выход: {country}. " if country else "")
                    + ("Внимание: рядом запущены конфликтующие процессы." if uniq_conflicts else "Можно спокойно работать.")
                )
            elif bypass_active or proxy["enabled"]:
                title = "Обход работает — Codex доступен"
                detail = (
                    f"VPN-адаптер не обнаружен, но запросы к OpenAI проходят через обход или прокси ({avg_latency or '—'} мс)."
                )
            else:
                title = "Прямой доступ к OpenAI открыт"
                detail = f"Все узлы отвечают ({avg_latency or '—'} мс) без активного VPN-адаптера."
        elif ok_count > 0:
            status = "warn"
            if uniq_conflicts:
                title = "Частичный доступ — есть конфликтующие процессы"
                detail = (
                    "Часть узлов OpenAI недоступна. Попробуйте закрыть процессы из списка ниже и повторите проверку."
                )
            else:
                missing = ", ".join(e["label"] for e in endpoints if not e["reachable"])
                title = "Частичный доступ к Codex"
                detail = f"Отвечают {ok_count} из {len(endpoints)} узлов. Проблема с: {missing}."
        else:
            status = "err"
            if uniq_conflicts:
                title = "Нет доступа к Codex — мешают другие процессы"
                detail = (
                    "Узлы OpenAI не отвечают. Закройте конфликтующие программы ниже, затем переподключите VPN и проверьте снова."
                )
            elif has_vpn_layer:
                title = "VPN включён, но доступа к Codex нет"
                detail = (
                    "Проверьте, что VPN-клиент реально подключён к серверу, включён режим TUN или системный прокси, "
                    "и попробуйте сменить локацию или сбросить DNS."
                )
            else:
                title = "Нет доступа к Codex"
                detail = (
                    "Узлы OpenAI заблокированы или нет интернета. Включите VPN или обход блокировок (zapret / прокси) "
                    "и повторите проверку."
                )

        # Quick recommendations list so the tab is genuinely informative without clutter
        tips = []
        if uniq_conflicts:
            tips.append("Оставьте только один способ обхода: либо VPN (TUN/прокси), либо DPI-обход.")
        if any_geo_blocked or (not chatgpt_ok and has_vpn_layer):
            tips.append("Попробуйте сменить сервер VPN (NL, DE, FI, UK, US) и нажать «Сбросить DNS».")
        if not has_vpn_layer and ok_count < len(endpoints):
            tips.append("Убедитесь, что в прокси-клиенте включён «Системный прокси» или «TUN-режим».")
        if not tips:
            tips.append("После смены сервера или перезапуска VPN перезапустите открытую сессию Codex CLI.")

        return {
            "ok": True,
            "checked_at": dt.datetime.now().strftime("%H:%M:%S"),
            "status": status,  # ok | warn | err
            "title": title,
            "detail": detail,
            "exit_ip": exit_ip,
            "country": country,
            "warp": warp,
            "avg_latency_ms": avg_latency,
            "endpoints": endpoints,
            "codex_api": codex_api_status,
            "adapters": adapters,
            "proxy": proxy,
            "bypass_active": bypass_active,
            "vpn_active": vpn_active,
            "conflicts": uniq_conflicts,
            "tips": tips,
        }

    def kill_process(self, proc_name: str) -> dict[str, Any]:
        """Safely terminate a user-approved conflicting process by exact image name."""
        safe_name = os.path.basename((proc_name or "").strip())
        if not safe_name or not re.match(r"^[A-Za-z0-9._ -]+\.exe$", safe_name):
            return {"ok": False, "error": "Некорректное имя процесса."}
        low = safe_name.lower()
        if low not in DPI_BYPASS_PROCS and low not in VPN_PROXY_PROCS:
            return {"ok": False, "error": "Разрешено завершать только известные сетевые/VPN процессы."}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                ["taskkill", "/F", "/IM", safe_name],
                creationflags=flags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
            )
            if res.returncode == 0:
                return {"ok": True, "message": f"Процесс {safe_name} завершён."}
            return {"ok": False, "error": f"Не удалось завершить {safe_name} (возможно, нужны права администратора)."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def flush_dns(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Доступно только в Windows."}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(["ipconfig", "/flushdns"], creationflags=flags, capture_output=True, timeout=6)
            if res.returncode == 0:
                return {"ok": True, "message": "Кэш DNS успешно очищен."}
            return {"ok": False, "error": "Не удалось очистить DNS."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_system_network(self, target: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "Доступно только в Windows."}
        try:
            if target == "proxy":
                os.startfile("ms-settings:network-proxy")
            elif target == "adapters":
                os.startfile("ncpa.cpl")
            else:
                return {"ok": False, "error": "Неизвестная цель."}
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
