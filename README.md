# 🎬 Auto Cut Video AI — v0.3.6-peta

**Auto Cut Video AI** là phần mềm dựng, cắt lọc và ghép B-Roll video tự động bằng AI trên Windows (Electron + Python + Faster-Whisper + ONNX Runtime + Hybrid AI), tối ưu tự động cho mọi cấu hình máy (NVIDIA CUDA/NVENC, Intel QSV, AMD AMF, NPU, DirectML và CPU đa luồng).

---

## ✨ Nâng Cấp & Tính Năng Nổi Bật (`v0.3.6-peta`)

1. **⚡ Auto Hardware Detection & 1-Frame GPU Probe**:
   - Tự động nhận diện GPU/CPU/RAM/VRAM trên mọi máy Windows mới và test encode thực tế bằng 1 khung hình `256×256` (`NVENC` / `QSV` / `AMF` / `x264`).
   - Tự chọn `float16` / `int8_float16` trên CUDA hoặc `int8` đa luồng trên CPU — chạy mượt ngay cả trên máy không có card NVIDIA.
2. **🎙️ Whisper Verbatim Engine (`BatchedInferencePipeline`) + Silero VAD v6 + Post-ASR Proofreader**:
   - Tích hợp sẵn mô hình **Faster-Whisper `large-v3-turbo` (CTranslate2)** + **Silero VAD v6**, giải mã song song theo lô trên GPU CUDA (`batch_size` tự động theo VRAM, giới hạn đảo nói <= 22s).
   - Tự động sửa lỗi đồng âm tiếng Anh/thuật ngữ công nghệ sau ASR (`max setting`, `Predator`, `MiniLED`, `Dual Mode`, `USB-C`...) mà vẫn giữ nguyên timestamp từng từ.
3. **✂️ NLP Cắt Vấp Thông Minh Theo Ngữ Cảnh & Khớp Mờ Âm Tiết**:
   - Phân tách từ ấp úng thuần túy (*ừ, ờ, ừm...*) với tiểu từ ngữ cảnh (*à, dạ, vâng, nhỉ, nhá...*) theo khoảng nghỉ âm học để không cắt oan cuối câu tự nhiên.
   - Bắt gọn pha nói vấp giữa từ hoặc viết tắt đồng âm (`ABS -> Abyssal Black`, `Aero -> AeroBlade 3D`) kèm từ điển **Guard Words tiếng Việt** bảo vệ từ láy & câu đối lập.
4. **🧠 Hybrid LLM 2 Chiều & Chế Độ Offline Tuyệt Đối**:
   - Tôn trọng 100% lựa chọn **AI Local + Ollama Offline** (tuyệt đối không tự gửi dữ liệu lên Cloud).
   - Hỗ trợ khôi phục 2 chiều (`restore_ranges`), sửa từ (`word_fixes`) và kiểm chứng câu nháp diễn đạt lại (`replaced_by_id`) với Google Gemini, OpenAI & Ollama.
5. **🎞️ B-Roll Đa Lĩnh Vực + Gộp Lô 5 Clip Gemini + CLIP ONNX Offline**:
   - Tích hợp sẵn **CLIP ViT-B-32 ONNX (INT8)** chạy 100% Offline trên mọi máy mà không cần cài Ollama, kết hợp chấm điểm độ nét Laplacian tránh khung rung/mờ đầu clip.
   - Gộp 5 tấm Contact Sheet 2×2 vào mỗi request Gemini Vision (giảm 80% lượt gọi API, hạn chế lỗi 429) và hỗ trợ ghép ngữ cảnh đa lĩnh vực (Công nghệ, Ẩm thực, Du lịch, Vlog, Nội thất, Văn phòng, Mỹ phẩm, Thời trang, Thể thao...).
6. **🎧 Khử Ồn Mạng Nơ-Ron RNNoise & Chuẩn Âm EBU R128**:
   - Tích hợp model mạng nơ-ron `RNNoise` (`bd.rnnn` qua FFmpeg `arnndn`) giúp lọc tạp âm quạt gió/nền mà vẫn giữ độ ấm giọng nói.
7. **🖥️ Giao Diện Pro NLE Timeline & Kéo Thả Đa Media**:
   - Thanh NLE Scrubber + Filmstrip, khóa cuộn thông minh khi quay lại chỉnh sửa vùng cắt cũ, chọn hàng loạt bằng `Shift` / `Ctrl` / quét chuột / `▤ Chọn câu`, kéo thả nhiều video/audio/thư mục cùng lúc.
8. **🎬 Xuất Dự Án Sang Phần Mềm Edit (NLE Export)**:
   - Xuất trực tiếp **Adobe Premiere Pro / DaVinci Resolve (`.xml`)**, **CapCut Desktop Draft** và **Wondershare Filmora (`.wfp`)**.

---

## 📦 Hướng Dẫn Tải Về & Cài Đặt (Offline Đầy Đủ)

Bộ cài đặt **`v0.3.6-peta`** đã **đóng gói sẵn Python Runtime, FFmpeg, Faster-Whisper `large-v3-turbo` (CTranslate2), Silero VAD v6, CLIP ViT-B-32 ONNX và RNNoise** — cài xong là dùng ngay (đã loại bỏ các model PyTorch trùng lặp giúp bộ cài gọn hơn ~4.7 GB).

1. Truy cập trang phát hành chính thức: 👉 [**Releases — Auto Cut Video AI**](https://github.com/ducdinh98/Auto-Cut-Video-AI/releases/latest)
2. Tải về **tất cả** các file cài đặt của bản **`v0.3.6-peta`** vào **CÙNG MỘT THƯ MỤC**:
   - `AutoCut-AI-Setup-0.3.6-peta.exe`
   - Toàn bộ các file dữ liệu `AutoCut-AI-Setup-0.3.6-peta-1.bin`, `AutoCut-AI-Setup-0.3.6-peta-2.bin`, ... *(do giới hạn dung lượng 2 GB/file của GitHub Releases)*
   - *(Có thể đối chiếu mã băm trong `SHA256SUMS.txt` để xác thực toàn vẹn file)*
3. **Không cần giải nén bằng WinRAR/7-Zip** — chỉ cần để file `.exe` và tất cả file `.bin` nằm cùng một thư mục rồi **nhấp đúp chạy `AutoCut-AI-Setup-0.3.6-peta.exe`** để cài đặt.

---

## 🛠️ Cấu Trúc Mã Nguồn

- [`src/main/`](src/main): Tiến trình chính Electron (`main.js`, `preload.js`) và cầu nối IPC.
- [`src/backend/`](src/backend): Backend xử lý AI & Video (`audio_processor.py`, `proofread_processor.py`, `nlp_processor.py`, `llm_processor.py`, `broll_processor.py`, `onnx_vision_engine.py`, `video_processor.py`, `nle_exporter.py`, `subtitle_processor.py`, `hardware_dispatcher.py`, `cache_utils.py`).
- [`dist/`](dist): Giao diện React đã build (Light/Dark theme, Pro NLE Timeline, Transcript & B-Roll Editor).
- [`installer/AutoCut-AI-Setup.iss`](installer/AutoCut-AI-Setup.iss): Script Inno Setup 6 tạo bộ cài đặt Windows đa phần.
