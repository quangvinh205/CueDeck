# CueDeck

[Tiếng Việt](README.md)

CueDeck is a Windows app for downloading videos, creating and editing Vietnamese subtitles, and exporting MP4 files. Open a video from a link or from your computer, paste an existing SRT file, adjust subtitles in the video preview, or add Vietnamese narration.

![CueDeck editor with a video preview and Vietnamese subtitle script](docs/screenshots/workbench.png)

<details>
<summary>View the interface on a narrow screen</summary>

<img src="docs/screenshots/mobile.png" width="360" alt="CueDeck at a viewport width of 430 pixels">

</details>

## Install on Windows

Install **Python 3.12**, **FFmpeg**, and **FFprobe**. Add FFmpeg and FFprobe to your PATH so CueDeck can read, convert, and export videos. Open PowerShell in the folder that contains `start.bat` and install the dependencies for the editor and downloader.

```powershell
py -3.12 -m venv .venv-editor
.\.venv-editor\Scripts\python.exe -m pip install -r requirements-editor.txt
py -3.12 -m venv .venv-download
.\.venv-download\Scripts\python.exe -m pip install -r requirements-download.txt
```

Faster-Whisper downloads the selected model the first time you transcribe a video. If your computer does not have CUDA/cuDNN, select **cpu** under **Nhận diện tiếng nói** (Speech recognition). The Douyin downloader can use Edge, Chrome, or Playwright Chromium. Some YouTube links require Node.js. To use VieNeu voices, install the `vieneu` package in the editor environment.

## Two ways to start CueDeck

### 1. From File Explorer

Double-click `start.bat` in the CueDeck folder.

### 2. From PowerShell

Open PowerShell in the CueDeck folder and run the following command.

```powershell
.\start.bat
```

The launcher selects the Python environments for the downloader and editor. CueDeck opens [127.0.0.1:7861](http://127.0.0.1:7861/) in your browser by default. If the browser does not open automatically, visit that address. Keep the terminal window open while you work and press **Ctrl+C** to stop the app. If port 7861 is in use, set `$env:VINI_PORT = '7862'` before launching from PowerShell, then open [127.0.0.1:7862](http://127.0.0.1:7862/).

## Import a video

- **From a link.** Paste a video URL or shared text containing one URL into **Link video**. If you type the link, press **Enter** or click **Tải video** (Download video). CueDeck supports Douyin, TikTok, YouTube, Facebook, Instagram, and Bilibili. Set the download quality under **Chất lượng** (Quality).
- **From your computer.** Open **Video nguồn và tùy chọn → Video** (Source video and options → Video), then select **Mở file** (Open file) or paste a video path into **Đường dẫn** (Path). The video appears in **Khung xem trước** (Preview).
- If the platform requires a login, open **Lịch sử tải và phiên truy cập → Phiên truy cập khi nguồn yêu cầu** (Download history and sessions → Sessions for sources that require login). Save cookies for that platform and click **Thử tải lại** (Retry download). You can download another video while editing, then click **Chuyển sang video này** (Switch to this video) when you are ready to use it.

## Create and review subtitles

1. Open **Video nguồn và tùy chọn** (Source video and options) to choose the speech recognition language and a translation mode under **Dịch AI** (AI translation). You can use Google Translate without an API key or configure Gemini, Ollama, or a Chat Completions-compatible API.
2. Click **Tạo Vietsub để chỉnh** (Create Vietnamese subtitles) to transcribe and translate the dialogue. CueDeck reports translation progress as it processes lines or batches. If you already have an SRT file, import the video and paste the SRT into **Duyệt kịch bản** (Review script).
3. Edit the subtitle text and timestamps in **Kịch bản Vietsub** (Vietnamese subtitle script). Play or seek through the video to check the timing. Open **Vị trí, cỡ chữ và định dạng** (Position, font size, and formatting) to adjust the color, size, width, and outline. CueDeck identifies subtitle lines that may run too close to the sides of the frame.
4. To cover existing text in the video, open **Vùng che** (Mask), enable a mask, and choose blur or a black bar. Enter the position and size or drag the mask in the preview.

## Preview and add narration

Choose a voice under **Giọng đọc** (Voice). In **Duyệt kịch bản** (Review script), open **Chỉnh từng câu và nghe thử** (Edit and preview individual lines), enter a line number, and click **Mở câu** (Open line). Edit the text, timing, or speed, then click **Tạo/nghe thử phương án** (Generate and preview). Click **Áp dụng phương án đã nghe thử** (Apply previewed version) to save it to the script.

Click **Tạo/kiểm tra tất cả · thử lại các câu lỗi** (Generate and check all lines) to see how many lines have been checked and find narration that runs longer than its subtitle. To include narration in the exported video, enable **Xuất kèm giọng đọc theo kịch bản đã duyệt** (Export with narration from the reviewed script).

## Export video and subtitles

Open **Tùy chọn xuất video** (Export options), select a format, and click **Xuất video Vietsub** (Export video with Vietnamese subtitles).

- **Hardsub** burns subtitles into the video using the position and style you selected.
- **Softsub** adds a subtitle track to the MP4 so viewers can turn it on or off in a compatible player.
- **Chỉ xuất file phụ đề** (Export subtitle files only) produces SRT and ASS files.
- **Chỉ xuất bản xem thử 12 giây · 480p** (Export a 12-second preview at 480p) lets you check a short sample before exporting the full video.

Play the MP4 under **Xem video** (Watch video), or open **Tải kết quả** (Download results) to get the subtitle files and any available audio.

## Files stored on your computer

- `Downloads/` contains downloaded videos.
- `output/` contains projects, exported videos, and subtitle files.
- `data/` contains download history, settings, and any API keys or cookies you save in the app.
- `temp/` contains intermediate files.

CueDeck runs on localhost for a single user. Git ignores the local data, video, and output folders. If you use an online translation or voice service, CueDeck sends the content needed for that task to the service you select.
