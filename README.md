# CueDeck

**Tải video, chỉnh Vietsub và xuất MP4 trong cùng một bàn dựng.** CueDeck chạy trên Windows và kết hợp bộ tải của Down_vd với trình chỉnh phụ đề của Sub_video.

![Bàn dựng CueDeck với video mẫu và kịch bản Vietsub](docs/screenshots/workbench.png)

*Ảnh chụp CueDeck với video và phụ đề minh họa.*

<details>
<summary>Xem giao diện trên màn hình hẹp</summary>

<img src="docs/screenshots/mobile.png" width="360" alt="Giao diện CueDeck ở chiều rộng 430 px">

</details>

## Bắt đầu

1. **Mở app.** Bấm đúp `start.bat` và giữ cửa sổ lệnh mở trong lúc tải hoặc xuất video. CueDeck mặc định chạy tại `http://127.0.0.1:7861/`.
2. **Nhập video.** Dán link vào **Link video** để bắt đầu tải tự động. Nếu gõ link, nhấn Enter hoặc **Tải video**. Để dùng file có sẵn, mở **Video nguồn và tùy chọn → Video**.
3. **Tạo và chỉnh Vietsub.** Bấm **Tạo Vietsub để chỉnh** để nhận diện lời thoại và dịch. Trong **Duyệt kịch bản**, sửa lời và mốc thời gian trong SRT, rồi chỉnh vị trí và cỡ chữ trên video xem trước. Bạn cũng có thể dán SRT có sẵn.
4. **Xuất kết quả.** Bấm **Xuất video Vietsub**. Xem MP4 ở **Xem video** và lấy các tệp phụ đề ở **Tải kết quả**. Mặc định giữ âm thanh gốc. Muốn thêm thuyết minh tiếng Việt, bật **Lồng tiếng** trong phần **Giọng đọc**.

CueDeck nhận link từ Douyin, TikTok, YouTube, Facebook, Instagram và Bilibili. Nếu nguồn yêu cầu cookie, mở **Lịch sử tải và phiên truy cập → Phiên truy cập khi nguồn yêu cầu**, lưu cookie cho đúng nền tảng và bấm **Thử tải lại**. Khi đang chỉnh một video, bạn có thể tải video khác rồi bấm **Chuyển sang video này** lúc muốn đổi nguồn.

## Cài đặt trên Windows

Cần **Python 3.12**, **FFmpeg** và **FFprobe** trong PATH. Mở PowerShell tại thư mục repo để tạo hai môi trường Python và chạy CueDeck.

```powershell
py -3.12 -m venv .venv-editor
.\.venv-editor\Scripts\python.exe -m pip install -r requirements-editor.txt
py -3.12 -m venv .venv-download
.\.venv-download\Scripts\python.exe -m pip install -r requirements-download.txt
.\start.bat
```

- Lần đầu nhận diện giọng nói, Faster-Whisper sẽ tải model nếu chưa có. Chọn **cpu** trong **Nhận diện tiếng nói** nếu máy chưa có CUDA/cuDNN.
- Bộ tải Douyin có thể dùng Edge, Chrome hoặc Chromium của Playwright. Một số link YouTube cần Node.js.
- Giọng VieNeu cần cài thêm gói `vieneu` vào môi trường editor. Đổi cổng bằng `VINI_PORT` nếu cổng 7861 đang bận.
- Có thể chỉ định hai môi trường Python qua `VINI_EDITOR_PYTHON` và `VINI_DOWNLOAD_PYTHON`.

## Video và dữ liệu

- `Downloads/` chứa video đã tải. `output/` chứa MP4 xuất, phụ đề và dự án có thể mở lại.
- `data/` chứa dữ liệu và thiết lập cục bộ, gồm cookie hoặc cấu hình API nếu bạn lưu trong app. Nhập lại các thiết lập này trong CueDeck khi chuyển từ app cũ.
- `temp/` chứa tệp xử lý trung gian. Quy tắc trong `.gitignore` loại trừ các thư mục dữ liệu, video, kết quả xuất và tệp tạm khỏi repo.

CueDeck phục vụ một người dùng trên localhost.

Giao diện sử dụng các thành phần CSS của [Tabler UI 1.7.3](https://github.com/tabler/tabler/releases/tag/%40tabler%2Fcore%401.7.3), được lưu trong repo cùng giấy phép MIT.
