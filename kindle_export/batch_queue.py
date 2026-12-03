from __future__ import annotations

import json
import random
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from .autopilot_web import AmazonAuthExpiredError, get_today_capture_stats
from .config import BOOKS_DIR, DATA_DIR
from .epub_builder import sanitize_bcp47
from .models import utc_now_iso
from .storage import BookWorkspace, atomic_write_json

BATCH_QUEUE_PATH = DATA_DIR / "batch_queue.json"
SAFE_DAILY_CAPTURE_LIMIT = 3

COOLDOWN_RANGES: dict[str, tuple[float, float]] = {
    "safe": (25.0, 45.0),
    "balanced": (10.0, 18.0),
    "fast": (3.0, 5.0),
}

ACTIVE_ITEM_STATUSES = {
    "queued",
    "cooldown",
    "capturing",
    "captured",
    "processing",
}
PAUSED_ITEM_STATUSES = {
    "paused_quota",
    "paused_auth",
    "paused_user",
    "paused_restart",
}
FINISHED_ITEM_STATUSES = {"completed", "failed", "cancelled"}
CAPTURE_ACTIONS = {"capture_and_process", "resume_capture"}
PROCESS_ONLY_ACTIONS = {"process_only", "translate_only"}


def classify_book_action(
    workspace: BookWorkspace,
    mode: str,
    target_lang: str,
    capture_only: bool = False,
) -> tuple[str, str]:
    """Determine the minimal pipeline work needed for a book on disk."""
    has_existing = workspace.meta_path.exists() or bool(workspace.list_pages())
    if not has_existing:
        return "capture_and_process", "Chờ tải từ Amazon."

    summary = workspace.status_summary()
    capture_state = summary.get("capture_state")
    editions = summary.get("editions") or {}
    dst_lang = sanitize_bcp47(target_lang or "vi")

    if capture_state == "complete":
        if capture_only:
            return "already_done", "Đã tải đủ trang sách từ Amazon."
        if mode == "original":
            if editions.get("original", {}).get("ready"):
                return "already_done", "Đã có sẵn Bản gốc .EPUB."
            if workspace.list_pages():
                return (
                    "process_only",
                    "Đã có đủ ảnh trang; bỏ qua tải Amazon, chạy OCR & tạo EPUB gốc.",
                )
        else:
            if editions.get(dst_lang, {}).get("ready"):
                return (
                    "already_done",
                    f"Đã có sẵn bản dịch {dst_lang.upper()} .EPUB.",
                )
            if editions.get("original", {}).get("ready") or workspace.merged_path.is_file():
                return (
                    "translate_only",
                    "Đã có Bản gốc; bỏ qua tải Amazon & OCR, chuyển thẳng sang dịch.",
                )
            if workspace.list_pages():
                return (
                    "process_only",
                    "Đã có đủ ảnh trang; chạy OCR, tạo Bản gốc rồi dịch.",
                )

    if capture_state == "partial":
        return "resume_capture", "Đang tải dở; sẽ tự động nối tiếp các trang còn lại."

    return "capture_and_process", "Chờ tải từ Amazon."


def _is_auth_error(exc: Exception) -> bool:
    if isinstance(exc, AmazonAuthExpiredError):
        return True
    msg = str(exc).lower()
    return "đăng nhập amazon" in msg or "hết hạn" in msg


class BatchQueueManager:
    """Manage a persistent, quota-aware 2-stage pipelined batch queue."""

    def __init__(
        self,
        *,
        queue_path: Path | None = None,
        books_dir: Path | None = None,
        capture_runner: Callable[[dict[str, Any], threading.Event], dict[str, Any]] | None = None,
        process_runner: Callable[[dict[str, Any], threading.Event], dict[str, Any]] | None = None,
        today_stats_fn: Callable[[], dict[str, Any]] | None = None,
        stop_active_book_fn: Callable[[str], bool] | None = None,
        cooldown_ranges: dict[str, tuple[float, float]] | None = None,
        safe_daily_limit: int = SAFE_DAILY_CAPTURE_LIMIT,
    ) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._queue_path = queue_path
        self._books_dir = books_dir
        self._books_dir_fn: Callable[[], Path] | None = None
        self._capture_runner = capture_runner
        self._process_runner = process_runner
        self._today_stats_fn = today_stats_fn
        self._stop_active_book_fn = stop_active_book_fn
        self._cooldown_ranges = cooldown_ranges or COOLDOWN_RANGES
        self._safe_daily_limit = safe_daily_limit

        self._loaded = False
        self._items: list[dict[str, Any]] = []
        self._queue_status: str = "idle"
        self._pause_reason: str = ""
        self._paused_date: str = ""
        self._updated_at: str = utc_now_iso()

        self._capture_running = False
        self._process_running = False
        self._stop_event = threading.Event()
        self._cancel_requested = False
        self._override_daily_quota = False

    def configure(
        self,
        *,
        capture_runner: Callable[[dict[str, Any], threading.Event], dict[str, Any]] | None = None,
        process_runner: Callable[[dict[str, Any], threading.Event], dict[str, Any]] | None = None,
        today_stats_fn: Callable[[], dict[str, Any]] | None = None,
        stop_active_book_fn: Callable[[str], bool] | None = None,
        books_dir_fn: Callable[[], Path] | None = None,
    ) -> None:
        with self._lock:
            if capture_runner is not None:
                self._capture_runner = capture_runner
            if process_runner is not None:
                self._process_runner = process_runner
            if today_stats_fn is not None:
                self._today_stats_fn = today_stats_fn
            if stop_active_book_fn is not None:
                self._stop_active_book_fn = stop_active_book_fn
            if books_dir_fn is not None:
                self._books_dir_fn = books_dir_fn

    def _resolve_queue_path(self) -> Path:
        return self._queue_path if self._queue_path is not None else BATCH_QUEUE_PATH

    def _resolve_books_dir(self) -> Path:
        if self._books_dir is not None:
            return self._books_dir
        if self._books_dir_fn is not None:
            return self._books_dir_fn()
        return BOOKS_DIR

    def _get_today_stats(self) -> dict[str, Any]:
        fn = self._today_stats_fn or get_today_capture_stats
        return fn()

    def _ensure_loaded_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = self._resolve_queue_path()
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        raw_items = raw.get("items") or []
        if not isinstance(raw_items, list):
            return

        restored_in_flight = False
        loaded_items: list[dict[str, Any]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            status = str(item.get("status") or "queued")
            if status in ACTIVE_ITEM_STATUSES:
                restored_in_flight = True
                if status in ("captured", "processing"):
                    item["stage_hint"] = "process"
                elif not item.get("stage_hint"):
                    item["stage_hint"] = (
                        "process"
                        if item.get("action") in PROCESS_ONLY_ACTIONS
                        else "capture"
                    )
                item["status"] = "paused_restart"
                item["message"] = "Tạm dừng do ứng dụng khởi động lại."
            loaded_items.append(item)

        self._items = loaded_items
        self._paused_date = str(raw.get("paused_date") or "")
        self._pause_reason = str(raw.get("pause_reason") or "")
        self._updated_at = str(raw.get("updated_at") or utc_now_iso())

        if restored_in_flight:
            self._queue_status = "paused_restart"
            self._pause_reason = (
                "Ứng dụng vừa khởi động lại. Bấm '▶ Tiếp tục hàng đợi' để chạy tiếp các cuốn đang chờ."
            )
            self._persist_locked()
        else:
            self._reconcile_status_locked()

    def _persist_locked(self) -> None:
        self._updated_at = utc_now_iso()
        payload = {
            "status": self._queue_status,
            "pause_reason": self._pause_reason,
            "paused_date": self._paused_date,
            "updated_at": self._updated_at,
            "items": self._items,
        }
        atomic_write_json(self._resolve_queue_path(), payload)

    def _reconcile_status_locked(self) -> None:
        if self._capture_running or self._process_running:
            self._queue_status = "running"
            return

        statuses = {str(it.get("status") or "") for it in self._items}
        if "paused_auth" in statuses:
            self._queue_status = "paused_auth"
        elif "paused_quota" in statuses:
            self._queue_status = "paused_quota"
        elif "paused_restart" in statuses:
            self._queue_status = "paused_restart"
        elif "paused_user" in statuses:
            self._queue_status = "paused_user"
        elif statuses & ACTIVE_ITEM_STATUSES:
            self._queue_status = "running"
        else:
            self._queue_status = "idle"
            self._pause_reason = ""
            self._paused_date = ""

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_loaded_locked()
            today = self._get_today_stats()
            today_count = int(today.get("count") or 0)
            today_date = str(today.get("date") or "")

            has_paused_quota = any(
                it.get("status") == "paused_quota" for it in self._items
            )
            quota_ready_to_resume = bool(
                has_paused_quota
                and (
                    (self._paused_date and today_date != self._paused_date)
                    or today_count < self._safe_daily_limit
                )
            )
            has_resumable = any(
                it.get("status") in PAUSED_ITEM_STATUSES for it in self._items
            )

            counts: dict[str, int] = {
                "total": len(self._items),
                "queued": 0,
                "active": 0,
                "completed": 0,
                "failed": 0,
                "paused": 0,
            }
            for it in self._items:
                st = str(it.get("status") or "")
                if st in ("queued", "captured", "cooldown"):
                    counts["queued"] += 1
                elif st in ("capturing", "processing"):
                    counts["active"] += 1
                elif st == "completed":
                    counts["completed"] += 1
                elif st in ("failed", "cancelled"):
                    counts["failed"] += 1
                elif st in PAUSED_ITEM_STATUSES:
                    counts["paused"] += 1

            return {
                "status": self._queue_status,
                "pause_reason": self._pause_reason,
                "paused_date": self._paused_date,
                "safe_daily_limit": self._safe_daily_limit,
                "today_captured_books": today,
                "quota_ready_to_resume": quota_ready_to_resume,
                "has_resumable_items": has_resumable,
                "capture_worker_active": self._capture_running,
                "process_worker_active": self._process_running,
                "counts": counts,
                "items": [dict(it) for it in self._items],
                "updated_at": self._updated_at,
            }

    def enqueue(
        self,
        books: list[dict[str, Any]],
        shared_request: dict[str, Any],
    ) -> dict[str, Any]:
        if not books:
            raise ValueError("Hãy chọn ít nhất 1 cuốn sách để đưa vào hàng đợi.")

        with self._lock:
            self._ensure_loaded_locked()
            existing_busy = {
                str(it.get("asin") or "").upper()
                for it in self._items
                if it.get("status") in (ACTIVE_ITEM_STATUSES | PAUSED_ITEM_STATUSES)
            }

            books_dir = self._resolve_books_dir()
            mode = str(shared_request.get("mode") or "original")
            target_lang = str(shared_request.get("target_lang") or "vi")
            capture_only = bool(shared_request.get("capture_only"))
            default_domain = str(shared_request.get("domain") or "read.amazon.co.jp")

            added: list[dict[str, Any]] = []
            skipped_asins: list[str] = []

            for raw_book in books:
                asin = str(raw_book.get("asin") or "").strip().upper()
                if not asin:
                    continue
                if asin in existing_busy:
                    skipped_asins.append(asin)
                    continue
                existing_busy.add(asin)

                book_id = f"asin-{asin.lower()}"
                ws = BookWorkspace(books_dir / book_id)
                action, reason = classify_book_action(
                    ws,
                    mode=mode,
                    target_lang=target_lang,
                    capture_only=capture_only,
                )
                domain = str(raw_book.get("domain") or default_domain).strip() or default_domain
                title = str(raw_book.get("title") or "").strip() or asin
                author = str(raw_book.get("author") or "").strip()
                cover_url = str(raw_book.get("cover_url") or "").strip()

                item_req = dict(shared_request)
                item_req["kindle_input"] = asin
                item_req["domain"] = domain
                if action == "resume_capture":
                    item_req["resume"] = True

                now = utc_now_iso()
                if action == "already_done":
                    status = "completed"
                    stage_hint = "process"
                else:
                    status = "queued"
                    stage_hint = "process" if action in PROCESS_ONLY_ACTIONS else "capture"

                item = {
                    "item_id": uuid.uuid4().hex[:12],
                    "asin": asin,
                    "book_id": book_id,
                    "title": title,
                    "author": author,
                    "cover_url": cover_url,
                    "domain": domain,
                    "action": action,
                    "stage_hint": stage_hint,
                    "status": status,
                    "message": reason,
                    "error": "",
                    "output_epub": "",
                    "request": item_req,
                    "created_at": now,
                    "updated_at": now,
                }
                self._items.append(item)
                added.append(item)

            if not self._capture_running and not self._process_running:
                self._stop_event.clear()
                self._cancel_requested = False

            self._ensure_workers_locked()
            self._reconcile_status_locked()
            self._persist_locked()
            self._cond.notify_all()
            state = self.get_state()
            state["added_count"] = len(added)
            state["skipped_asins"] = skipped_asins
            return state

    def resume(self, *, override_daily_quota: bool = False) -> dict[str, Any]:
        with self._lock:
            self._ensure_loaded_locked()
            resumed = 0
            for it in self._items:
                if it.get("status") not in PAUSED_ITEM_STATUSES:
                    continue
                resumed += 1
                it["error"] = ""
                it["updated_at"] = utc_now_iso()
                if it.get("stage_hint") == "process":
                    if it.get("action") in PROCESS_ONLY_ACTIONS:
                        it["status"] = "queued"
                    else:
                        it["status"] = "captured"
                    it["message"] = "Đang chờ xử lý OCR / dịch…"
                else:
                    it["status"] = "queued"
                    it["message"] = "Đang chờ tải từ Amazon…"

            if resumed > 0:
                if not self._capture_running and not self._process_running:
                    self._stop_event.clear()
                    self._cancel_requested = False
                self._override_daily_quota = bool(override_daily_quota)
                self._pause_reason = ""
                self._paused_date = ""
                self._ensure_workers_locked()
            self._reconcile_status_locked()
            self._persist_locked()
            self._cond.notify_all()
            return self.get_state()

    def stop(self, *, cancel_remaining: bool = False) -> dict[str, Any]:
        active_book_ids: list[str] = []
        with self._lock:
            self._ensure_loaded_locked()
            self._cancel_requested = bool(cancel_remaining)
            self._override_daily_quota = False
            self._stop_event.set()
            now = utc_now_iso()

            for it in self._items:
                st = str(it.get("status") or "")
                if st in ("capturing", "processing"):
                    active_book_ids.append(str(it.get("book_id") or ""))
                elif st in ("queued", "cooldown", "captured") or (
                    cancel_remaining and st in PAUSED_ITEM_STATUSES
                ):
                    if st == "captured":
                        it["stage_hint"] = "process"
                    it["status"] = "cancelled" if cancel_remaining else "paused_user"
                    it["message"] = (
                        "Đã hủy khỏi hàng đợi."
                        if cancel_remaining
                        else "Đã tạm dừng theo yêu cầu."
                    )
                    it["updated_at"] = now

            if not cancel_remaining:
                self._pause_reason = "Hàng đợi đã tạm dừng theo yêu cầu."
            self._reconcile_status_locked()
            self._persist_locked()
            self._cond.notify_all()

        if self._stop_active_book_fn is not None:
            for book_id in active_book_ids:
                if book_id:
                    try:
                        self._stop_active_book_fn(book_id)
                    except Exception:
                        pass

        return self.get_state()

    def remove_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            self._ensure_loaded_locked()
            target = next((it for it in self._items if it.get("item_id") == item_id), None)
            if target is None:
                raise KeyError("Không tìm thấy mục này trong hàng đợi.")
            if target.get("status") in ("capturing", "processing", "cooldown"):
                raise RuntimeError("Không thể xóa cuốn sách đang chạy; hãy bấm Dừng trước.")
            self._items = [it for it in self._items if it.get("item_id") != item_id]
            self._reconcile_status_locked()
            self._persist_locked()
            return self.get_state()

    def clear_finished(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_loaded_locked()
            self._items = [
                it for it in self._items if it.get("status") not in FINISHED_ITEM_STATUSES
            ]
            self._reconcile_status_locked()
            self._persist_locked()
            return self.get_state()

    def _ensure_workers_locked(self) -> None:
        needs_capture = any(
            it.get("status") == "queued" and it.get("action") in CAPTURE_ACTIONS
            for it in self._items
        )
        needs_process = any(
            it.get("status") == "captured"
            or (it.get("status") == "queued" and it.get("action") in PROCESS_ONLY_ACTIONS)
            for it in self._items
        )
        if needs_capture and not self._capture_running and self._capture_runner is not None:
            self._capture_running = True
            t_cap = threading.Thread(
                target=self._capture_worker_loop,
                name="moneta-batch-capture",
                daemon=True,
            )
            t_cap.start()
        if needs_process and not self._process_running and self._process_runner is not None:
            self._process_running = True
            t_proc = threading.Thread(
                target=self._process_worker_loop,
                name="moneta-batch-process",
                daemon=True,
            )
            t_proc.start()

    def _find_next_capture_item_locked(self) -> dict[str, Any] | None:
        for it in self._items:
            if it.get("status") == "queued" and it.get("action") in CAPTURE_ACTIONS:
                return it
        return None

    def _find_next_process_item_locked(self) -> dict[str, Any] | None:
        for it in self._items:
            if it.get("status") == "captured" or (
                it.get("status") == "queued" and it.get("action") in PROCESS_ONLY_ACTIONS
            ):
                return it
        return None

    def _capture_worker_loop(self) -> None:
        captures_done_in_run = 0
        try:
            while True:
                with self._lock:
                    if self._stop_event.is_set():
                        break
                    item = self._find_next_capture_item_locked()
                    if item is None:
                        break

                    req = item.get("request") or {}
                    speed = str(req.get("speed_profile") or "safe").strip().lower()
                    if speed == "safe" and not self._override_daily_quota:
                        today = self._get_today_stats()
                        seen_asins = {
                            str(a).strip().upper() for a in (today.get("asins") or [])
                        }
                        today_count = int(today.get("count") or 0)
                        if (
                            item["asin"] not in seen_asins
                            and today_count >= self._safe_daily_limit
                        ):
                            today_date = str(today.get("date") or "")
                            for pending in self._items:
                                if (
                                    pending.get("status") == "queued"
                                    and pending.get("action") in CAPTURE_ACTIONS
                                    and str((pending.get("request") or {}).get("speed_profile") or "safe").lower() == "safe"
                                ):
                                    pending["status"] = "paused_quota"
                                    pending["stage_hint"] = "capture"
                                    pending["message"] = (
                                        f"Đã đạt giới hạn an toàn {self._safe_daily_limit} cuốn/ngày. Tạm dừng chờ ngày mới."
                                    )
                                    pending["updated_at"] = utc_now_iso()
                            self._paused_date = today_date
                            self._pause_reason = (
                                f"Đã đạt giới hạn an toàn {self._safe_daily_limit} cuốn tải mới hôm nay. "
                                "Các cuốn còn lại đã được lưu để chạy tiếp vào ngày mới."
                            )
                            self._persist_locked()
                            break

                    need_cooldown = captures_done_in_run > 0
                    if need_cooldown:
                        low, high = self._cooldown_ranges.get(speed, (25.0, 45.0))
                        wait_sec = round(random.uniform(low, high), 1) if high > low else float(low)
                        item["status"] = "cooldown"
                        item["message"] = (
                            f"☕ Nghỉ bảo vệ tài khoản ({wait_sec:.0f}s) trước khi tải cuốn tiếp theo…"
                        )
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                    else:
                        wait_sec = 0.0

                if wait_sec > 0:
                    if self._stop_event.wait(wait_sec):
                        with self._lock:
                            if item.get("status") == "cooldown":
                                item["status"] = (
                                    "cancelled" if self._cancel_requested else "paused_user"
                                )
                                item["message"] = (
                                    "Đã hủy khỏi hàng đợi."
                                    if self._cancel_requested
                                    else "Đã tạm dừng theo yêu cầu."
                                )
                                item["updated_at"] = utc_now_iso()
                                self._persist_locked()
                        break

                with self._lock:
                    if self._stop_event.is_set():
                        if item.get("status") == "cooldown":
                            item["status"] = (
                                "cancelled" if self._cancel_requested else "paused_user"
                            )
                            item["updated_at"] = utc_now_iso()
                            self._persist_locked()
                        break
                    item["status"] = "capturing"
                    item["stage_hint"] = "capture"
                    item["error"] = ""
                    item["message"] = "Đang mở Kindle và lấy trang sách…"
                    item["updated_at"] = utc_now_iso()
                    self._persist_locked()
                    item_snapshot = json.loads(json.dumps(item))

                try:
                    assert self._capture_runner is not None
                    res = self._capture_runner(item_snapshot, self._stop_event) or {}
                except Exception as exc:
                    with self._lock:
                        if self._stop_event.is_set():
                            item["status"] = (
                                "cancelled" if self._cancel_requested else "paused_user"
                            )
                            item["message"] = (
                                "Đã hủy khỏi hàng đợi."
                                if self._cancel_requested
                                else "Đã tạm dừng khi đang lấy trang."
                            )
                            item["updated_at"] = utc_now_iso()
                            self._persist_locked()
                            break

                        if _is_auth_error(exc):
                            for pending in self._items:
                                if pending is item or (
                                    pending.get("status") == "queued"
                                    and pending.get("action") in CAPTURE_ACTIONS
                                ):
                                    pending["status"] = "paused_auth"
                                    pending["stage_hint"] = "capture"
                                    pending["error"] = str(exc)
                                    pending["message"] = "Phiên đăng nhập Amazon đã hết hạn."
                                    pending["updated_at"] = utc_now_iso()
                            self._pause_reason = (
                                "Phiên đăng nhập Amazon đã hết hạn. Hãy đăng nhập lại rồi bấm '▶ Tiếp tục hàng đợi'."
                            )
                            self._persist_locked()
                            break

                        item["status"] = "failed"
                        item["error"] = str(exc)
                        item["message"] = f"Lỗi lấy trang: {exc}"
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                    continue

                with self._lock:
                    if res.get("stopped") or self._stop_event.is_set():
                        item["status"] = (
                            "cancelled" if self._cancel_requested else "paused_user"
                        )
                        item["message"] = (
                            "Đã hủy khỏi hàng đợi."
                            if self._cancel_requested
                            else "Đã tạm dừng khi đang lấy trang."
                        )
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                        break

                    if not res.get("reached_end"):
                        item["status"] = "failed"
                        item["error"] = str(
                            res.get("message") or "Kindle chưa xác nhận đã tới cuối sách."
                        )
                        item["message"] = item["error"]
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                        continue

                    captures_done_in_run += 1
                    if res.get("title"):
                        item["title"] = str(res["title"])
                    if res.get("author"):
                        item["author"] = str(res["author"])

                    if item_snapshot.get("request", {}).get("capture_only"):
                        item["status"] = "completed"
                        item["stage_hint"] = "process"
                        item["message"] = str(
                            res.get("message")
                            or f"Đã lấy xong {res.get('total_pages', 0)} trang."
                        )
                    else:
                        item["status"] = "captured"
                        item["stage_hint"] = "process"
                        item["message"] = "Đã lấy xong trang. Đang chờ OCR & xuất EPUB…"
                        if not self._process_running and self._process_runner is not None:
                            self._process_running = True
                            threading.Thread(
                                target=self._process_worker_loop,
                                name="moneta-batch-process",
                                daemon=True,
                            ).start()
                    item["updated_at"] = utc_now_iso()
                    self._persist_locked()
                    self._cond.notify_all()
        finally:
            with self._lock:
                self._capture_running = False
                self._reconcile_status_locked()
                self._persist_locked()
                self._cond.notify_all()

    def _process_worker_loop(self) -> None:
        try:
            while True:
                with self._lock:
                    if self._stop_event.is_set():
                        break
                    item = self._find_next_process_item_locked()
                    if item is None:
                        if self._capture_running:
                            self._cond.wait(timeout=1.0)
                            continue
                        break

                    item["status"] = "processing"
                    item["stage_hint"] = "process"
                    item["error"] = ""
                    item["message"] = (
                        "Đang dịch sách sang ngôn ngữ đích…"
                        if item.get("action") == "translate_only"
                        else "Đang OCR, tạo EPUB và dịch (nếu chọn)…"
                    )
                    item["updated_at"] = utc_now_iso()
                    self._persist_locked()
                    item_snapshot = json.loads(json.dumps(item))

                try:
                    assert self._process_runner is not None
                    res = self._process_runner(item_snapshot, self._stop_event) or {}
                except Exception as exc:
                    with self._lock:
                        if self._stop_event.is_set():
                            item["status"] = (
                                "cancelled" if self._cancel_requested else "paused_user"
                            )
                            item["stage_hint"] = "process"
                            item["message"] = (
                                "Đã hủy khỏi hàng đợi."
                                if self._cancel_requested
                                else "Đã tạm dừng khi đang xử lý."
                            )
                            item["updated_at"] = utc_now_iso()
                            self._persist_locked()
                            break
                        item["status"] = "failed"
                        item["error"] = str(exc)
                        item["message"] = f"Lỗi xử lý: {exc}"
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                    continue

                with self._lock:
                    if res.get("stopped") or self._stop_event.is_set():
                        item["status"] = (
                            "cancelled" if self._cancel_requested else "paused_user"
                        )
                        item["stage_hint"] = "process"
                        item["message"] = (
                            "Đã hủy khỏi hàng đợi."
                            if self._cancel_requested
                            else "Đã tạm dừng khi đang xử lý."
                        )
                        item["updated_at"] = utc_now_iso()
                        self._persist_locked()
                        break

                    if res.get("capture_incomplete") or res.get("capture_unverified"):
                        item["status"] = "failed"
                        item["error"] = str(res.get("message") or "Chụp sách chưa đạt xác minh.")
                        item["message"] = item["error"]
                    else:
                        item["status"] = "completed"
                        item["output_epub"] = str(res.get("output_epub") or "")
                        item["message"] = str(
                            res.get("message") or f"Hoàn tất {item['output_epub']}"
                        )
                    item["updated_at"] = utc_now_iso()
                    self._persist_locked()
                    self._cond.notify_all()
        finally:
            with self._lock:
                self._process_running = False
                self._reconcile_status_locked()
                self._persist_locked()
                self._cond.notify_all()


batch_queue = BatchQueueManager()
