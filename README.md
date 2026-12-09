# CueDeck

[English (US)](README-US.md)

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

### 1. Mở từ File Explorer

Bấm đúp `start.bat` trong thư mục CueDeck.

### 2. Mở từ PowerShell

Mở PowerShell tại thư mục CueDeck và chạy lệnh sau.

```powershell
.\start.bat
```

Tệp `start.bat` tự chọn môi trường Python cho bộ tải và trình chỉnh, rồi tự mở trình duyệt khi CueDeck sẵn sàng ở [127.0.0.1:7861](http://127.0.0.1:7861/). Nếu CueDeck đã chạy, bấm `start.bat` sẽ mở lại trang đang chạy. Giữ cửa sổ lệnh mở trong lúc sử dụng và nhấn **Ctrl+C** khi muốn tắt app. Nếu cổng 7861 đang được ứng dụng khác sử dụng, đặt `$env:VINI_PORT = '7862'` trước khi chạy trong PowerShell; trang web sẽ tự mở ở cổng mới.

## Nhập video

- **Từ liên kết.** Dán liên kết hoặc nội dung chia sẻ có một liên kết vào ô **Link video**. Nếu nhập bằng tay, nhấn **Enter** hoặc **Tải video**. CueDeck hỗ trợ Douyin, TikTok, YouTube, Facebook, Instagram và Bilibili. Chọn chất lượng tải trong mục **Chất lượng**.
- **Từ máy.** Mở **Thiết lập → Video**, rồi chọn **Mở file** hoặc dán đường dẫn video vào tab **Đường dẫn**. Video sẽ hiện trong **Khung xem trước**.
- Nếu trang yêu cầu đăng nhập, mở **Lịch sử tải và phiên truy cập → Phiên truy cập khi nguồn yêu cầu**, lưu cookie cho đúng nền tảng rồi bấm **Thử tải lại**. Bạn có thể tải thêm video trong lúc chỉnh kịch bản và bấm **Chuyển sang video này** khi muốn đổi video đang dựng.

## Tạo và duyệt phụ đề

Cách dùng nhanh: **chọn video → Tạo Vietsub để chỉnh → đọc và sửa lời → Xuất video Vietsub**. Muốn có thuyết minh, bật **Thêm giọng đọc tiếng Việt vào video** ngay trên kịch bản. Ứng dụng tự kiểm tra giọng khi xuất; không cần kiểm tra riêng. Phần sửa từng câu và các thiết lập nâng cao được gập lại, chỉ mở khi cần.

1. Trong tab **Thiết lập**, chọn ngôn ngữ nhận diện và chế độ ở **Dịch AI** nếu cần. Có thể dùng Google Dịch không cần khóa API, hoặc chọn Gemini, Ollama hay API tương thích Chat Completions theo cấu hình của bạn.
2. Bấm **Tạo Vietsub để chỉnh** để nhận diện và dịch lời thoại. Tiến độ dịch hiển thị số câu đã xử lý theo từng câu hoặc từng lô. Nếu đã có SRT, dán trực tiếp vào **Duyệt kịch bản** sau khi nhập video.
3. Sửa câu chữ và mốc thời gian trong **Kịch bản Vietsub**. Phát hoặc tua video để đối chiếu. Mở **Vị trí, cỡ chữ và định dạng** để chỉnh màu, cỡ chữ, độ rộng và viền. CueDeck báo số câu có nguy cơ sát mép ngang để bạn chỉnh trước khi xuất.
4. Nếu video gốc đã có chữ, mở tab **Vùng che** để bật và chọn kiểu che. Có thể chọn **Blur** hoặc thanh đen, nhập tọa độ và kích thước, hoặc kéo vùng che trực tiếp trong khung xem trước.

## Nghe thử và lồng tiếng

Bản dịch mới tự chia các câu dài thành đoạn tối đa khoảng **18 từ hoặc 100 ký tự**, ưu tiên dấu câu và giữ đủ lời. Với kịch bản đã có, bấm **Chia câu dài thành đoạn ngắn** ngay dưới ô SRT. Mốc thời gian được chia theo số từ trong khung câu gốc; hãy nghe thử để đối chiếu với hình. Thao tác chia đoạn không rút ngắn tổng thời gian đọc. Giọng đọc chỉ gộp các câu ngắn trong giới hạn 18 từ, 100 ký tự và 6 giây. Phụ đề song ngữ giữ tiếng gốc ở mỗi đoạn con.

Thanh **Bàn dựng** đặt chọn giọng, **Kiểm tra giọng đọc**, **Dừng** và **Xuất thử 12 giây · 480p** cạnh nhau. Trạng thái xử lý hiển thị số câu, thời gian chờ và kết quả, kể cả khi bảng kiểm tra chưa trả về. Bấm **Mở video / dự án**, **Dịch AI** hoặc **Nghe thử / âm lượng** để mở thẳng phần cấu hình tương ứng. Lịch sử mặc định bỏ qua clip đã mất tệp trên máy.

Ứng dụng tránh ngắt các cụm thường gặp như “căn phòng”, “không còn” và “một cách”. Với audio chỉ lệch nhẹ, bước tự khớp có thể dời nội bộ tối đa 0,15 giây mỗi đoạn nếu cả chuỗi còn đủ khoảng dư. Mốc phụ đề và giới hạn tốc độ được giữ; bảng ghi rõ phần audio đã dời. Nếu Edge TTS liên tục không trả audio, ứng dụng dừng sớm và hướng dẫn chọn giọng khác, không thử lại toàn bộ kịch bản hoặc tự đổi người đọc.

Cỡ chữ mặc định là **48 trên khung chuẩn 1080p**, tương đương khoảng 21 px ở bản 480p. Có thể chỉnh tại **Vị trí, cỡ chữ và định dạng**. Bộ dịch được chọn ngay trước khi tạo Vietsub; bản nháp miễn phí vẫn cần duyệt lại ý, tên riêng và thuật ngữ. Muốn dùng AI theo ngữ cảnh, chọn chế độ AI và nhập cấu hình của bạn tại **Dịch AI**.

Các bước sau là tùy chọn. Chọn giọng trong **Giọng đọc**. Mở **Sửa từng câu khi cần** bên dưới kịch bản, nhập số câu rồi bấm **Mở câu**, chỉnh nội dung và bấm **Áp dụng câu**. Mở **Kiểm tra và sửa giọng đọc khi cần → Nghe thử và chỉnh thời gian** để chỉnh mốc thời gian hoặc tốc độ, rồi bấm **Tạo bản nghe thử** và **Áp dụng bản nghe thử** nếu muốn lưu phương án.

Bật **Tự khớp tốc độ câu dài** (mặc định bật), rồi bấm **Kiểm tra giọng đọc**. Câu dài được tăng tốc vừa đủ trong giới hạn mặc định **2.0x**, giữ nguyên lời và cao độ; tốc độ riêng bạn chủ động đặt cao hơn vẫn được giữ. Ứng dụng tận dụng khoảng trống trước câu kế tiếp và tự tách lại nhóm đọc quá dài thành các câu gốc trước khi yêu cầu chỉnh tay. Kiểm tra và xuất dùng cùng cách khớp audio. Bảng hiển thị số giây đọc, số giây cho phép, tốc độ thực dùng và cách xử lý; nhóm câu chưa đạt nằm trên cùng. Bấm vào dòng để mở câu, chỉnh lời hoặc thời gian rồi kiểm tra lại. Các dòng đọc chung được ghi rõ số câu trong bảng.

Khi xuất, bật **Thêm giọng đọc tiếng Việt vào video** để thêm lời thuyết minh. Nếu vẫn còn câu quá dài hoặc tạo audio lỗi, app ở lại **Duyệt kịch bản** và hiện bảng cần xử lý, không cắt lời để ép xuất. Tắt tùy chọn này sẽ xuất video không kèm giọng đọc tiếng Việt.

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
