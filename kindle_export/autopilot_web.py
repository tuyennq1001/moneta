from __future__ import annotations

import base64
import json
import random
import re
import tarfile
import threading
import time
import uuid
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .capture_mac import PageIngestTracker
from .config import DATA_DIR
from .models import DirectionType, utc_now_iso
from .storage import (
    BookWorkspace,
    analyze_page_image,
    atomic_write_json,
    save_cover_image,
)

ProgressCallback = Callable[[dict[str, Any]], None]

CHROME_PROFILE_DIR = DATA_DIR / "chrome_profile"
KINDLE_LIBRARY_CACHE = DATA_DIR / "kindle_library.json"
CAPTURE_ACTIVITY_PATH = DATA_DIR / "capture_activity.json"

_activity_lock = threading.Lock()


class AmazonAuthExpiredError(RuntimeError):
    """Raised when Kindle redirects to an Amazon sign-in or verification page."""


class BrowserProfileSessionManager:
    """Own the shared Kindle Chrome profile and expose its cancellable session."""

    def __init__(self) -> None:
        self._profile_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._session: dict[str, Any] | None = None
        self._stop_event: threading.Event | None = None

    def acquire(
        self,
        owner: dict[str, Any],
        stop_event: threading.Event | None = None,
    ) -> tuple[str, threading.Event]:
        with self._state_lock:
            if not self._profile_lock.acquire(blocking=False):
                current = self._session or {}
                current_owner = current.get("owner") or {}
                label = str(current_owner.get("label") or "tác vụ Kindle khác")
                raise RuntimeError(
                    f"Trình duyệt Kindle đang được dùng bởi {label}. "
                    "Hãy đợi tác vụ đó xong hoặc bấm ‘Dừng phiên Kindle’."
                )
            token = uuid.uuid4().hex
            active_stop_event = stop_event or threading.Event()
            self._stop_event = active_stop_event
            self._session = {
                "token": token,
                "owner": dict(owner),
                "started_at": datetime.now().astimezone().isoformat(),
                "stop_requested": active_stop_event.is_set(),
            }
            return token, active_stop_event

    def release(self, token: str) -> None:
        with self._state_lock:
            if not self._session or self._session.get("token") != token:
                return
            self._session = None
            self._stop_event = None
            self._profile_lock.release()

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            session = self._session
            if not session:
                return {"active": False, "owner": None, "stop_requested": False}
            return {
                "active": True,
                "owner": dict(session.get("owner") or {}),
                "started_at": session.get("started_at", ""),
                "stop_requested": bool(
                    session.get("stop_requested")
                    or (self._stop_event and self._stop_event.is_set())
                ),
            }

    def request_stop(self) -> dict[str, Any]:
        with self._state_lock:
            if not self._session or not self._stop_event:
                return {"stopping": False, "owner": None}
            self._stop_event.set()
            self._session["stop_requested"] = True
            return {
                "stopping": True,
                "owner": dict(self._session.get("owner") or {}),
            }


_browser_sessions = BrowserProfileSessionManager()


def get_browser_session_status() -> dict[str, Any]:
    return _browser_sessions.status()


def request_browser_session_stop() -> dict[str, Any]:
    return _browser_sessions.request_stop()


def _acquire_browser_lock(
    operation: str,
    label: str,
    book_id: str = "",
    asin: str = "",
    job_id: str = "",
    stop_event: threading.Event | None = None,
) -> tuple[str, threading.Event]:
    return _browser_sessions.acquire(
        {
            "operation": operation,
            "label": label,
            "book_id": book_id,
            "asin": asin,
            "job_id": job_id,
        },
        stop_event,
    )


def _release_browser_lock(token: str) -> None:
    _browser_sessions.release(token)


def get_today_capture_stats() -> dict[str, Any]:
    today = datetime.now().strftime("%Y-%m-%d")
    with _activity_lock:
        if not CAPTURE_ACTIVITY_PATH.is_file():
            return {"date": today, "count": 0, "asins": []}
        try:
            raw = json.loads(CAPTURE_ACTIVITY_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {"date": today, "count": 0, "asins": []}
        if not isinstance(raw, dict) or raw.get("date") != today:
            return {"date": today, "count": 0, "asins": []}
        asins = [str(a).strip().upper() for a in (raw.get("asins") or []) if str(a).strip()]
        return {"date": today, "count": len(asins), "asins": asins}


def record_book_capture_today(asin: str) -> dict[str, Any]:
    today = datetime.now().strftime("%Y-%m-%d")
    norm_asin = (asin or "").strip().upper()
    with _activity_lock:
        asins: list[str] = []
        if CAPTURE_ACTIVITY_PATH.is_file():
            try:
                raw = json.loads(CAPTURE_ACTIVITY_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("date") == today:
                    asins = [
                        str(a).strip().upper()
                        for a in (raw.get("asins") or [])
                        if str(a).strip()
                    ]
            except Exception:
                asins = []
        if ASIN_RE.fullmatch(norm_asin) and norm_asin not in asins:
            asins.append(norm_asin)
        payload = {"date": today, "asins": asins}
        atomic_write_json(CAPTURE_ACTIVITY_PATH, payload)
        return {"date": today, "count": len(asins), "asins": asins}


def compute_page_turn_pause_ms(
    speed_profile: str,
    pages_since_break: int,
    next_break_threshold: int,
    rng: Any = random,
) -> tuple[int, bool, int]:
    """Return (pause_ms, is_micro_break, next_threshold) mimicking human reading cadence."""
    profile = (speed_profile or "safe").strip().lower()
    if profile == "fast":
        sec = rng.uniform(0.7, 1.2)
        return (int(sec * 1000), False, next_break_threshold)

    if profile == "balanced":
        if pages_since_break >= next_break_threshold:
            sec = rng.uniform(5.0, 9.0)
            return (int(sec * 1000), True, rng.randint(35, 50))
        r = rng.random()
        if r < 0.25:
            sec = rng.uniform(1.3, 1.7)
        elif r < 0.80:
            sec = rng.uniform(1.7, 2.3)
        else:
            sec = rng.uniform(2.3, 2.9)
        return (int(sec * 1000), False, next_break_threshold)

    # Default "safe": human-like variable reading cadence + periodic micro-breaks
    if pages_since_break >= next_break_threshold:
        sec = rng.uniform(8.0, 15.0)
        return (int(sec * 1000), True, rng.randint(25, 40))
    r = rng.random()
    if r < 0.20:
        sec = rng.uniform(1.9, 2.5)
    elif r < 0.75:
        sec = rng.uniform(2.5, 3.8)
    else:
        sec = rng.uniform(3.8, 4.8)
    return (int(sec * 1000), False, next_break_threshold)


def _interruptible_wait(page, total_ms: int, stop_event: threading.Event | None) -> None:
    remaining = max(0, int(total_ms))
    while remaining > 0:
        if stop_event and stop_event.is_set():
            return
        slice_ms = min(250, remaining)
        page.wait_for_timeout(slice_ms)
        remaining -= slice_ms


def _interruptible_sleep(total_seconds: float, stop_event: threading.Event) -> None:
    deadline = time.monotonic() + max(0.0, total_seconds)
    while not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop_event.wait(min(0.25, remaining))


def _read_kindle_alert_text(page) -> tuple[str, int]:
    try:
        alert = page.locator("ion-alert").first
        if alert.count() == 0 or not alert.is_visible():
            return "", 0
        text = " ".join((alert.inner_text(timeout=1000) or "").split())
        btn_count = alert.locator("button").count()
        return text, btn_count
    except Exception:
        return "", 0


def _wait_for_selector_interruptibly(
    page,
    selector: str,
    timeout_ms: int,
    stop_event: threading.Event,
    *,
    is_sample: bool = False,
    expected_asin: str = "",
) -> bool:
    deadline = time.monotonic() + max(0, timeout_ms) / 1000
    last_alert_text = ""
    while not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            page.wait_for_selector(selector, timeout=max(1, min(500, int(remaining * 1000))))
            return True
        except Exception as exc:
            if stop_event.is_set():
                return False
            if type(exc).__name__ != "TimeoutError":
                raise
            if _is_auth_redirect(getattr(page, "url", "")):
                raise AmazonAuthExpiredError(
                    "Phiên đăng nhập Amazon đã hết hạn hoặc chưa đăng nhập. "
                    "Hãy bấm '🔑 Đăng nhập Amazon' trước."
                ) from exc
            alert_text, btn_count = _read_kindle_alert_text(page)
            if alert_text:
                last_alert_text = alert_text
                if btn_count >= 2:
                    try:
                        page.locator("ion-alert button").first.click(timeout=1500)
                    except Exception:
                        pass
    if stop_event.is_set():
        return False
    timeout_sec = timeout_ms // 1000
    if is_sample:
        detail = f" ({last_alert_text})" if last_alert_text else ""
        raise RuntimeError(
            f"Không thấy nội dung Kindle sau {timeout_sec} giây. "
            "Sách này được Amazon đánh dấu là bản đọc thử (EBOOK_SAMPLE) — "
            f"hãy kiểm tra xem bạn đã mua bản đầy đủ trên Amazon chưa{detail}."
        )
    if last_alert_text:
        raise RuntimeError(
            f"Không thấy nội dung Kindle sau {timeout_sec} giây (Kindle báo: {last_alert_text})."
        )
    current_url = str(getattr(page, "url", "") or "")
    if expected_asin and "read.amazon." in current_url and expected_asin.upper() not in current_url.upper():
        raise RuntimeError(
            f"Không thấy nội dung Kindle sau {timeout_sec} giây "
            f"(Kindle đã chuyển hướng khỏi sách về {current_url})."
        )
    raise RuntimeError(f"Không thấy nội dung Kindle sau {timeout_sec} giây.")

DOMAIN_MAP = {
    "amazon.co.jp": "read.amazon.co.jp",
    "www.amazon.co.jp": "read.amazon.co.jp",
    "amazon.com": "read.amazon.com",
    "www.amazon.com": "read.amazon.com",
    "amazon.co.uk": "read.amazon.co.uk",
    "www.amazon.co.uk": "read.amazon.co.uk",
    "amazon.de": "read.amazon.de",
    "www.amazon.de": "read.amazon.de",
    "amazon.fr": "read.amazon.fr",
    "www.amazon.fr": "read.amazon.fr",
}

ASIN_RE = re.compile(r"^[A-Za-z0-9]{10}$")
URL_ASIN_RE = re.compile(r"(?:/dp/|/gp/product/|/gp/aw/d/)([A-Za-z0-9]{10})(?:[/?#]|$)")
CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

BLOCKED_URL_PATTERNS = (
    re.compile(r"unagi-\w+\.amazon\.", re.IGNORECASE),
    re.compile(r"/showads", re.IGNORECASE),
    re.compile(r"remote-weblab-triggers", re.IGNORECASE),
)

INIT_BLOB_HOOK_JS = """
(() => {
  if (window.__kindleBlobHooked) return;
  window.__kindleBlobHooked = true;
  const origCreateObjectURL = URL.createObjectURL.bind(URL);
  URL.createObjectURL = function (blob) {
    const url = origCreateObjectURL(blob);
    try {
      if (blob && typeof blob.arrayBuffer === "function") {
        (async () => {
          try {
            const buf = await blob.arrayBuffer();
            const bytes = new Uint8Array(buf);
            let binary = "";
            const chunkSize = 0x8000;
            for (let i = 0; i < bytes.length; i += chunkSize) {
              binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
            }
            const b64 = btoa(binary);
            if (typeof window.pyCaptureBlob === "function") {
              window.pyCaptureBlob(url, b64);
            }
          } catch (_) {}
        })();
      }
    } catch (_) {}
    return url;
  };
})();
"""


def _get_sync_playwright():
    try:
        from patchright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright
        return sync_playwright


def parse_kindle_target(
    raw_input: str, default_domain: str = "read.amazon.co.jp"
) -> tuple[str, str]:
    text = (raw_input or "").strip()
    if not text:
        raise ValueError("Không nhận diện được mã ASIN hoặc đường link Kindle hợp lệ.")

    if ASIN_RE.fullmatch(text):
        dom = (default_domain or "read.amazon.co.jp").strip().lower()
        if dom in DOMAIN_MAP:
            dom = DOMAIN_MAP[dom]
        return dom, text.upper()

    if not re.match(r"^https?://", text, re.IGNORECASE) and (
        "amazon." in text.lower() or "asin=" in text.lower()
    ):
        text = f"https://{text}"

    parsed = urlparse(text)
    host = (parsed.netloc or "").lower().split(":")[0]
    if not host:
        raise ValueError("Không nhận diện được mã ASIN hoặc đường link Kindle hợp lệ.")

    if host.startswith("read.amazon."):
        reader_domain = host
    elif host in DOMAIN_MAP:
        reader_domain = DOMAIN_MAP[host]
    elif "amazon." in host:
        reader_domain = default_domain
    else:
        raise ValueError("Không nhận diện được mã ASIN hoặc đường link Kindle hợp lệ.")

    qs = parse_qs(parsed.query)
    if "asin" in qs and qs["asin"]:
        cand = qs["asin"][0].strip()
        if ASIN_RE.fullmatch(cand):
            return reader_domain, cand.upper()

    m = URL_ASIN_RE.search(parsed.path)
    if m:
        return reader_domain, m.group(1).upper()

    raise ValueError("Không nhận diện được mã ASIN hoặc đường link Kindle hợp lệ.")


def normalize_kindle_authors(raw_authors: list[str] | None) -> str:
    if not raw_authors:
        return "Unknown"

    names: list[str] = []
    seen: set[str] = set()
    for entry in raw_authors:
        if not entry:
            continue
        for part in str(entry).split(":"):
            p = part.strip()
            if not p:
                continue
            if "," in p:
                segments = [s.strip() for s in p.split(",") if s.strip()]
                if CJK_CHAR_RE.search(p):
                    formatted = "".join(segments)
                else:
                    formatted = " ".join(reversed(segments))
            else:
                formatted = p
            if formatted and formatted not in seen:
                seen.add(formatted)
                names.append(formatted)

    return ", ".join(names) if names else "Unknown"


def _cached_library_entry(asin: str, domain: str) -> dict[str, Any] | None:
    if not KINDLE_LIBRARY_CACHE.is_file():
        return None
    try:
        data = json.loads(KINDLE_LIBRARY_CACHE.read_text(encoding="utf-8"))
        if str(data.get("domain") or "") != domain:
            return None
        for book in data.get("books", []):
            if isinstance(book, dict) and str(book.get("asin") or "").upper() == asin.upper():
                return apply_library_book_flags(book)
    except Exception:
        pass
    return None


def _build_reader_url(domain: str, asin: str, is_sample: bool = False) -> str:
    base = f"https://{domain}/?asin={asin}"
    return f"{base}&isSample=true" if is_sample else base


def _cached_library_cover_url(asin: str, domain: str) -> str:
    book = _cached_library_entry(asin, domain)
    if not book:
        return ""
    url = str(book.get("cover_url") or "").strip()
    host = urlparse(url).hostname or ""
    is_amazon_image_host = (
        host == "amazon.com"
        or host.endswith(".amazon.com")
        or host == "media-amazon.com"
        or host.endswith(".media-amazon.com")
    )
    return url if url.startswith("https://") and is_amazon_image_host else ""


def extract_render_tar_metadata(tar_bytes: bytes) -> dict[str, Any]:
    result: dict[str, Any] = {
        "title": "",
        "author": "",
        "lang": "",
        "first_position": None,
        "last_position": None,
        "toc": [],
        "has_location_map": False,
    }
    if not tar_bytes:
        return result

    with tarfile.open(fileobj=BytesIO(tar_bytes), mode="r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            fname = Path(member.name).name
            if fname not in ("metadata.json", "toc.json", "location_map.json"):
                continue
            fobj = tf.extractfile(member)
            if fobj is None:
                continue
            try:
                data = json.loads(fobj.read().decode("utf-8"))
            except Exception:
                continue

            if fname == "metadata.json" and isinstance(data, dict):
                result["title"] = str(data.get("bookTitle") or data.get("title") or "").strip()
                raw_authors = data.get("authors") or data.get("authorList") or []
                if isinstance(raw_authors, str):
                    raw_authors = [raw_authors]
                if raw_authors:
                    result["author"] = normalize_kindle_authors(raw_authors)
                result["lang"] = str(data.get("lang") or data.get("language") or "").strip().lower()
                result["first_position"] = data.get("firstPositionId")
                result["last_position"] = data.get("lastPositionId")
            elif fname == "toc.json" and isinstance(data, list):
                result["toc"] = data
            elif fname == "location_map.json" and isinstance(data, dict):
                result["has_location_map"] = True

    return result


def _is_auth_redirect(url_str: str) -> bool:
    u = (url_str or "").strip().lower()
    if not u:
        return False
    if any(p in u for p in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/register")):
        return True
    parsed = urlparse(u)
    host = (parsed.netloc or "").split(":")[0]
    path = (parsed.path or "").rstrip("/")
    return "read.amazon." in host and path in ("/landing", "/signin", "/login")


def apply_library_book_flags(entry: dict[str, Any]) -> dict[str, Any]:
    origin_type = str(entry.get("origin_type") or entry.get("originType") or "").strip().upper()
    resource_type = str(entry.get("resource_type") or entry.get("resourceType") or "").strip().upper()
    is_sample = (
        bool(entry.get("is_sample"))
        or "SAMPLE" in origin_type
        or "SAMPLE" in resource_type
    )
    is_personal_doc = (
        bool(entry.get("is_personal_doc"))
        or "PERSONAL" in origin_type
        or "PDOC" in origin_type
        or "PERSONAL" in resource_type
        or "PDOC" in resource_type
    )
    return {
        **entry,
        "origin_type": origin_type,
        "resource_type": resource_type,
        "is_sample": is_sample,
        "is_personal_doc": is_personal_doc,
    }


def _normalize_library_entry(raw: dict[str, Any], domain: str) -> dict[str, Any] | None:
    asin = str(raw.get("asin") or "").strip().upper()
    if not ASIN_RE.fullmatch(asin):
        return None
    title = str(raw.get("title") or "").strip() or asin
    raw_authors = raw.get("authors")
    if isinstance(raw_authors, list):
        author = normalize_kindle_authors([str(a) for a in raw_authors if a])
        if author == "Unknown":
            author = ""
    elif isinstance(raw_authors, str) and raw_authors.strip():
        author = normalize_kindle_authors([raw_authors.strip()])
        if author == "Unknown":
            author = ""
    else:
        author = str(raw.get("author") or "").strip()

    cover_url = str(raw.get("cover_url") or raw.get("productUrl") or "").strip()
    if cover_url and not cover_url.startswith("https://"):
        cover_url = ""

    flagged = apply_library_book_flags(raw)
    origin_type = flagged["origin_type"]
    is_comic = bool(raw.get("is_comic") or raw.get("mangaOrComicAsin")) or origin_type == "COMICS"

    return {
        "asin": asin,
        "title": title,
        "author": author,
        "cover_url": cover_url,
        "domain": domain,
        "origin_type": origin_type,
        "resource_type": flagged["resource_type"],
        "is_sample": flagged["is_sample"],
        "is_personal_doc": flagged["is_personal_doc"],
        "is_comic": is_comic,
    }


def _fetch_library_via_api(
    page,
    domain: str,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    if not hasattr(page, "evaluate"):
        return []

    books: list[dict[str, Any]] = []
    seen_asins: set[str] = set()
    seen_tokens: set[str] = set()
    token = ""

    for _ in range(60):
        if stop_event and stop_event.is_set():
            break
        try:
            payload = page.evaluate(
                """async (paginationToken) => {
                  const params = new URLSearchParams({
                    sortType: 'recency',
                    querySize: '50'
                  });
                  if (paginationToken) {
                    params.set('paginationToken', paginationToken);
                  }
                  const resp = await fetch('/kindle-library/search?' + params.toString(), {
                    credentials: 'include',
                    headers: { 'Accept': 'application/json' }
                  });
                  const respUrl = String(resp.url || '');
                  const pageUrl = String(location.href || '');
                  if (resp.status === 401 || resp.status === 403) {
                    return { ok: false, authExpired: true, status: resp.status, url: respUrl || pageUrl };
                  }
                  if (!resp.ok) {
                    return { ok: false, status: resp.status, url: respUrl };
                  }
                  let data;
                  try {
                    data = await resp.json();
                  } catch (_) {
                    return { ok: false, authExpired: true, status: resp.status, url: respUrl || pageUrl };
                  }
                  return {
                    ok: true,
                    itemsList: Array.isArray(data?.itemsList) ? data.itemsList : [],
                    paginationToken: data?.paginationToken || ''
                  };
                }""",
                token,
            )
        except Exception:
            break

        if not isinstance(payload, dict) or not payload.get("ok"):
            if isinstance(payload, dict) and (
                payload.get("authExpired") or _is_auth_redirect(str(payload.get("url") or ""))
            ):
                raise AmazonAuthExpiredError(
                    "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
                )
            break

        raw_items = payload.get("itemsList") or []
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            entry = _normalize_library_entry(raw, domain)
            if entry and entry["asin"] not in seen_asins:
                seen_asins.add(entry["asin"])
                books.append(entry)

        if progress_cb and books:
            progress_cb(
                {
                    "phase": "library",
                    "message": f"Đang tải tủ sách Kindle… ({len(books)} cuốn)",
                }
            )

        next_token = str(payload.get("paginationToken") or "").strip()
        if not next_token or next_token in seen_tokens:
            break
        seen_tokens.add(next_token)
        token = next_token

    return books


def _scrape_library_via_dom(
    page,
    domain: str,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    if not hasattr(page, "evaluate"):
        return []

    _interruptible_wait(page, 1500, stop_event)
    prev_height = -1
    prev_count = -1
    stable_rounds = 0

    for _ in range(30):
        if stop_event and stop_event.is_set():
            break
        try:
            metrics = page.evaluate(
                """() => {
                  window.scrollBy(0, 1100);
                  const count = document.querySelectorAll('[data-asin], a[href*="asin="], li[id^="library-item-"]').length;
                  return {
                    height: document.body ? document.body.scrollHeight : 0,
                    count
                  };
                }"""
            )
        except Exception:
            break
        height = int(metrics.get("height", 0)) if isinstance(metrics, dict) else 0
        count = int(metrics.get("count", 0)) if isinstance(metrics, dict) else 0
        if height == prev_height and count == prev_count:
            stable_rounds += 1
            if stable_rounds >= 2:
                break
        else:
            stable_rounds = 0
        prev_height = height
        prev_count = count
        _interruptible_wait(page, 600, stop_event)

    if stop_event and stop_event.is_set():
        return []

    raw_items = page.evaluate(
        """() => {
          const items = [];
          const seen = new Set();
          const candidates = document.querySelectorAll('[data-asin], a[href*="asin="], li[id^="library-item-"]');
          for (const el of candidates) {
            let asin = el.getAttribute('data-asin') || '';
            if (!asin && el.getAttribute('href')) {
              try {
                const u = new URL(el.getAttribute('href'), location.origin);
                asin = u.searchParams.get('asin') || '';
              } catch (_) {}
            }
            if (!asin && el.id && el.id.startsWith('library-item-')) {
              asin = el.id.replace('library-item-', '');
            }
            asin = (asin || '').trim().toUpperCase();
            if (!/^[A-Z0-9]{10}$/.test(asin) || seen.has(asin)) continue;
            seen.add(asin);

            const titleEl = el.querySelector('[id^="title-"], [class*="title"], h2, h3, p');
            const authorEl = el.querySelector('[id^="author-"], [class*="author"]');
            const imgEl = el.querySelector('img');
            const badgeText = (el.textContent || '').toLowerCase();
            const is_sample = /\\bsample\\b|サンプル/.test(badgeText);
            const is_personal_doc = /\\bpersonal\\b|ドキュメント/.test(badgeText);
            const title = (titleEl?.textContent || el.getAttribute('aria-label') || asin).trim();
            const author = (authorEl?.textContent || '').trim();
            const cover_url = imgEl?.src || '';
            items.push({ asin, title, author, cover_url, is_sample, is_personal_doc });
          }
          return items;
        }"""
    )

    books: list[dict[str, Any]] = []
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        entry = _normalize_library_entry(it, domain)
        if entry:
            books.append(entry)
    if progress_cb and books:
        progress_cb({"phase": "library", "message": f"Đã quét {len(books)} sách trên kệ Kindle."})
    return books


def _extract_kindle_library_from_page(
    page,
    domain: str,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    if _is_auth_redirect(getattr(page, "url", "")):
        raise AmazonAuthExpiredError(
            "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
        )

    books = _fetch_library_via_api(page, domain, stop_event=stop_event, progress_cb=progress_cb)
    if not books and not (stop_event and stop_event.is_set()):
        if _is_auth_redirect(getattr(page, "url", "")):
            raise AmazonAuthExpiredError(
                "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
            )
        books = _scrape_library_via_dom(page, domain, stop_event=stop_event, progress_cb=progress_cb)

    if stop_event and stop_event.is_set():
        raise RuntimeError("Đã dừng đồng bộ thư viện Kindle.")

    if not books and _is_auth_redirect(getattr(page, "url", "")):
        raise AmazonAuthExpiredError(
            "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
        )

    atomic_write_json(
        KINDLE_LIBRARY_CACHE,
        {
            "domain": domain,
            "synced_at": utc_now_iso(),
            "books": books,
        },
    )
    return books


def open_amazon_login(
    domain: str = "read.amazon.co.jp",
    timeout_sec: int = 300,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    job_id: str = "",
) -> dict[str, Any]:
    stopped = {"authenticated": False, "stopped": True, "domain": domain}
    if stop_event and stop_event.is_set():
        return stopped
    session_token, active_stop_event = _acquire_browser_lock(
        operation="amazon_login",
        label="Đăng nhập Amazon",
        book_id="__amazon_auth__",
        job_id=job_id,
        stop_event=stop_event,
    )
    try:
        if active_stop_event.is_set():
            return {"authenticated": False, "stopped": True, "domain": domain}
        CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        sync_playwright = _get_sync_playwright()
        target_url = f"https://{domain}/kindle-library"

        if progress_cb:
            progress_cb(
                {
                    "phase": "login",
                    "message": f"Đang mở Chrome tới {target_url}. Hãy tự đăng nhập Amazon trên cửa sổ vừa mở...",
                }
            )

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(CHROME_PROFILE_DIR),
                channel="chrome",
                headless=False,
                viewport={"width": 1280, "height": 840},
                ignore_default_args=["--enable-automation"],
                args=[
                    "--hide-crash-restore-bubble",
                    "--disable-features=PasswordAutosave,MacAppCodeSignClone",
                ],
            )
            page = None
            try:
                if active_stop_event.is_set():
                    return stopped
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)

                deadline = time.monotonic() + timeout_sec
                while time.monotonic() < deadline:
                    if active_stop_event.is_set():
                        return stopped

                    try:
                        if page.is_closed():
                            return stopped
                        cur_url = page.url or ""
                    except Exception:
                        return stopped
                    parsed = urlparse(cur_url)
                    if (
                        "read.amazon." in parsed.netloc.lower()
                        and "/kindle-library" in parsed.path.lower()
                        and not _is_auth_redirect(cur_url)
                    ):
                        # Give Chrome time to save cookies while processing browser events.
                        _interruptible_wait(page, 2000, active_stop_event)
                        if active_stop_event.is_set() or page.is_closed():
                            return stopped
                        library_synced = False
                        library_count = 0
                        if hasattr(page, "evaluate"):
                            if progress_cb:
                                progress_cb(
                                    {
                                        "phase": "library",
                                        "message": "Đăng nhập thành công! Đang tự động lấy toàn bộ tủ sách Amazon…",
                                    }
                                )
                            try:
                                synced_books = _extract_kindle_library_from_page(
                                    page,
                                    domain,
                                    stop_event=active_stop_event,
                                    progress_cb=progress_cb,
                                )
                                library_synced = True
                                library_count = len(synced_books)
                            except Exception:
                                if active_stop_event.is_set() or page.is_closed():
                                    return stopped
                                library_synced = False
                        if progress_cb:
                            progress_cb(
                                {
                                    "phase": "login",
                                    "message": (
                                        f"Đã lưu phiên đăng nhập Amazon ({domain}) và đồng bộ {library_count} sách!"
                                        if library_synced
                                        else f"Đã lưu phiên đăng nhập Amazon ({domain}) thành công!"
                                    ),
                                }
                            )
                        return {
                            "authenticated": True,
                            "domain": domain,
                            "library_synced": library_synced,
                            "library_count": library_count,
                        }

                    # The sync API dispatches events during browser calls. The URL and
                    # closed flag stay stale if this thread only calls time.sleep().
                    page.wait_for_timeout(250)

                raise RuntimeError("Hết thời gian chờ đăng nhập Amazon (timeout).")
            except Exception:
                if active_stop_event.is_set() or (page and page.is_closed()):
                    return stopped
                raise
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _release_browser_lock(session_token)


def sync_kindle_library(
    domain: str = "read.amazon.co.jp",
    headless: bool = True,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    job_id: str = "",
) -> list[dict[str, Any]]:
    session_token, active_stop_event = _acquire_browser_lock(
        operation="library_sync",
        label="Đồng bộ thư viện Kindle",
        book_id="__amazon_library__",
        job_id=job_id,
        stop_event=stop_event,
    )
    try:
        if active_stop_event.is_set():
            raise RuntimeError("Đã dừng đồng bộ thư viện Kindle.")
        CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        sync_playwright = _get_sync_playwright()
        target_url = f"https://{domain}/kindle-library"

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(CHROME_PROFILE_DIR),
                channel="chrome",
                headless=headless,
                viewport={"width": 1280, "height": 860},
                ignore_default_args=["--enable-automation"],
                args=[
                    "--hide-crash-restore-bubble",
                    "--disable-features=PasswordAutosave,MacAppCodeSignClone",
                ],
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if progress_cb:
                    progress_cb({"phase": "library", "message": "Đang mở thư viện Kindle…"})
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                _interruptible_wait(page, 2500, active_stop_event)
                if active_stop_event.is_set():
                    raise RuntimeError("Đã dừng đồng bộ thư viện Kindle.")

                if _is_auth_redirect(page.url):
                    raise AmazonAuthExpiredError(
                        "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
                    )

                return _extract_kindle_library_from_page(
                    page,
                    domain,
                    stop_event=active_stop_event,
                    progress_cb=progress_cb,
                )
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _release_browser_lock(session_token)


def _should_replace_placeholder_title(current_title: str, asin: str) -> bool:
    t = (current_title or "").strip().lower()
    return (
        not t
        or t == f"asin-{asin.lower()}"
        or t == asin.lower()
        or t.startswith("kindle-")
        or t == "sách kindle mới"
    )


def _close_any_open_menus(page) -> None:
    try:
        alert_btn = page.locator("ion-alert button.secondary, ion-alert button").first
        if alert_btn.count() > 0 and alert_btn.is_visible():
            alert_btn.click(timeout=2000)
            page.wait_for_timeout(300)
    except Exception:
        pass

    close_side = page.locator("button.side-menu-close-button")
    for _ in range(3):
        try:
            if close_side.count() > 0 and close_side.first.is_visible():
                close_side.first.click(timeout=2000)
                page.wait_for_timeout(300)
            else:
                break
        except Exception:
            break

    try:
        pop = page.locator("ion-popover").first
        if pop.count() > 0 and pop.is_visible():
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
    except Exception:
        pass

    try:
        page.evaluate(
            "document.activeElement && typeof document.activeElement.blur === 'function' && document.activeElement.blur()"
        )
    except Exception:
        pass


def _detect_live_reading_direction(
    page,
    publisher_meta: dict[str, Any],
    domain: str,
) -> DirectionType:
    # The reader's localized chevron labels describe the actual book direction.
    # Recognize Kindle's Japanese/Chinese labels as well as its English labels.
    try:
        label_dir = page.evaluate(
            """() => {
              const leftChev = document.querySelector('#kr-chevron-left');
              const rightChev = document.querySelector('#kr-chevron-right');
              const leftLbl = (leftChev?.getAttribute('aria-label') || leftChev?.getAttribute('title') || '').toLowerCase();
              const rightLbl = (rightChev?.getAttribute('aria-label') || rightChev?.getAttribute('title') || '').toLowerCase();
              const isNext = text => /(next|forward|次|進む|下一页|后一页)/i.test(text);
              const isPrev = text => /(prev|previous|back|前|戻る|上一页)/i.test(text);
              if (isNext(leftLbl) || isPrev(rightLbl)) return 'left';
              if (isPrev(leftLbl) || isNext(rightLbl)) return 'right';
              return '';
            }"""
        )
        if label_dir in ("left", "right"):
            return label_dir  # type: ignore[return-value]
    except Exception:
        pass

    lang = str(publisher_meta.get("lang") or "").strip().lower()
    if lang:
        lang_base = lang.split("-", 1)[0]
        rtl_languages = {"ar", "fa", "he", "ps", "sd", "ug", "ur", "yi"}
        return "left" if lang_base == "ja" or lang_base in rtl_languages else "right"

    # Some Kindle builds expose a page-level RTL/LTR class that can reflect the
    # reader shell rather than the current book. Use it only when book metadata
    # and localized navigation labels are unavailable.
    try:
        dom_dir = page.evaluate(
            """() => {
              const scrubber = document.querySelector('#kr-scrubber-bar');
              const cls = scrubber?.className || '';
              if (/\\brtl\\b/.test(cls)) return 'left';
              if (/\\bltr\\b/.test(cls)) return 'right';
              return '';
            }"""
        )
        if dom_dir in ("left", "right"):
            return dom_dir  # type: ignore[return-value]
    except Exception:
        pass
    return "left" if "amazon.co.jp" in (domain or "").lower() else "right"


def _kindle_navigation_diagnostics(page) -> str:
    """Return short navigation diagnostics without collecting book content."""
    try:
        state = page.evaluate(
            """() => {
              const describe = el => el ? [
                el.getAttribute('aria-label') || el.getAttribute('title') || '',
                el.getAttribute('aria-disabled') || '',
                el.hasAttribute('disabled') ? 'disabled' : '',
                el.className?.baseVal || el.className || ''
              ].filter(Boolean).join('/') : 'missing';
              const bar = document.querySelector('#kr-scrubber-bar');
              return {
                left: describe(document.querySelector('#kr-chevron-left')),
                right: describe(document.querySelector('#kr-chevron-right')),
                scrubber: bar ? `${bar.className || ''};value=${bar.getAttribute('aria-valuenow') || ''};max=${bar.getAttribute('aria-valuemax') || ''}` : 'missing'
              };
            }"""
        )
        if isinstance(state, dict):
            return " | ".join(
                f"{key}={str(value)[:100]}" for key, value in state.items()
            )
    except Exception:
        pass
    return "không đọc được trạng thái nút Kindle"


def _click_or_press_turn(page, action: str, fallback_key: str) -> bool:
    """Turn forward ('Next page') or backward ('Previous page') cleanly."""
    sel = (
        'button[aria-label*="next" i], button[title*="next" i], '
        'button[aria-label*="次"], button[title*="次"], '
        'ion-button[aria-label*="next" i], ion-button[aria-label*="次"]'
        if action == "next"
        else 'button[aria-label*="previous" i], button[title*="previous" i], '
        'button[aria-label*="prev" i], button[title*="prev" i], '
        'button[aria-label*="前"], button[title*="前"], '
        'ion-button[aria-label*="previous" i], ion-button[aria-label*="前"]'
    )
    try:
        btn = page.locator(sel).first
        if btn.count() > 0 and btn.is_visible():
            btn.click(timeout=2000)
            return True
    except Exception:
        pass

    chev_id = (
        "#kr-chevron-left"
        if (action == "next" and fallback_key == "ArrowLeft")
        or (action == "prev" and fallback_key == "ArrowLeft")
        else "#kr-chevron-right"
    )
    try:
        chev = page.locator(chev_id).first
        if chev.count() > 0 and chev.is_visible():
            chev.click(timeout=1500)
            return True
    except Exception:
        pass

    try:
        page.evaluate(
            "document.activeElement && typeof document.activeElement.blur === 'function' && document.activeElement.blur()"
        )
        page.keyboard.press(fallback_key)
    except Exception:
        pass
    return False


def _previous_page_control(page, effective_dir: DirectionType):
    previous_chevron = "#kr-chevron-right" if effective_dir == "left" else "#kr-chevron-left"
    selectors = (
        'button[aria-label="Previous page"], button[title="Previous page"]',
        'button[aria-label*="previous" i], button[title*="previous" i]',
        'button[aria-label*="前"], button[title*="前"]',
        previous_chevron,
    )
    for selector in selectors:
        try:
            control = page.locator(selector).first
            if control.count() == 0:
                continue
            try:
                if not control.is_visible():
                    if _is_control_disabled(control):
                        return control
                    continue
            except Exception:
                pass
            return control
        except Exception:
            continue
    return None


def _next_page_control(page, effective_dir: DirectionType):
    next_chevron = "#kr-chevron-left" if effective_dir == "left" else "#kr-chevron-right"
    selectors = (
        'button[aria-label*="next" i], button[title*="next" i]',
        'button[aria-label*="次"], button[title*="次"]',
        next_chevron,
    )
    for selector in selectors:
        try:
            control = page.locator(selector).first
            if control.count() == 0:
                continue
            try:
                if not control.is_visible():
                    if _is_control_disabled(control):
                        return control
                    continue
            except Exception:
                pass
            return control
        except Exception:
            continue
    return None


def _is_control_disabled(control) -> bool:
    try:
        aria_disabled = (control.get_attribute("aria-disabled") or "").lower()
        if aria_disabled == "true" or control.get_attribute("disabled") is not None:
            return True
        class_names = (control.get_attribute("class") or "").lower().split()
        if any("disabled" in name or "unavailable" in name for name in class_names):
            return True
    except Exception:
        pass
    try:
        if not control.is_enabled():
            return True
    except Exception:
        pass
    try:
        return bool(control.evaluate("element => getComputedStyle(element).pointerEvents === 'none'"))
    except Exception:
        return False


def _rewind_to_book_beginning(
    page,
    img_selector: str,
    effective_dir: DirectionType,
    publisher_meta: dict[str, Any],
    domain: str = "",
    progress_cb: ProgressCallback | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[DirectionType, bool]:
    if progress_cb:
        progress_cb(
            {
                "phase": "autopilot_capture",
                "message": "Đang tua sách về Trang bìa / Đầu sách...",
            }
        )

    _close_any_open_menus(page)

    # Hover top center to reveal reader header chrome
    try:
        page.mouse.move(640, 20)
        _interruptible_wait(page, 450, stop_event)
    except Exception:
        pass

    toc_btn = page.locator(
        'ion-button[aria-label="Table of Contents"], '
        'ion-button[aria-label="目次"], '
        'button[aria-label="Table of Contents"], '
        'button[aria-label="目次"]'
    ).first

    toc_list = publisher_meta.get("toc") if isinstance(publisher_meta, dict) else None
    first_entry = toc_list[0] if isinstance(toc_list, list) and toc_list else {}
    first_label = str(first_entry.get("label") or "").strip().lower() if isinstance(first_entry, dict) else ""
    raw_first_pos = first_entry.get("tocPositionId") if isinstance(first_entry, dict) else None
    try:
        first_pos = int(raw_first_pos) if raw_first_pos is not None else None
    except (TypeError, ValueError):
        first_pos = None
    first_is_cover = first_pos == 0 or first_label in (
        "表紙",
        "cover",
        "front cover",
        "bìa",
        "bia",
    )

    toc_clicked = False
    prev_src = ""
    try:
        prev_src = page.locator(img_selector).first.get_attribute("src", timeout=1000) or ""
    except Exception:
        pass
    if toc_btn.count() > 0:
        try:
            toc_btn.click(timeout=3000)
            first_toc = page.locator("button.toc-item-button, ion-item.toc-item").first
            first_toc.wait_for(state="visible", timeout=3000)
            first_toc.click(timeout=3000)
            _interruptible_wait(page, 500, stop_event)
            toc_clicked = True
        except Exception:
            toc_clicked = False

    _close_any_open_menus(page)

    try:
        page.mouse.move(20, 430)
    except Exception:
        pass

    # Wait for updated Cover / first page image
    deadline = time.monotonic() + 4.5
    src_deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline and not (stop_event and stop_event.is_set()):
        try:
            new_src = page.locator(img_selector).first.get_attribute("src", timeout=500) or ""
            if new_src and (not prev_src or new_src != prev_src or time.monotonic() >= src_deadline):
                break
        except Exception:
            pass
        _interruptible_wait(page, 80, stop_event)
    _interruptible_wait(page, 600, stop_event)

    # Re-detect authoritative reading direction after TOC navigation
    effective_dir = _detect_live_reading_direction(page, publisher_meta, domain)
    lang = str(publisher_meta.get("lang") or "không rõ").strip().lower()
    if progress_cb:
        progress_cb(
            {
                "phase": "autopilot_capture",
                "message": f"Đang xác minh đầu sách (hướng đọc {effective_dir}; ngôn ngữ {lang})...",
            }
        )

    start_verified = bool(toc_clicked and first_is_cover)
    # The TOC can be missing or use markup that differs between Kindle versions.
    # Always try the direction-aware Previous control before giving up.
    if not start_verified:
        prev_key = "ArrowRight" if effective_dir == "left" else "ArrowLeft"
        start_verified = False
        max_rewind_steps = 300
        rewind_steps = 0
        for step in range(max_rewind_steps):
            if stop_event and stop_event.is_set():
                break
            previous = _previous_page_control(page, effective_dir)
            if previous is not None and _is_control_disabled(previous):
                start_verified = True
                break

            before_src = ""
            try:
                before_src = page.locator(img_selector).first.get_attribute("src", timeout=1000) or ""
            except Exception:
                pass
            _click_or_press_turn(page, "prev", prev_key)

            changed = False
            step_wait = time.monotonic() + 1.5
            while time.monotonic() < step_wait and not (stop_event and stop_event.is_set()):
                try:
                    cur_src = page.locator(img_selector).first.get_attribute("src", timeout=400) or ""
                    if cur_src and cur_src != before_src:
                        changed = True
                        break
                except Exception:
                    pass
                _interruptible_wait(page, 60, stop_event)

            if not changed:
                previous = _previous_page_control(page, effective_dir)
                if previous is not None:
                    start_verified = _is_control_disabled(previous)
                elif rewind_steps >= 1 or bool(before_src):
                    # Kindle often removes the Previous chevron at the first
                    # page instead of keeping it in the DOM with disabled=true.
                    # A stable image after reverse turn(s) (or at page 1 with a
                    # rendered image) and a live Next control confirms the start.
                    next_page = _next_page_control(page, effective_dir)
                    start_verified = (
                        next_page is not None and not _is_control_disabled(next_page)
                    )
                    if start_verified and progress_cb:
                        msg = (
                            f"Đã xác minh đầu sách sau {rewind_steps} trang lùi "
                            "(Kindle ẩn nút trang trước ở đầu sách)."
                            if rewind_steps >= 1
                            else "Đã xác minh đang ở đầu sách (Kindle ẩn nút trang trước ở đầu sách)."
                        )
                        progress_cb(
                            {
                                "phase": "autopilot_capture",
                                "message": msg,
                            }
                        )
                break
            rewind_steps = step + 1

            if progress_cb and (step + 1) % 20 == 0:
                progress_cb(
                    {
                        "phase": "autopilot_capture",
                        "message": f"Đang tự tua về đầu sách ({step + 1} trang lùi)...",
                    }
                )
            _interruptible_wait(page, 250, stop_event)

        if not start_verified and not (stop_event and stop_event.is_set()):
            previous = _previous_page_control(page, effective_dir)
            start_verified = previous is not None and _is_control_disabled(previous)
        if not start_verified and not (stop_event and stop_event.is_set()) and progress_cb:
            progress_cb(
                {
                    "phase": "autopilot_capture",
                    "message": (
                        f"Chưa xác minh được Trang bìa sau {rewind_steps} trang lùi; "
                        f"hướng={effective_dir}; {_kindle_navigation_diagnostics(page)}"
                    ),
                }
            )

    return effective_dir, start_verified


def _capture_current_frame_bytes(
    page,
    img_selector: str,
    captured_blobs: dict[str, bytes],
    stop_event: threading.Event | None = None,
) -> bytes:
    prev_src: str | None = None
    png_bytes: bytes | None = None
    img_loc = page.locator(img_selector).first
    if img_loc.count() > 0:
        try:
            prev_src = img_loc.get_attribute("src", timeout=1500)
        except Exception:
            prev_src = None

    if prev_src:
        wait_end = time.monotonic() + 2.0
        while time.monotonic() < wait_end and not (stop_event and stop_event.is_set()):
            if prev_src in captured_blobs:
                png_bytes = captured_blobs[prev_src]
                break
            _interruptible_wait(page, 50, stop_event)

    if png_bytes is None:
        renderer_loc = page.locator("#kr-renderer").first
        if renderer_loc.count() > 0:
            png_bytes = renderer_loc.screenshot(type="png")
        else:
            png_bytes = page.screenshot(type="png")
    return png_bytes


def run_web_autopilot_capture(
    workspace: BookWorkspace,
    asin: str,
    domain: str = "read.amazon.co.jp",
    direction: DirectionType | str | None = None,
    max_pages: int = 1000,
    same_limit: int = 3,
    delay: float = 0.8,
    speed_profile: str = "safe",
    headless: bool = True,
    resume: bool = False,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    on_page_saved: Callable[[Path], None] | None = None,
    job_id: str = "",
) -> dict[str, Any]:
    session_token, active_stop_event = _acquire_browser_lock(
        operation="autopilot_capture",
        label=f"Lấy trang Kindle {asin.upper()}",
        book_id=workspace.book_id,
        asin=asin.upper(),
        job_id=job_id,
        stop_event=stop_event,
    )
    capture_backup_created = False
    need_ordered_recapture = False
    try:
        if active_stop_event.is_set():
            return {
                "stopped": True,
                "saved_pages": 0,
                "total_pages": len(workspace.list_pages()),
            }
        CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        workspace.ensure_dirs()
        sync_playwright = _get_sync_playwright()

        meta = workspace.load_metadata()
        need_ordered_recapture = bool(
            resume
            and not meta.capture_start_verified
            and len(workspace.list_pages()) > 0
        )
        if need_ordered_recapture:
            workspace.backup_capture_state()
            capture_backup_created = True
            workspace.reset_for_full_recapture()
        elif not resume:
            workspace.backup_existing_pages()
        if need_ordered_recapture:
            tracker = PageIngestTracker(workspace, same_limit=same_limit, resume=False)
        else:
            tracker = PageIngestTracker(workspace, same_limit=same_limit, resume=resume)

        meta = workspace.load_metadata()
        meta.asin = asin.upper()
        meta.domain = domain
        if not resume or need_ordered_recapture:
            meta.capture_complete = False
            meta.started_from_beginning = False
            meta.capture_start_verified = False
        workspace.save_metadata(meta)
        reached_end = False

        captured_blobs: dict[str, bytes] = {}
        publisher_meta: dict[str, Any] = {}
        pub_meta_path = workspace.cache_dir / "publisher_meta.json"
        if pub_meta_path.exists():
            try:
                publisher_meta = json.loads(pub_meta_path.read_text(encoding="utf-8"))
            except Exception:
                publisher_meta = {}

        if progress_cb:
            progress_cb(
                {
                    "phase": "autopilot_capture",
                    "message": f"Đang mở Chrome kết nối tới {domain} (ASIN: {asin})...",
                    "done": 0,
                    "total": max_pages,
                }
            )

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(CHROME_PROFILE_DIR),
                channel="chrome",
                headless=headless,
                service_workers="block",
                bypass_csp=True,
                device_scale_factor=2,
                viewport={"width": 1280, "height": 860},
                ignore_default_args=["--enable-automation"],
                args=[
                    "--hide-crash-restore-bubble",
                    "--disable-features=PasswordAutosave,MacAppCodeSignClone",
                ],
            )
            try:
                cached_entry = _cached_library_entry(asin, domain)
                is_sample_book = bool(cached_entry and cached_entry.get("is_sample"))
                cached_cover_url = _cached_library_cover_url(asin, domain)
                if cached_cover_url and not (workspace.assets_dir / "custom_cover.jpg").is_file():
                    try:
                        cover_response = context.request.get(cached_cover_url, timeout=15000)
                        if cover_response.ok:
                            save_cover_image(workspace, cover_response.body())
                    except Exception:
                        pass

                context.add_init_script(INIT_BLOB_HOOK_JS)
                page = context.pages[0] if context.pages else context.new_page()

                def _capture_blob(url: str, b64: str) -> None:
                    try:
                        captured_blobs[url] = base64.b64decode(b64)
                    except Exception:
                        pass

                page.expose_function("pyCaptureBlob", _capture_blob)

                def _route_handler(route) -> None:
                    url_str = route.request.url
                    for pat in BLOCKED_URL_PATTERNS:
                        if pat.search(url_str):
                            route.abort()
                            return
                    route.continue_()

                page.route("**/*", _route_handler)

                def _on_response(response) -> None:
                    try:
                        if response.status != 200:
                            return
                        if "/renderer/render" not in response.url:
                            return
                        tar_bytes = response.body()
                        parsed_tar = extract_render_tar_metadata(tar_bytes)
                        changed = False
                        for k in ("title", "author", "lang", "first_position", "last_position"):
                            if parsed_tar.get(k) and not publisher_meta.get(k):
                                publisher_meta[k] = parsed_tar[k]
                                changed = True
                        if parsed_tar.get("toc") and not publisher_meta.get("toc"):
                            publisher_meta["toc"] = parsed_tar["toc"]
                            changed = True
                        if parsed_tar.get("has_location_map") and not publisher_meta.get("has_location_map"):
                            publisher_meta["has_location_map"] = True
                            changed = True

                        if changed:
                            atomic_write_json(pub_meta_path, publisher_meta)
                            meta = workspace.load_metadata()
                            meta_changed = False
                            if publisher_meta.get("title") and _should_replace_placeholder_title(meta.title, asin):
                                meta.title = publisher_meta["title"]
                                meta_changed = True
                            if publisher_meta.get("author") and meta.author in ("", "Unknown", "Kindle"):
                                meta.author = publisher_meta["author"]
                                meta_changed = True
                            if publisher_meta.get("lang"):
                                new_dir: DirectionType = (
                                    "left"
                                    if str(publisher_meta["lang"]).lower().startswith("ja")
                                    else "right"
                                )
                                if meta.reading_direction != new_dir:
                                    meta.reading_direction = new_dir
                                    meta_changed = True
                            if meta_changed:
                                workspace.save_metadata(meta)
                    except Exception:
                        pass

                page.on("response", _on_response)

                # Auto-dismiss Kindle "Most Recent Page Read" sync alert dialogs in any language
                def _dismiss_alert(alert_locator) -> None:
                    try:
                        btn = alert_locator.locator("button").first
                        btn.click(timeout=3000)
                    except Exception:
                        pass

                page.add_locator_handler(page.locator("ion-alert"), _dismiss_alert)

                reader_url = _build_reader_url(domain, asin, is_sample=is_sample_book)
                page.goto(reader_url, wait_until="domcontentloaded", timeout=45000)
                _interruptible_wait(page, 1500, active_stop_event)
                if active_stop_event.is_set():
                    return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}

                if _is_auth_redirect(page.url):
                    raise AmazonAuthExpiredError(
                        "Phiên đăng nhập Amazon đã hết hạn hoặc chưa đăng nhập. "
                        "Hãy bấm '🔑 Đăng nhập Amazon' trước."
                    )

                img_selector = "#kr-renderer .kg-full-page-img img"
                if active_stop_event.is_set():
                    return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}
                selector_ready = _wait_for_selector_interruptibly(
                    page,
                    f"{img_selector}, #kr-renderer canvas, #kr-renderer",
                    45000,
                    active_stop_event,
                    is_sample=is_sample_book,
                    expected_asin=asin,
                )
                if not selector_ready:
                    return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}
                _interruptible_wait(page, 800, active_stop_event)
                if active_stop_event.is_set():
                    return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}

                if _is_auth_redirect(page.url):
                    raise AmazonAuthExpiredError(
                        "Phiên đăng nhập Amazon đã hết hạn hoặc chưa đăng nhập. "
                        "Hãy bấm '🔑 Đăng nhập Amazon' trước."
                    )

                # Determine authoritative reading direction from DOM / publisher_meta / domain
                if direction in ("left", "right"):
                    effective_dir: DirectionType = direction  # type: ignore[assignment]
                else:
                    effective_dir = _detect_live_reading_direction(page, publisher_meta, domain)

                cur_meta = workspace.load_metadata()
                if cur_meta.reading_direction != effective_dir:
                    cur_meta.reading_direction = effective_dir
                    workspace.save_metadata(cur_meta)

                # Rewind to Cover/Beginning for fresh captures or legacy incomplete captures,
                # or verify resume continuity if resuming from an earlier start-from-cover run.
                if not resume or need_ordered_recapture:
                    effective_dir, start_verified = _rewind_to_book_beginning(
                        page,
                        img_selector,
                        effective_dir,
                        publisher_meta,
                        domain=domain,
                        progress_cb=progress_cb,
                        stop_event=active_stop_event,
                    )
                    if not start_verified:
                        raise RuntimeError(
                            "Moneta đã thử mở Mục lục và tua lùi nhưng Kindle chưa xác nhận được Trang bìa/đầu sách. "
                            "Đã dừng trước khi chụp để tránh tạo EPUB thiếu chương. "
                            "Hãy kiểm tra cửa sổ Kindle còn mở đúng sách rồi thử lại."
                        )
                    if active_stop_event.is_set():
                        return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}
                    cur_meta = workspace.load_metadata()
                    cur_meta.started_from_beginning = True
                    cur_meta.capture_start_verified = True
                    if direction not in ("left", "right"):
                        cur_meta.reading_direction = effective_dir
                    workspace.save_metadata(cur_meta)
                elif cur_meta.started_from_beginning and len(workspace.list_pages()) > 0:
                    try:
                        cur_bytes = _capture_current_frame_bytes(
                            page, img_selector, captured_blobs, active_stop_event
                        )
                        if active_stop_event.is_set():
                            return {
                                "stopped": True,
                                "saved_pages": 0,
                                "total_pages": len(workspace.list_pages()),
                            }
                        if not tracker.has_seen_image(analyze_page_image(cur_bytes), cur_bytes):
                            effective_dir, start_verified = _rewind_to_book_beginning(
                                page,
                                img_selector,
                                effective_dir,
                                publisher_meta,
                                domain=domain,
                                progress_cb=progress_cb,
                                stop_event=active_stop_event,
                            )
                            if not start_verified:
                                raise RuntimeError(
                                    "Moneta đã thử mở Mục lục và tua lùi nhưng Kindle chưa xác nhận được Trang bìa/đầu sách. "
                                    "Đã dừng trước khi chụp để tránh tạo EPUB thiếu chương."
                                )
                            cur_meta = workspace.load_metadata()
                            cur_meta.started_from_beginning = True
                            cur_meta.capture_start_verified = True
                            if active_stop_event.is_set():
                                return {"stopped": True, "saved_pages": 0, "total_pages": len(workspace.list_pages())}
                            if direction not in ("left", "right"):
                                cur_meta.reading_direction = effective_dir
                            workspace.save_metadata(cur_meta)
                    except RuntimeError:
                        raise
                    except Exception:
                        pass

                unstick_retried_md5: str | None = None
                pages_since_break = 0
                next_break_at = random.randint(25, 40) if speed_profile == "safe" else random.randint(35, 50)
                recorded_activity = False

                while tracker.saved_in_session < max_pages:
                    if active_stop_event.is_set():
                        if capture_backup_created:
                            workspace.restore_capture_state_backup()
                            capture_backup_created = False
                        else:
                            workspace.restore_pages_backup_if_better()
                        return {
                            "stopped": True,
                            "saved_pages": tracker.saved_in_session,
                            "total_pages": len(workspace.list_pages()),
                        }

                    try:
                        if page.locator("button.side-menu-close-button").count() > 0 and page.locator("button.side-menu-close-button").first.is_visible():
                            _close_any_open_menus(page)
                    except Exception:
                        pass

                    prev_src: str | None = None
                    png_bytes: bytes | None = None

                    img_loc = page.locator(img_selector).first
                    if img_loc.count() > 0:
                        try:
                            prev_src = img_loc.get_attribute("src", timeout=2000)
                        except Exception:
                            prev_src = None

                    if prev_src:
                        # Wait up to 2.5s for async blob hook delivery; keep blob intact (do not pop!)
                        wait_end = time.monotonic() + 2.5
                        while time.monotonic() < wait_end and not active_stop_event.is_set():
                            if prev_src in captured_blobs:
                                png_bytes = captured_blobs[prev_src]
                                while len(captured_blobs) > 40:
                                    oldest_key = next(iter(captured_blobs))
                                    if oldest_key == prev_src:
                                        break
                                    del captured_blobs[oldest_key]
                                break
                            _interruptible_wait(page, 50, active_stop_event)

                    if png_bytes is None:
                        renderer_loc = page.locator("#kr-renderer").first
                        if renderer_loc.count() > 0:
                            png_bytes = renderer_loc.screenshot(type="png")
                        else:
                            png_bytes = page.screenshot(type="png")

                    ingest_res = tracker.ingest(png_bytes, ext=".png")
                    if ingest_res["status"] == "saved":
                        unstick_retried_md5 = None
                        if not recorded_activity:
                            try:
                                record_book_capture_today(asin)
                            except Exception:
                                pass
                            recorded_activity = True
                        pages_since_break += 1
                        if on_page_saved is not None:
                            try:
                                on_page_saved(workspace.pages_dir / ingest_res["page_name"])
                            except Exception:
                                pass
                        if progress_cb:
                            progress_cb(
                                {
                                    "phase": "autopilot_capture",
                                    "message": (
                                        f"Đã bắt trang {ingest_res['page_name']} "
                                        f"({tracker.saved_in_session}/{max_pages})"
                                    ),
                                    "done": tracker.saved_in_session,
                                    "total": max_pages,
                                    "latest_page": ingest_res["page_name"],
                                }
                            )
                        if tracker.saved_in_session >= max_pages:
                            break
                    elif ingest_res["status"] == "skipped_existing":
                        unstick_retried_md5 = None
                        if progress_cb:
                            progress_cb(
                                {
                                    "phase": "autopilot_capture",
                                    "message": f"Đang lướt qua trang đã có (hiện {ingest_res['total_pages']} trang)...",
                                    "done": tracker.saved_in_session,
                                    "total": max_pages,
                                }
                            )
                    else:
                        if progress_cb:
                            progress_cb(
                                {
                                    "phase": "autopilot_capture",
                                    "message": (
                                        f"Kiểm tra cuối sách (trùng {ingest_res['consecutive_duplicates']}/{same_limit})..."
                                    ),
                                    "done": tracker.saved_in_session,
                                    "total": max_pages,
                                }
                            )
                        if ingest_res["done"]:
                            try:
                                page.mouse.move(640, 430)
                                page.wait_for_timeout(150)
                            except Exception:
                                pass
                            next_control = _next_page_control(page, effective_dir)
                            next_still_exists = (
                                next_control is not None and not _is_control_disabled(next_control)
                            )
                            dup_md5 = ingest_res.get("md5")
                            arrow_key = "ArrowLeft" if effective_dir == "left" else "ArrowRight"
                            if next_still_exists and unstick_retried_md5 != dup_md5:
                                unstick_retried_md5 = dup_md5
                                _close_any_open_menus(page)
                                _click_or_press_turn(page, "next", arrow_key)
                                tracker.consecutive_duplicates = 0
                                page.wait_for_timeout(1200)
                                continue
                            if not next_still_exists:
                                reached_end = True
                            break

                    # Turn page forward in reading direction
                    arrow_key = "ArrowLeft" if effective_dir == "left" else "ArrowRight"
                    _click_or_press_turn(page, "next", arrow_key)

                    # Smart wait for image src change
                    if prev_src:
                        poll_deadline = time.monotonic() + 4.5
                        while time.monotonic() < poll_deadline:
                            if active_stop_event.is_set():
                                break
                            try:
                                new_src = img_loc.get_attribute("src", timeout=500)
                                if new_src and new_src != prev_src:
                                    break
                            except Exception:
                                pass
                            page.wait_for_timeout(60)

                    # Human-like variable cadence + natural micro-breaks to protect Amazon account
                    pause_ms, is_break, next_break_at = compute_page_turn_pause_ms(
                        speed_profile=speed_profile,
                        pages_since_break=pages_since_break,
                        next_break_threshold=next_break_at,
                    )
                    if is_break:
                        pages_since_break = 0
                        if progress_cb:
                            progress_cb(
                                {
                                    "phase": "autopilot_capture",
                                    "message": (
                                        f"☕ Nghỉ nhịp tự nhiên {round(pause_ms / 1000, 1)}s "
                                        "sau cụm trang để bảo vệ tài khoản..."
                                    ),
                                    "done": tracker.saved_in_session,
                                    "total": max_pages,
                                }
                            )
                    _interruptible_wait(page, pause_ms, active_stop_event)

                if reached_end:
                    meta_end = workspace.load_metadata()
                    meta_end.capture_complete = True
                    workspace.save_metadata(meta_end)
                    if not need_ordered_recapture:
                        workspace.cleanup_pages_backup()
                else:
                    if capture_backup_created:
                        workspace.restore_capture_state_backup()
                        capture_backup_created = False
                    else:
                        workspace.restore_pages_backup_if_better()

                return {
                    "stopped": False,
                    "reached_end": reached_end,
                    "start_verified": workspace.load_metadata().capture_start_verified,
                    "saved_pages": tracker.saved_in_session,
                    "total_pages": len(workspace.list_pages()),
                    "publisher_meta": publisher_meta,
                }
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    except Exception:
        if capture_backup_created:
            workspace.restore_capture_state_backup()
        raise
    finally:
        _release_browser_lock(session_token)
