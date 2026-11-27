# 🎬 Auto Cut Video AI — v0.1 Beta

**Auto Cut Video AI** là phần mềm dựng và cắt lọc video tự động trên Windows (Electron + Python + PyTorch Whisper + Hybrid AI), hỗ trợ loại bỏ khoảng lặng/nói vấp thông minh, tự động ghép B-Roll theo ngữ cảnh, tạo phụ đề, thiết kế thumbnail và xuất dự án đa nền tảng NLE.

---

## ✨ Tính Năng Nổi Bật (v0.1 Beta)

1. **🎙️ Nhận Diện Giọng Nói Nguyên Văn 3 Tầng (Verbatim ASR)**:
   - Tích hợp **OpenAI Whisper (`large-v3-turbo`)** chạy hoàn toàn Offline trên GPU/CPU.
   - Cơ chế khôi phục câu nói vấp/lặp bị Whisper gộp chữ và tự động quét khoảng lặng có sóng âm giọng nói, đảm bảo hiển thị **100% câu thoại** trong Transcript.
2. **🧠 Hybrid AI Cắt Lọc Thông Minh (Local NLP + Cloud AI)**:
   - Kết hợp phân tích Local NLP + **Bộ từ điển Guard Words tiếng Việt** (bảo vệ các từ láy, điệp từ tu từ biểu cảm như *"rất rất"*, *"ngày càng"*, *"xanh xanh"*, *"người người"*...) với **Google Gemini** (hỗ trợ đầy đủ các mô hình + xoay vòng API Key chống 429) và **Ollama Local**.
   - Tự động giữ khoảng đệm đuôi từ (`56ms – 200ms`) và micro-fade âm thanh tránh bị cắt gắt mất âm cuối.
3. **🎞️ Tự Động Ghép B-Roll Thông Minh**:
   - Đọc nội dung kịch bản Transcript và phân tích khung hình B-Roll (Vision AI / OpenCLIP) để đề xuất và chèn B-Roll đúng ngữ cảnh, hỗ trợ xem trước trực tiếp trên NLE Timeline đa track.
4. **⚡ Video Proxy & Filmstrip Timeline Cho File 4K**:
   - Tự động sinh file Proxy nhẹ bằng FFmpeg (ưu tiên NVENC/QSV, fallback CPU) kèm **Filmstrip Thumbnail** giúp tua/xem trước mượt mà trên timeline, tự động ánh xạ về **file gốc 4K** chuẩn từng khung hình khi xuất dự án.
5. **💻 Điều Phối Phần Cứng AI (NPU / DirectML / CUDA)**:
   - Tự động nhận diện và tận dụng phần cứng: **Qualcomm NPU (`QNN`) → Intel NPU (`OpenVINO`) → DirectML GPU → NVIDIA CUDA → CPU**.
6. **🎬 Xuất Dự Án Sang Phần Mềm Edit (NLE Export)**:
   - Xuất **Wondershare Filmora (`.wfp`)**, **CapCut Desktop Draft**, và **Adobe Premiere Pro / DaVinci Resolve (`.xml`)**.
   - Giữ nguyên **100% Media Library** (A-Roll và toàn bộ B-Roll), tôn trọng chế độ **Preview cắt** (xuất bản đã cắt hoặc giữ nguyên video gốc kèm B-Roll).
7. **📝 Phụ Đề & Thumbnail Editor**:
   - Hỗ trợ sửa trực tiếp từng từ/câu trong Transcript, tìm & thay thế hàng loạt, xuất `.srt`, render video kèm phụ đề và tạo ảnh Thumbnail `.png`.

---

## 📦 Hướng Dẫn Tải Về & Cài Đặt (Offline Đầy Đủ)

Bộ cài đặt **v0.1 Beta** đã **đóng gói sẵn toàn bộ Python Runtime, FFmpeg và Model AI Whisper `large-v3-turbo`**, cài xong là dùng được ngay không cần cài thêm Python hay tải model thủ công.

1. Truy cập trang phát hành chính thức: 👉 [**Releases — Auto Cut Video AI**](https://github.com/ducdinh98/Auto-Cut-Video-AI/releases/latest)
2. Tải về **tất cả** các file cài đặt sau vào **CÙNG MỘT THƯ MỤC**:
   - `AutoCut-AI-Setup-0.1-beta.exe`
   - Toàn bộ các file dữ liệu `AutoCut-AI-Setup-0.1-beta-1.bin`, `AutoCut-AI-Setup-0.1-beta-2.bin`, ... *(do giới hạn dung lượng 2 GB/file của GitHub Releases)*
   - *(Khuyến nghị kiểm tra mã băm trong `SHA256SUMS.txt` nếu cần xác thực toàn vẹn file)*
3. **Không cần giải nén bằng WinRAR/7-Zip** — chỉ cần để file `.exe` và tất cả file `.bin` nằm cùng một thư mục rồi **nhấp đúp chạy `AutoCut-AI-Setup-0.1-beta.exe`** để cài đặt.

---

## 🛠️ Cấu Trúc Mã Nguồn

- [`src/main/`](src/main): Tiến trình chính Electron (`main.js`, `preload.js`) và cầu nối IPC / Premiere XML.
- [`src/backend/`](src/backend): Backend xử lý AI & Video (`audio_processor.py`, `nlp_processor.py`, `llm_processor.py`, `broll_processor.py`, `video_processor.py`, `nle_exporter.py`, `subtitle_processor.py`, `hardware_dispatcher.py`).
- [`dist/`](dist): Giao diện React đã build (Light/Dark theme, NLE Timeline, Transcript & Cut Editor).
- [`installer/AutoCut-AI-Setup.iss`](installer/AutoCut-AI-Setup.iss): Script Inno Setup 6 tạo bộ cài đặt Windows đa phần.
