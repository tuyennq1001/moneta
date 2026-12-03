from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .models import DirectionType
from .storage import BookWorkspace, analyze_page_image, atomic_write_bytes, near_duplicate_images, signatures_match

ProgressCallback = Callable[[dict[str, Any]], None]


def detect_kindle_app_name() -> str:
    candidates = [
        ("/Applications/Amazon Kindle.app", "Amazon Kindle"),
        ("/Applications/Kindle.app", "Kindle"),
    ]
    for app_path, app_name in candidates:
        if Path(app_path).exists():
            return app_name
    return "Amazon Kindle"


def activate_kindle_app(app_name: str) -> None:
    script = f'tell application "{app_name}" to activate'
    subprocess.run(
        ["osascript", "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )


def send_page_turn_key(direction: DirectionType, app_name: str) -> None:
    # macOS virtual key codes: 123 = Left Arrow, 124 = Right Arrow
    key_code = 123 if direction == "left" else 124
    script = f"""
    tell application "{app_name}" to activate
    tell application "System Events"
        key code {key_code}
    end tell
    """
    res = subprocess.run(
        ["osascript", "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        err = (res.stderr or "").strip()
        raise RuntimeError(
            "Không thể gửi phím lật trang qua System Events. "
            "Hãy cấp quyền Accessibility (Trợ năng) cho Terminal / IDE trong "
            f"System Settings -> Privacy & Security -> Accessibility. Chi tiết: {err}"
        )


def capture_screen_bytes(display: int = 1) -> bytes:
    fd, tmp_name = tempfile.mkstemp(prefix="kindle_cap_", suffix=".png")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        cmd = ["screencapture", "-x", "-D", str(display), str(tmp_path)]
        res = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if res.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
            err = (res.stderr or "").strip()
            raise RuntimeError(
                f"Lệnh screencapture thất bại (display={display}). "
                "Hãy kiểm tra quyền Screen Recording trong System Settings. "
                f"Chi tiết: {err}"
            )
        return tmp_path.read_bytes()
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class PageIngestTracker:
    """Shared stateful duplicate & DRM screen detector used by both macOS capture
    and Chrome Extension / Autopilot web capture."""

    def __init__(self, workspace: BookWorkspace, same_limit: int = 3, resume: bool = True):
        self.workspace = workspace
        self.same_limit = max(1, same_limit)
        self.workspace.ensure_dirs()
        self.prev_frame_md5: str | None = None
        self.seen_md5s: set[str] = set()
        self.prev_signature: bytes | None = None
        self.prev_bytes: bytes | None = None
        self.seen_signatures: list[tuple[bytes, Path]] = []
        self.consecutive_duplicates: int = 0
        self.saved_in_session: int = 0
        self.next_idx: int = self.workspace.next_page_index() if resume else 1

        if resume:
            for p in self.workspace.list_pages():
                try:
                    info = analyze_page_image(p)
                    self.seen_md5s.add(info["md5"])
                    self.seen_signatures.append((info["signature"], p))
                except Exception:
                    pass
        else:
            self.workspace.clear_pages_and_cache()

    def has_seen_image(self, info: dict[str, Any], image_bytes: bytes) -> bool:
        if info["md5"] in self.seen_md5s:
            return True
        return any(
            signatures_match(info["signature"], sig) and near_duplicate_images(image_bytes, path)
            for sig, path in self.seen_signatures
        )

    def ingest(self, image_bytes: bytes, ext: str = ".png") -> dict[str, Any]:
        info = analyze_page_image(image_bytes)
        if info["is_black_drm"] and self.saved_in_session == 0:
            raise RuntimeError(
                "Ảnh chụp ra màn hình đen (DRM hoặc thiếu quyền Screen Recording / "
                "vướng tăng tốc phần cứng trình duyệt). Vui lòng kiểm tra quyền màn hình "
                "hoặc thử chụp trên Kindle Web."
            )

        md5 = info["md5"]
        if self.prev_frame_md5 is not None and (
            md5 == self.prev_frame_md5
            or (
                signatures_match(info["signature"], self.prev_signature)
                and self.prev_bytes is not None
                and near_duplicate_images(image_bytes, self.prev_bytes)
            )
        ):
            self.consecutive_duplicates += 1
            reached_end = self.consecutive_duplicates >= self.same_limit
            return {
                "status": "duplicate",
                "done": reached_end,
                "md5": md5,
                "consecutive_duplicates": self.consecutive_duplicates,
                "same_limit": self.same_limit,
                "total_pages": len(self.workspace.list_pages()),
                "saved_in_session": self.saved_in_session,
            }

        self.prev_frame_md5 = md5
        self.prev_signature = info["signature"]
        self.prev_bytes = image_bytes
        self.consecutive_duplicates = 0

        if self.has_seen_image(info, image_bytes):
            return {
                "status": "skipped_existing",
                "done": False,
                "md5": md5,
                "consecutive_duplicates": 0,
                "same_limit": self.same_limit,
                "total_pages": len(self.workspace.list_pages()),
                "saved_in_session": self.saved_in_session,
            }

        self.seen_md5s.add(md5)
        page_filename = f"page_{self.next_idx:04d}{ext}"
        out_path = self.workspace.pages_dir / page_filename
        atomic_write_bytes(out_path, image_bytes)
        self.seen_signatures.append((info["signature"], out_path))
        self.next_idx += 1
        self.saved_in_session += 1

        return {
            "status": "saved",
            "done": False,
            "page_name": page_filename,
            "md5": md5,
            "consecutive_duplicates": 0,
            "same_limit": self.same_limit,
            "total_pages": len(self.workspace.list_pages()),
            "saved_in_session": self.saved_in_session,
        }


def run_mac_capture(
    workspace: BookWorkspace,
    direction: DirectionType = "left",
    delay: float = 1.2,
    max_pages: int = 1000,
    same_limit: int = 3,
    display: int = 1,
    countdown: int = 5,
    resume: bool = True,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    app_name = detect_kindle_app_name()
    tracker = PageIngestTracker(workspace, same_limit=same_limit, resume=resume)
    if not resume:
        meta = workspace.load_metadata()
        meta.capture_complete = False
        workspace.save_metadata(meta)
    reached_end = False

    caffeinate_proc = subprocess.Popen(
        ["caffeinate", "-di"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        activate_kindle_app(app_name)
        for remaining in range(countdown, 0, -1):
            if stop_event and stop_event.is_set():
                return {"stopped": True, "saved_pages": tracker.saved_in_session}
            if progress_cb:
                progress_cb(
                    {
                        "phase": "countdown",
                        "message": f"Chuyển sang cửa sổ {app_name} (Full Screen)... bắt đầu sau {remaining}s",
                        "done": tracker.saved_in_session,
                        "total": max_pages,
                    }
                )
            time.sleep(1.0)

        activate_kindle_app(app_name)
        time.sleep(0.4)

        while tracker.saved_in_session < max_pages:
            if stop_event and stop_event.is_set():
                if progress_cb:
                    progress_cb(
                        {
                            "phase": "stopped",
                            "message": f"Đã dừng chụp theo yêu cầu (đã lưu {tracker.saved_in_session} trang mới).",
                            "done": tracker.saved_in_session,
                            "total": max_pages,
                        }
                    )
                return {
                    "stopped": True,
                    "saved_pages": tracker.saved_in_session,
                    "total_pages": len(workspace.list_pages()),
                }

            img_bytes = capture_screen_bytes(display=display)
            result = tracker.ingest(img_bytes, ext=".png")

            if result["status"] == "saved":
                if progress_cb:
                    progress_cb(
                        {
                            "phase": "capturing",
                            "message": f"Đã chụp {result['page_name']} (tổng {result['total_pages']} trang)",
                            "done": tracker.saved_in_session,
                            "total": max_pages,
                            "latest_page": result["page_name"],
                        }
                    )
                if tracker.saved_in_session >= max_pages:
                    break
            elif result["status"] == "skipped_existing":
                if progress_cb:
                    progress_cb(
                        {
                            "phase": "capturing",
                            "message": f"Đang lướt qua trang đã có (hiện {result['total_pages']} trang)...",
                            "done": tracker.saved_in_session,
                            "total": max_pages,
                        }
                    )
            else:
                if progress_cb:
                    progress_cb(
                        {
                            "phase": "duplicate_check",
                            "message": (
                                f"Ảnh trùng vùng nội dung ({result['consecutive_duplicates']}/{same_limit})..."
                            ),
                            "done": tracker.saved_in_session,
                            "total": max_pages,
                        }
                    )
                if result["done"]:
                    if tracker.saved_in_session < 2 and len(workspace.list_pages()) < 2 and max_pages > 1:
                        raise RuntimeError(
                            "Trang sách không thay đổi sau nhiều lần lật liên tiếp ngay từ đầu. "
                            "Hãy kiểm tra: (1) Đã cấp quyền Accessibility cho Terminal/IDE chưa, "
                            "(2) Cửa sổ Kindle có đang mở trang đọc không, hoặc (3) Sách đã ở trang cuối."
                        )
                    reached_end = True
                    break

            send_page_turn_key(direction=direction, app_name=app_name)
            time.sleep(max(0.3, delay))

        if reached_end:
            meta = workspace.load_metadata()
            meta.capture_complete = True
            workspace.save_metadata(meta)

        return {
            "stopped": False,
            "reached_end": reached_end,
            "saved_pages": tracker.saved_in_session,
            "total_pages": len(workspace.list_pages()),
        }
    finally:
        caffeinate_proc.terminate()
        try:
            caffeinate_proc.wait(timeout=2)
        except Exception:
            caffeinate_proc.kill()
