from __future__ import annotations

import threading
import traceback
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .models import utc_now_iso


@dataclass
class JobRecord:
    job_id: str
    book_id: str
    job_type: str  # "mac_capture" | "autopilot" | "process_export" | "ocr_resume"
    status: str = "running"  # "running" | "completed" | "failed" | "stopped"
    phase: str = "starting"
    message: str = "Đang khởi tạo..."
    done: int = 0
    total: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latest_page: str = ""
    output_epub: str = ""
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=150))
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    request: dict[str, Any] = field(default_factory=dict)
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "book_id": self.book_id,
            "job_type": self.job_type,
            "status": self.status,
            "phase": self.phase,
            "message": self.message,
            "done": self.done,
            "total": self.total,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "latest_page": self.latest_page,
            "output_epub": self.output_epub,
            "error": self.error,
            "result": self.result,
            "logs": list(self.logs),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "request": self.request,
        }


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._book_active_job: dict[str, str] = {}

    def get_active_for_book(self, book_id: str) -> JobRecord | None:
        with self._lock:
            jid = self._book_active_job.get(book_id)
            if not jid:
                return None
            rec = self._jobs.get(jid)
            if rec and rec.status == "running":
                return rec
            return None

    def get_latest_for_book(self, book_id: str) -> JobRecord | None:
        with self._lock:
            candidates = [j for j in self._jobs.values() if j.book_id == book_id]
            if not candidates:
                return None
            candidates.sort(key=lambda x: x.created_at, reverse=True)
            return candidates[0]

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def has_running_jobs(self) -> bool:
        with self._lock:
            return any(j.status == "running" for j in self._jobs.values())

    def stop_book_job(self, book_id: str) -> bool:
        with self._lock:
            jid = self._book_active_job.get(book_id)
            if not jid:
                return False
            rec = self._jobs.get(jid)
            if not rec or rec.status != "running":
                return False
            rec.stop_event.set()
            rec.message = "Đang gửi tín hiệu dừng..."
            rec.logs.append("Người dùng yêu cầu dừng tiến trình...")
            return True

    def start_job(
        self,
        book_id: str,
        job_type: str,
        runner: Callable[[JobRecord, Callable[[dict[str, Any]], None]], dict[str, Any] | None],
        request: dict[str, Any] | None = None,
    ) -> JobRecord:
        with self._lock:
            existing_id = self._book_active_job.get(book_id)
            if existing_id and self._jobs[existing_id].status == "running":
                raise RuntimeError(
                    "Cuốn sách này đang có một tiến trình chạy nền. Hãy đợi xong hoặc bấm Dừng trước."
                )
            job_id = uuid.uuid4().hex[:12]
            rec = JobRecord(job_id=job_id, book_id=book_id, job_type=job_type, request=request or {})
            self._jobs[job_id] = rec
            self._book_active_job[book_id] = job_id

        def _progress(ev: dict[str, Any]) -> None:
            with self._lock:
                if "phase" in ev:
                    rec.phase = str(ev["phase"])
                if "message" in ev:
                    rec.message = str(ev["message"])
                    rec.logs.append(rec.message)
                if "done" in ev:
                    rec.done = int(ev["done"])
                if "total" in ev:
                    rec.total = int(ev["total"])
                if "input_tokens" in ev:
                    rec.input_tokens = int(ev["input_tokens"])
                if "output_tokens" in ev:
                    rec.output_tokens = int(ev["output_tokens"])
                if "latest_page" in ev and ev["latest_page"]:
                    rec.latest_page = str(ev["latest_page"])
                rec.updated_at = utc_now_iso()

        def _thread_entry() -> None:
            try:
                res = runner(rec, _progress) or {}
                with self._lock:
                    if rec.stop_event.is_set() or res.get("stopped"):
                        rec.status = "stopped"
                        rec.message = res.get("message") or "Đã dừng tiến trình."
                    else:
                        rec.status = "completed"
                        rec.result = dict(res)
                        if res.get("output_epub"):
                            rec.output_epub = str(res["output_epub"])
                        if res.get("message"):
                            rec.message = str(res["message"])
                            rec.logs.append(rec.message)
                    rec.updated_at = utc_now_iso()
            except Exception as exc:
                tb_short = traceback.format_exc(limit=3)
                with self._lock:
                    if rec.stop_event.is_set():
                        rec.status = "stopped"
                        rec.message = "Đã dừng tiến trình theo yêu cầu."
                    else:
                        rec.status = "failed"
                        rec.error = str(exc)
                        rec.message = f"Lỗi: {exc}"
                        rec.logs.append(f"[ERROR] {exc}\n{tb_short}")
                    rec.updated_at = utc_now_iso()

        t = threading.Thread(target=_thread_entry, daemon=True)
        t.start()
        return rec


job_manager = JobManager()
