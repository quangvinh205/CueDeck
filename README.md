# CueDeck

CueDeck là ứng dụng Windows để tải video, tạo và chỉnh phụ đề tiếng Việt, rồi xuất MP4. Bạn có thể nhập video từ liên kết hoặc từ máy, dán SRT có sẵn, chỉnh phụ đề trên khung xem trước và thêm giọng đọc tiếng Việt.

![Bàn dựng CueDeck với khung xem trước và kịch bản Vietsub](docs/screenshots/workbench.png)

<details>
<summary>Xem giao diện trên màn hình hẹp</summary>

<img src="docs/screenshots/mobile.png" width="360" alt="Giao diện CueDeck ở chiều rộng 430 px">

</details>

## Cài đặt trên Windows

Cần **Python 3.12**, **FFmpeg** và **FFprobe**. Thêm FFmpeg và FFprobe vào PATH để CueDeck có thể đọc, chuyển đổi và xuất video. Mở PowerShell tại thư mục chứa `start.bat`, rồi chạy các lệnh sau để cài thư viện cho trình chỉnh và bộ tải.

```powershell
py -3.12 -m venv .venv-editor
.\.venv-editor\Scripts\python.exe -m pip install -r requirements-editor.txt
py -3.12 -m venv .venv-download
.\.venv-download\Scripts\python.exe -m pip install -r requirements-download.txt
```

Lần đầu nhận diện lời thoại, Faster-Whisper sẽ tải mô hình đã chọn. Nếu máy không có CUDA/cuDNN, chọn **cpu** trong **Nhận diện tiếng nói**. Bộ tải Douyin có thể dùng Edge, Chrome hoặc Chromium của Playwright. Một số liên kết YouTube cần Node.js. Nếu muốn dùng giọng VieNeu, cài thêm gói `vieneu` trong môi trường editor.

## Hai cách khởi động

### 1. Dùng tệp khởi động

Bấm đúp `start.bat` trong File Explorer. Nếu đang ở PowerShell tại thư mục CueDeck, bạn có thể chạy cùng tệp bằng lệnh `.\start.bat`. Tệp này tự chọn hai môi trường Python đã cài ở trên. Bạn có thể trỏ tới môi trường khác qua `VINI_EDITOR_PYTHON` và `VINI_DOWNLOAD_PYTHON`.

### 2. Chạy trực tiếp bằng Python trong PowerShell

Mở PowerShell tại thư mục CueDeck. Chỉ định Python của bộ tải trước khi chạy ứng dụng bằng Python của môi trường editor.

```powershell
$env:VINI_DOWNLOAD_PYTHON = (Resolve-Path '.\.venv-download\Scripts\python.exe').Path
$env:GRADIO_ANALYTICS_ENABLED = 'False'
.\.venv-editor\Scripts\python.exe -u -X utf8 .\src\app.py
```

CueDeck mở trình duyệt ở [127.0.0.1:7861](http://127.0.0.1:7861/) theo mặc định. Nếu trình duyệt chưa tự mở, truy cập địa chỉ này bằng tay. Giữ cửa sổ lệnh mở trong lúc sử dụng và nhấn **Ctrl+C** khi muốn tắt app. Nếu cổng 7861 đang bận, đặt `$env:VINI_PORT = '7862'` trước khi chạy, rồi mở địa chỉ có cổng 7862.

## Nhập video

- **Từ liên kết.** Dán liên kết hoặc nội dung chia sẻ có một liên kết vào ô **Link video**. Nếu nhập bằng tay, nhấn **Enter** hoặc **Tải video**. CueDeck hỗ trợ Douyin, TikTok, YouTube, Facebook, Instagram và Bilibili. Chọn chất lượng tải trong mục **Chất lượng**.
- **Từ máy.** Mở **Video nguồn và tùy chọn → Video**, rồi chọn **Mở file** hoặc dán đường dẫn video vào tab **Đường dẫn**. Video sẽ hiện trong **Khung xem trước**.
- Nếu trang yêu cầu đăng nhập, mở **Lịch sử tải và phiên truy cập → Phiên truy cập khi nguồn yêu cầu**, lưu cookie cho đúng nền tảng rồi bấm **Thử tải lại**. Bạn có thể tải thêm video trong lúc chỉnh kịch bản và bấm **Chuyển sang video này** khi muốn đổi video đang dựng.

## Tạo và duyệt phụ đề

1. Trong **Video nguồn và tùy chọn**, chọn ngôn ngữ nhận diện và chế độ ở **Dịch AI** nếu cần. Có thể dùng Google Dịch không cần khóa API, hoặc chọn Gemini, Ollama hay API tương thích Chat Completions theo cấu hình của bạn.
2. Bấm **Tạo Vietsub để chỉnh** để nhận diện và dịch lời thoại. Tiến độ dịch hiển thị số câu đã xử lý theo từng câu hoặc từng lô. Nếu đã có SRT, dán trực tiếp vào **Duyệt kịch bản** sau khi nhập video.
3. Sửa câu chữ và mốc thời gian trong **Kịch bản Vietsub**. Phát hoặc tua video để đối chiếu. Mở **Vị trí, cỡ chữ và định dạng** để chỉnh màu, cỡ chữ, độ rộng và viền. CueDeck báo số câu có nguy cơ sát mép ngang để bạn chỉnh trước khi xuất.
4. Nếu video gốc đã có chữ, mở tab **Vùng che** để bật và chọn kiểu che. Có thể chọn **Blur** hoặc thanh đen, nhập tọa độ và kích thước, hoặc kéo vùng che trực tiếp trong khung xem trước.

## Nghe thử và lồng tiếng

Chọn giọng trong **Giọng đọc**. Mở **Chỉnh từng câu và nghe thử** trong **Duyệt kịch bản**, nhập số câu rồi bấm **Mở câu**. Sau khi chỉnh lời, mốc thời gian hoặc tốc độ, bấm **Tạo/nghe thử phương án**. Bấm **Áp dụng phương án đã nghe thử** để lưu phương án vào kịch bản.

Bấm **Tạo/kiểm tra tất cả · thử lại các câu lỗi** để xem tiến độ theo số câu và phát hiện lời đọc dài hơn thời gian hiển thị. Khi xuất, bật **Xuất kèm giọng đọc theo kịch bản đã duyệt** nếu muốn thêm lời thuyết minh.

## Xuất video và phụ đề

Mở **Tùy chọn xuất video**, chọn định dạng rồi bấm **Xuất video Vietsub**.

- **Hardsub** khắc phụ đề vào hình ảnh theo vị trí và kiểu chữ đã chỉnh.
- **Softsub** nhúng phụ đề thành một track trong MP4 để có thể bật hoặc tắt trong trình phát hỗ trợ.
- **Chỉ xuất file phụ đề** tạo các tệp SRT và ASS.
- **Chỉ xuất bản xem thử 12 giây · 480p** để kiểm tra nhanh trước khi xuất toàn bộ.

Phát MP4 trong **Xem video** hoặc mở **Tải kết quả** để lấy tệp phụ đề và âm thanh có sẵn.

## Tệp lưu trên máy

- `Downloads/` chứa video tải về.
- `output/` chứa dự án, video xuất và các tệp phụ đề.
- `data/` chứa lịch sử tải, thiết lập, khóa API và cookie nếu bạn lưu trong app.
- `temp/` chứa tệp xử lý trung gian.

CueDeck chạy trên localhost cho một người dùng. Các thư mục chứa dữ liệu, video và kết quả được loại khỏi Git bằng `.gitignore`. Khi dùng dịch vụ dịch hoặc giọng đọc trực tuyến, nội dung cần xử lý được gửi tới dịch vụ bạn chọn.
