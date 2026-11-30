from __future__ import annotations

import base64
import json
import random
import re
import tarfile
import threading
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .capture_mac import PageIngestTracker
from .config import DATA_DIR
from .models import DirectionType
from .storage import BookWorkspace, analyze_page_image, atomic_write_json

ProgressCallback = Callable[[dict[str, Any]], None]

CHROME_PROFILE_DIR = DATA_DIR / "chrome_profile"
KINDLE_LIBRARY_CACHE = DATA_DIR / "kindle_library.json"
CAPTURE_ACTIVITY_PATH = DATA_DIR / "capture_activity.json"

_browser_profile_lock = threading.Lock()
_activity_lock = threading.Lock()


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


def _acquire_browser_lock() -> None:
    if not _browser_profile_lock.acquire(blocking=False):
        raise RuntimeError(
            "Đang có một phiên trình duyệt Kindle tự động khác đang chạy. "
            "Hãy đợi hoàn tất hoặc bấm Dừng."
        )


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
    u = (url_str or "").lower()
    return any(p in u for p in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/register"))


def open_amazon_login(
    domain: str = "read.amazon.co.jp",
    timeout_sec: int = 300,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    stopped = {"authenticated": False, "stopped": True, "domain": domain}
    if stop_event and stop_event.is_set():
        return stopped
    _acquire_browser_lock()
    try:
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
                if stop_event and stop_event.is_set():
                    return stopped
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)

                deadline = time.monotonic() + timeout_sec
                while time.monotonic() < deadline:
                    if (stop_event and stop_event.is_set()) or page.is_closed():
                        return stopped

                    cur_url = page.url or ""
                    parsed = urlparse(cur_url)
                    if (
                        "read.amazon." in parsed.netloc.lower()
                        and "/kindle-library" in parsed.path.lower()
                        and not _is_auth_redirect(cur_url)
                    ):
                        # Give Chrome time to save cookies while processing browser events.
                        _interruptible_wait(page, 2000, stop_event)
                        if (stop_event and stop_event.is_set()) or page.is_closed():
                            return stopped
                        return {"authenticated": True, "domain": domain}

                    # The sync API dispatches events during browser calls. The URL and
                    # closed flag stay stale if this thread only calls time.sleep().
                    page.wait_for_timeout(250)

                raise RuntimeError("Hết thời gian chờ đăng nhập Amazon (timeout).")
            except Exception:
                if (stop_event and stop_event.is_set()) or (page and page.is_closed()):
                    return stopped
                raise
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _browser_profile_lock.release()


def sync_kindle_library(
    domain: str = "read.amazon.co.jp", headless: bool = False
) -> list[dict[str, str]]:
    _acquire_browser_lock()
    try:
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
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                time.sleep(3.5)

                if _is_auth_redirect(page.url):
                    raise RuntimeError(
                        "Phiên đăng nhập Amazon chưa có hoặc đã hết hạn. Hãy bấm '🔑 Đăng nhập Amazon' trước."
                    )

                # Scroll twice to trigger lazy-loaded library tiles
                for _ in range(2):
                    page.evaluate("window.scrollBy(0, 900)")
                    time.sleep(1.0)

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
                        const title = (titleEl?.textContent || el.getAttribute('aria-label') || asin).trim();
                        const author = (authorEl?.textContent || '').trim();
                        const cover_url = imgEl?.src || '';
                        items.push({ asin, title, author, cover_url });
                      }
                      return items;
                    }"""
                )

                books: list[dict[str, str]] = []
                for it in raw_items or []:
                    books.append(
                        {
                            "asin": str(it.get("asin", "")).upper(),
                            "title": str(it.get("title", "")).strip() or str(it.get("asin", "")),
                            "author": str(it.get("author", "")).strip(),
                            "cover_url": str(it.get("cover_url", "")).strip(),
                            "domain": domain,
                        }
                    )

                atomic_write_json(
                    KINDLE_LIBRARY_CACHE,
                    {"domain": domain, "books": books},
                )
                return books
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _browser_profile_lock.release()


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
    try:
        dom_dir = page.evaluate(
            """() => {
              const scrubber = document.querySelector('#kr-scrubber-bar');
              if (scrubber) {
                const cls = scrubber.className || '';
                if (/\\brtl\\b/.test(cls)) return 'left';
                if (/\\bltr\\b/.test(cls)) return 'right';
              }
              const leftChev = document.querySelector('#kr-chevron-left');
              const rightChev = document.querySelector('#kr-chevron-right');
              const leftLbl = ((leftChev?.getAttribute('aria-label') || leftChev?.getAttribute('title') || '')).toLowerCase();
              const rightLbl = ((rightChev?.getAttribute('aria-label') || rightChev?.getAttribute('title') || '')).toLowerCase();
              if (leftLbl.includes('next') || rightLbl.includes('prev')) return 'left';
              if (rightLbl.includes('next') || leftLbl.includes('prev')) return 'right';
              return '';
            }"""
        )
        if dom_dir in ("left", "right"):
            return dom_dir  # type: ignore[return-value]
    except Exception:
        pass

    lang = str(publisher_meta.get("lang") or "").strip().lower()
    if lang:
        return "left" if lang.startswith("ja") else "right"
    return "left" if "amazon.co.jp" in (domain or "").lower() else "right"


def _click_or_press_turn(page, action: str, fallback_key: str) -> bool:
    """Turn forward ('Next page') or backward ('Previous page') cleanly."""
    sel = (
        'button[aria-label="Next page"], button[title="Next page"]'
        if action == "next"
        else 'button[aria-label="Previous page"], button[title="Previous page"]'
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


def _rewind_to_book_beginning(
    page,
    img_selector: str,
    effective_dir: DirectionType,
    publisher_meta: dict[str, Any],
    domain: str = "",
    progress_cb: ProgressCallback | None = None,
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
        page.wait_for_timeout(450)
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
    first_is_cover = first_pos == 0 or first_label in ("表紙", "cover", "bìa", "bia")

    toc_clicked = False
    if toc_btn.count() > 0:
        try:
            toc_btn.click(timeout=3000)
            first_toc = page.locator("button.toc-item-button, ion-item.toc-item").first
            first_toc.wait_for(state="visible", timeout=3000)
            first_toc.click(timeout=3000)
            page.wait_for_timeout(500)
            toc_clicked = True
        except Exception:
            toc_clicked = False

    _close_any_open_menus(page)

    try:
        page.mouse.move(20, 430)
    except Exception:
        pass

    page.wait_for_timeout(600)

    # Re-detect authoritative reading direction after TOC navigation
    effective_dir = _detect_live_reading_direction(page, publisher_meta, domain)

    start_verified = bool(toc_clicked and first_is_cover)
    # Some books begin with a preface entry rather than a cover entry. In that case,
    # only trust the rewind if Kindle exposes a disabled Previous-page control at the start.
    if toc_clicked and not start_verified:
        prev_key = "ArrowRight" if effective_dir == "left" else "ArrowLeft"
        previous = page.locator(
            'button[aria-label="Previous page"], button[title="Previous page"]'
        ).first
        for _ in range(100):
            try:
                if previous.count() == 0:
                    break
                aria_disabled = (previous.get_attribute("aria-disabled") or "").lower()
                disabled = previous.get_attribute("disabled") is not None
                if aria_disabled == "true" or disabled or not previous.is_enabled():
                    start_verified = True
                    break
            except Exception:
                break
            before_src = ""
            try:
                before_src = page.locator(img_selector).first.get_attribute("src", timeout=1000) or ""
            except Exception:
                before_src = ""
            _click_or_press_turn(page, "prev", prev_key)
            changed = False
            step_wait = time.monotonic() + 1.5
            while time.monotonic() < step_wait:
                try:
                    cur_src = page.locator(img_selector).first.get_attribute("src", timeout=400) or ""
                    if cur_src and cur_src != before_src:
                        changed = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(60)
            if not changed:
                try:
                    aria_disabled = (previous.get_attribute("aria-disabled") or "").lower()
                    disabled = previous.get_attribute("disabled") is not None
                    start_verified = aria_disabled == "true" or disabled or not previous.is_enabled()
                except Exception:
                    start_verified = False
                break
            page.wait_for_timeout(250)
        else:
            start_verified = False

    return effective_dir, start_verified


def _capture_current_frame_bytes(
    page,
    img_selector: str,
    captured_blobs: dict[str, bytes],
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
        while time.monotonic() < wait_end:
            if prev_src in captured_blobs:
                png_bytes = captured_blobs[prev_src]
                break
            page.wait_for_timeout(50)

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
    headless: bool = False,
    resume: bool = False,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    on_page_saved: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    _acquire_browser_lock()
    capture_backup_created = False
    need_ordered_recapture = False
    try:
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

                reader_url = f"https://{domain}/?asin={asin}"
                page.goto(reader_url, wait_until="domcontentloaded", timeout=45000)
                time.sleep(1.5)

                if _is_auth_redirect(page.url):
                    raise RuntimeError(
                        "Phiên đăng nhập Amazon đã hết hạn hoặc chưa đăng nhập. "
                        "Hãy bấm '🔑 Đăng nhập Amazon' trước."
                    )

                img_selector = "#kr-renderer .kg-full-page-img img"
                page.wait_for_selector(
                    f"{img_selector}, #kr-renderer canvas, #kr-renderer",
                    timeout=45000,
                )
                time.sleep(0.8)

                if _is_auth_redirect(page.url):
                    raise RuntimeError(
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
                    )
                    if not start_verified:
                        raise RuntimeError(
                            "Không xác minh được Kindle đã về Trang bìa/đầu sách. "
                            "Đã dừng trước khi lấy trang để tránh tạo EPUB thiếu chương. "
                            "Hãy mở Mục lục trong Kindle và kiểm tra mục đầu tiên là Trang bìa."
                        )
                    cur_meta = workspace.load_metadata()
                    cur_meta.started_from_beginning = True
                    cur_meta.capture_start_verified = True
                    if direction not in ("left", "right"):
                        cur_meta.reading_direction = effective_dir
                    workspace.save_metadata(cur_meta)
                elif cur_meta.started_from_beginning and len(workspace.list_pages()) > 0:
                    try:
                        cur_bytes = _capture_current_frame_bytes(page, img_selector, captured_blobs)
                        cur_md5 = analyze_page_image(cur_bytes)["md5"]
                        if cur_md5 not in tracker.seen_md5s:
                            effective_dir, start_verified = _rewind_to_book_beginning(
                                page,
                                img_selector,
                                effective_dir,
                                publisher_meta,
                                domain=domain,
                                progress_cb=progress_cb,
                            )
                            if not start_verified:
                                raise RuntimeError(
                                    "Không xác minh được Kindle đã về Trang bìa/đầu sách. "
                                    "Đã dừng trước khi lấy trang để tránh tạo EPUB thiếu chương."
                                )
                            cur_meta = workspace.load_metadata()
                            cur_meta.started_from_beginning = True
                            cur_meta.capture_start_verified = True
                            if direction not in ("left", "right"):
                                cur_meta.reading_direction = effective_dir
                            workspace.save_metadata(cur_meta)
                    except Exception:
                        pass

                unstick_retried_md5: str | None = None
                pages_since_break = 0
                next_break_at = random.randint(25, 40) if speed_profile == "safe" else random.randint(35, 50)
                recorded_activity = False

                while tracker.saved_in_session < max_pages:
                    if stop_event and stop_event.is_set():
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
                        while time.monotonic() < wait_end:
                            if prev_src in captured_blobs:
                                png_bytes = captured_blobs[prev_src]
                                while len(captured_blobs) > 40:
                                    oldest_key = next(iter(captured_blobs))
                                    if oldest_key == prev_src:
                                        break
                                    del captured_blobs[oldest_key]
                                break
                            page.wait_for_timeout(50)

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
                            next_still_exists = (
                                page.locator('button[aria-label="Next page"], button[title="Next page"]').count() > 0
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
                            if stop_event and stop_event.is_set():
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
                    _interruptible_wait(page, pause_ms, stop_event)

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
        _browser_profile_lock.release()
