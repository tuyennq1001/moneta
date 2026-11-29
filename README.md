# 📚 Moneta — Kindle to EPUB (macOS & Kindle Web)

Công cụ xuất sách cá nhân từ **Kindle trên Web (`read.amazon.co.jp` / `read.amazon.com`)** và **Amazon Kindle trên Mac** ra định dạng **`.epub` chuẩn EPUB 3** (tương thích trực tiếp với **Apple Books** và **Amazon Send to Kindle**), hỗ trợ:

- **2 chế độ xuất sách**:
  1. **Nguyên bản (Không dịch)**: OCR độ chính xác cao, tự lọc sạch Furigana (chữ ruby tiếng Nhật), tự nối câu gãy qua ranh giới trang, giữ ảnh bìa + hình minh họa/biểu đồ + bảng biểu HTML.
  2. **Chỉ bản dịch 1 ngôn ngữ (`Tiếng Việt`, `Tiếng Anh`, ...)**: Dịch mượt theo ngữ cảnh từng chương trên văn bản đã ghép hoàn chỉnh câu (giữ nguyên đại từ xưng hô, dịch cả tiêu đề chương và bảng biểu).
- **Hỗ trợ song song 2 nền tảng AI**:
  - **OpenAI API** (mặc định `gpt-6-luna` với `reasoning={"effort": "none"}` tối ưu tốc độ & chi phí).
  - **Google Gemini API** (mặc định `gemini-3-flash-preview`).
- **Giao diện Web Dashboard trực quan** (`http://127.0.0.1:8765`) + **Moneta Kindle Bridge** + **CLI đầy đủ**.

> **Lưu ý pháp lý**: Công cụ hoạt động bằng cơ chế chụp trang hiển thị + AI Vision OCR phục vụ nhu cầu đọc, tra từ điển và học tập cá nhân hợp pháp đối với sách bạn đã mua. Tuyệt đối không chia sẻ hay phát tán trái phép nội dung có bản quyền.

---

## 1. Khởi chạy nhanh bằng Giao diện Web (Khuyên dùng)

Chạy app bằng một lệnh trong Terminal:

```bash
chmod +x start.sh cli.py
./start.sh
```

Moneta mở app macOS nếu đã build; nếu chưa có app, lệnh chạy Web UI tại **`http://127.0.0.1:8765`**:
1. Bấm **⚙️ Cài đặt API Key & Model** ở góc trái dưới để nhập `OPENAI_API_KEY` hoặc `GEMINI_API_KEY`.
2. Sử dụng **⚡ Chế độ 1-Click Autopilot** ngay đầu trang (khuyên dùng) hoặc tạo dự án thủ công.

---

## ⚡ Chế độ 1-Click Autopilot (Tự động hóa 100%)

Chỉ cần đăng nhập Amazon **1 lần duy nhất**, về sau chỉ cần dán link hoặc chọn sách trên kệ để máy tự chạy khép kín từ đầu đến cuối:

1. Ở khung **⚡ 1-Click Autopilot** trên Web Studio, chọn vùng (`read.amazon.co.jp` hoặc `read.amazon.com`) rồi bấm **🔑 Đăng nhập Amazon (1 lần)**.
2. Cửa sổ Chrome thật sẽ mở trang Kindle Library để bạn tự đăng nhập (an toàn, không lưu mật khẩu vào mã nguồn). Sau khi vào được thư viện sách, cửa sổ tự lưu cookie và đóng lại.
3. Bấm **🔄 Quét kệ sách Kindle** để chọn nhanh sách đã mua, hoặc dán trực tiếp link sách (ví dụ `https://read.amazon.co.jp/?asin=B0873ZP491`) vào ô nhập.
4. Chọn **Nguyên bản** hoặc **Dịch sang Tiếng Việt / Tiếng Anh**, chọn AI Provider rồi bấm **⚡ Xuất Tự Động A → Z**:
   - Công cụ tự chặn lấy ảnh trang gốc sạch qua `URL.createObjectURL` (không dính thanh tiêu đề hay nút lật trang).
   - Tự bóc Tên sách, Tác giả, Ngôn ngữ và Mục lục từ gói metadata của Amazon.
   - Tự chạy OCR lọc Furigana, nối câu gãy qua trang, dịch (nếu chọn) và xuất file `.epub`.

*(Hoặc chạy qua CLI: `python cli.py login --domain read.amazon.co.jp` rồi `python cli.py autopilot --url-or-asin "B0873ZP491" --mode translated --target-lang vi --max-pages 5`)*

### Môi trường Dev

Dev dùng cổng `8766` và thư mục `data-dev/`, tách biệt với dữ liệu production trong `data/`:

```bash
./scripts/build_macos.sh debug
./start.sh --dev
# Hoặc chạy Web UI trực tiếp:
.venv/bin/python cli.py ui --dev
```

Moneta Kindle Bridge mặc định kết nối cổng `8765`. Để dùng với Dev, đổi Server Local trong popup thành `http://127.0.0.1:8766`.

---

## 2. Cách thu thập trang sách

### Cách A: Chụp tự động từ Kindle trên Web (`read.amazon.co.jp` / `read.amazon.com`) — *Khuyên dùng*
1. Mở Chrome truy cập `chrome://extensions/`.
2. Bật **Developer mode (Chế độ dành cho nhà phát triển)** ở góc trên bên phải.
3. Bấm **Load unpacked (Tải tiện ích đã giải nén)** → trỏ vào thư mục [`chrome_extension`](./chrome_extension) trong dự án này.
4. Mở cuốn sách của bạn trên `read.amazon.co.jp` hoặc `read.amazon.com`.
5. Bấm tiện ích **Moneta Kindle Bridge** trên thanh công cụ Chrome:
   - Để thử nhanh 5 trang đầu, đặt **Giới hạn trang = `5`**.
   - Bấm **Bắt đầu chụp tự động** — ảnh từng trang sẽ tự động gửi thẳng về giao diện Web Studio và tự dừng khi hết sách!

### Cách B: Chụp tự động từ ứng dụng `Amazon Kindle.app` trên macOS
Cấp 2 quyền hệ thống cho ứng dụng Terminal (hoặc Cursor / VS Code / iTerm2 nơi bạn chạy lệnh) trong **System Settings → Privacy & Security**:
- **Screen Recording (Ghi màn hình & âm thanh hệ thống)**: để `screencapture` chụp được nội dung cửa sổ.
- **Accessibility (Trợ năng)**: để tự động bấm phím mũi tên lật trang.

Sau đó mở sách ở chế độ **1 cột (Single Column)** trên `Amazon Kindle`, vào tab **💻 Chụp từ Amazon Kindle Mac** trên giao diện Web và bấm **Chụp thử 5 trang** hoặc **▶ Bắt đầu chụp Kindle Mac**.

---

## 3. Sử dụng qua dòng lệnh CLI (Tùy chọn)

Nếu muốn chạy bằng lệnh trên Terminal (ví dụ chạy thử 5 trang đầu):

```bash
source .venv/bin/activate

# 1. Chụp thử 5 trang đầu từ Kindle Mac (sách Nhật chữ dọc lật sang trái)
python cli.py capture --book-dir ./data/books/demo-book --direction left --max-pages 5

# 2. Chạy OCR + ghép câu gãy (OpenAI gpt-6-luna hoặc Gemini)
python cli.py ocr --book-dir ./data/books/demo-book --provider openai

# 3a. Xuất EPUB nguyên bản gốc (không dịch)
python cli.py build --book-dir ./data/books/demo-book --mode original --title "カエルの楽園" --author "百田尚樹"

# 3b. Hoặc dịch sang Tiếng Việt rồi xuất EPUB
python cli.py translate --book-dir ./data/books/demo-book --target-lang vi --provider openai
python cli.py build --book-dir ./data/books/demo-book --mode translated --target-lang vi --title "Thiên đường loài ếch" --author "Hyakuta Naoki"
```

## Build, kiểm tra và đóng gói

```bash
./scripts/parity_gate.sh
./scripts/release.sh 1.0.1
```

Release tạo gói cục bộ đã ký ad-hoc trong `dist/`; script không đẩy tag hay GitHub Release lên remote.
# moneta
