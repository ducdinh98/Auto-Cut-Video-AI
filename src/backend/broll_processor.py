# -*- coding: utf-8 -*-
import os
import sys
import json
import re
import math
import subprocess
import shutil
import urllib.request
import urllib.error
import base64
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

def resolve_ffmpeg():
    """Tự động tìm kiếm đường dẫn FFmpeg trong hệ thống Windows."""
    import winreg
    possible_bin_dirs = [
        r"C:\ffmeg\bin",
        r"C:\ffmpeg\bin",
        r"C:\Program Files\Auto Cut Video AI\resources\bin",
        os.path.join(os.path.dirname(sys.executable), "..", "bin")
    ]
    for bdir in possible_bin_dirs:
        if bdir and os.path.isdir(bdir):
            if os.path.exists(os.path.join(bdir, "ffmpeg.exe")) and os.path.exists(os.path.join(bdir, "ffprobe.exe")):
                os.environ["PATH"] = os.path.abspath(bdir) + os.pathsep + os.environ.get("PATH", "")
                return True

    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True

    for hive, subkey in [
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment")
    ]:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                path_val, _ = winreg.QueryValueEx(key, "Path")
                for p in path_val.split(";"):
                    p = os.path.expandvars(p.strip())
                    if p and os.path.isdir(p) and (os.path.exists(os.path.join(p, "ffmpeg.exe")) or os.path.exists(os.path.join(p, "ffmpeg"))):
                        os.environ["PATH"] = p + os.pathsep + os.environ["PATH"]
                        if shutil.which("ffmpeg"):
                            return True
        except Exception:
            continue

    user_profile = os.environ.get("USERPROFILE", "")
    winget_packages = os.path.join(user_profile, "AppData", "Local", "Microsoft", "WinGet", "Packages")
    if os.path.isdir(winget_packages):
        for root, dirs, files in os.walk(winget_packages):
            if "ffmpeg.exe" in files and "ffprobe.exe" in files:
                bin_dir = root
                os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
                return True

    return False

resolve_ffmpeg()


def _word_match(keyword, text):
    """
    So khớp từ khóa với ranh giới từ tiếng Việt chuẩn xác.
    Ngăn chặn tuyệt đối các lỗi bắt nhầm chuỗi con (vd: 'ảnh' trong 'cận cảnh', 'lưng' trong 'lưng chừng').
    """
    if not keyword or not text:
        return False
    kw_esc = re.escape(keyword.lower().strip())
    pattern = r"(?<![a-zA-Z0-9à-ỹÀ-Ỹ])" + kw_esc + r"(?![a-zA-Z0-9à-ỹÀ-Ỹ])"
    return bool(re.search(pattern, text.lower(), re.I))


def check_ollama_available():
    """Kiểm tra danh sách mô hình AI Offline đang có trên Ollama (Local GPU)."""
    try:
        req = urllib.request.Request("http://localhost:11434/api/tags")
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        return []


class BRollProcessor:
    """
    Module xử lý B-Roll thông minh thế hệ mới cho Auto Cut Video AI:
    1. Trích xuất thông tin, keyframe & tạo thumbnail nhẹ cho video B-Roll.
    2. Phân tích thị giác AI Đa Phương Thức:
       - Google Gemini Vision Multimodal (Online qua API Key)
       - OpenAI GPT-4o-mini Vision (Online qua API Key)
       - OpenCLIP ViT-B-32 Deep Learning (100% Offline, GPU CUDA / CPU)
    3. Bộ Ghép Nối Ngữ Cảnh Thích Ứng (Adaptive Content-Driven Matcher):
       - Khớp chính xác chủ đề lời thoại (Camera, Màn hình, Mặt lưng, Khung viền, Trên tay, v.v.).
       - Tự động điều chỉnh độ dài B-Roll theo trọn vẹn câu nói / ý diễn đạt của diễn giả.
       - Không ép buộc thời lượng cố định hay khoảng cách cứng nhắc.
    """

    def __init__(self, api_key="", engine="gemini", model="auto"):
        self.raw_api_key = api_key.strip()
        # Hỗ trợ nhập nhiều API Key (phân tách bởi dấu phẩy, chấm phẩy hoặc xuống dòng)
        raw_keys = [re.sub(r'["\'\s]', '', k) for k in re.split(r'[,;\n\r]+', api_key) if re.sub(r'["\'\s]', '', k)]
        self.api_keys = list(dict.fromkeys(raw_keys))
        self.current_key_idx = 0
        self.key_statuses = {k: "ready" for k in self.api_keys}
        if self.api_keys:
            self.key_statuses[self.api_keys[0]] = "active"
            self.api_key = self.api_keys[0]
        else:
            self.api_key = ""
        self.engine = engine.lower().strip()
        self.model = model.strip() if model else "auto"
        self.ffmpeg_path = shutil.which("ffmpeg") or r"C:\\Program Files\\Auto Cut Video AI\\resources\\bin\\ffmpeg.exe"
        self.ffprobe_path = shutil.which("ffprobe") or r"C:\\Program Files\\Auto Cut Video AI\\resources\\bin\\ffprobe.exe"
        self.api_error_occurred = False
        self.api_error_message = ""

    def get_current_key(self):
        while self.current_key_idx < len(self.api_keys):
            k = self.api_keys[self.current_key_idx]
            if self.key_statuses.get(k) not in ["quota_exceeded", "invalid"]:
                self.key_statuses[k] = "active"
                self.api_key = k
                return k
            self.current_key_idx += 1
        return None

    def rotate_key(self, reason="quota_exceeded", progress_callback=None):
        if self.current_key_idx < len(self.api_keys):
            cur_k = self.api_keys[self.current_key_idx]
            self.key_statuses[cur_k] = reason
            masked_cur = f"{cur_k[:4]}...{cur_k[-4:]}" if len(cur_k) > 8 else cur_k
            self.current_key_idx += 1
            if self.current_key_idx < len(self.api_keys):
                next_k = self.api_keys[self.current_key_idx]
                self.key_statuses[next_k] = "active"
                self.api_key = next_k
                masked_next = f"{next_k[:4]}...{next_k[-4:]}" if len(next_k) > 8 else next_k
                reason_str = "đã hết hạn ngạch ngày (Quota 429)" if reason == "quota_exceeded" else "không hợp lệ"
                msg = f"[Chuyển đổi API Key] Key #{self.current_key_idx} ({masked_cur}) {reason_str}. Tự động chuyển sang Key #{self.current_key_idx + 1} ({masked_next})..."
                print(msg, file=sys.stderr)
                if progress_callback:
                    progress_callback(msg)
                return next_k
        return None

    def probe_broll_clip(self, file_path, temp_dir=None):
        """Lấy thông tin video B-Roll và trích xuất thumbnail nhẹ."""
        file_path = os.path.abspath(file_path)
        clip_name = os.path.basename(file_path)

        info = {
            "path": file_path,
            "name": clip_name,
            "duration": 0.0,
            "width": 1080,
            "height": 1920,
            "fps": 30.0,
            "thumbnail": "",
            "tags": self.extract_tags_from_filename(clip_name),
            "description": ""
        }

        try:
            import av
            with av.open(file_path) as container:
                video_stream = next((s for s in container.streams if s.type == 'video'), None)
                if video_stream:
                    if container.duration:
                        info["duration"] = round(float(container.duration / 1000000.0), 2)
                    elif video_stream.duration and video_stream.time_base:
                        info["duration"] = round(float(video_stream.duration * video_stream.time_base), 2)
                    info["width"] = int(video_stream.width or 1080)
                    info["height"] = int(video_stream.height or 1920)
                    info["fps"] = float(video_stream.average_rate or 30.0)
        except Exception:
            pass

        if self.ffmpeg_path and temp_dir:
            try:
                os.makedirs(temp_dir, exist_ok=True)
                thumb_time = max(0.5, min(info["duration"] * 0.45, 2.0))
                out_thumb = os.path.join(temp_dir, f"thumb_{hash(file_path) & 0xffffffff}.jpg")
                cmd = [
                    self.ffmpeg_path, "-y",
                    "-ss", str(thumb_time),
                    "-i", file_path,
                    "-vframes", "1",
                    "-vf", "scale=320:-1",
                    "-q:v", "4",
                    out_thumb
                ]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                if os.path.exists(out_thumb):
                    with open(out_thumb, "rb") as f:
                        b64 = base64.b64encode(f.read()).decode("utf-8")
                        info["thumbnail"] = f"data:image/jpeg;base64,{b64}"
            except Exception as e:
                print(f"[Warning] Cannot extract B-roll thumbnail: {e}", file=sys.stderr)

        return info

    def extract_tags_from_filename(self, filename):
        """Trích xuất từ khóa có nghĩa từ tên file."""
        base = os.path.splitext(filename)[0]
        cleaned = re.sub(r"[_\-+=#&.]+", " ", base)
        cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
        words = cleaned.split()
        tags = []
        for w in words:
            if len(w) > 1 and not w.isdigit() and w not in ["dji", "mov", "mp4", "mkv", "dsc", "vid", "clip"]:
                tags.append(w)
        if cleaned and cleaned not in tags and len(cleaned) > 2:
            tags.insert(0, cleaned)
        return tags

    def analyze_broll_vision_gemini(self, file_path, temp_dir):
        """Sử dụng Google Gemini Vision Multimodal nhận diện hình ảnh video B-Roll."""
        if not self.api_key:
            self.api_error_occurred = True
            self.api_error_message = "Chưa có Google Gemini API Key"
            return None

        cleaned_key = self.api_key.strip().replace('"', '').replace("'", "")
        keyframe_path = os.path.join(temp_dir, f"vision_gemini_{hash(file_path) & 0xffffffff}.jpg")
        try:
            # 1. Trích xuất frame chất lượng cao
            extracted = False
            try:
                import av
                with av.open(file_path) as container:
                    vs = next((s for s in container.streams if s.type == 'video'), None)
                    if vs:
                        dur_sec = float(container.duration / 1000000.0) if container.duration else 10.0
                        target_pts = int((dur_sec * 0.45) / vs.time_base)
                        container.seek(target_pts, stream=vs)
                        for frame in container.decode(vs):
                            img = frame.to_image()
                            img.thumbnail((512, 512))
                            img.save(keyframe_path, "JPEG", quality=85)
                            extracted = True
                            break
            except Exception:
                pass

            if not extracted and self.ffmpeg_path:
                cmd = [
                    self.ffmpeg_path, "-y",
                    "-ss", "1.5",
                    "-i", file_path,
                    "-vframes", "1",
                    "-vf", "scale=512:-1",
                    "-q:v", "4",
                    keyframe_path
                ]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                extracted = os.path.exists(keyframe_path)

            if not extracted:
                import cv2
                cap = cv2.VideoCapture(file_path)
                n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 100)
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * 0.45))
                ret, frame = cap.read()
                cap.release()
                if ret and frame is not None:
                    h, w = frame.shape[:2]
                    scale = 512.0 / max(h, w)
                    resized = cv2.resize(frame, (int(w * scale), int(h * scale)))
                    cv2.imwrite(keyframe_path, resized)
                    extracted = True

            if not extracted or not os.path.exists(keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            prompt = (
                "Bạn là đạo diễn chuyên gia dựng phim review công nghệ. Hãy phân tích hình ảnh frame video B-Roll này của smartphone.\\n"
                "Xác định CHÍNH XÁC nội dung trọng tâm của cảnh quay thuộc 1 trong 5 chủ đề sau:\\n"
                "1. Màn hình (man_hinh): Màn hình sáng, đang hiển thị giao diện phần mềm, menu cài đặt, video tiktok/youtube, viền màn hình bezel mỏng.\\n"
                "2. Cụm camera (camera): Cận cảnh cụm camera lồi phía sau, ống kính camera tròn, đèn flash LED.\\n"
                "3. Mặt lưng (mat_lung): Mặt lưng máy, màu sắc máy, chất liệu kính/nhám/titan, họa tiết hoặc logo thương hiệu (như REDMI, Apple, Samsung).\\n"
                "4. Khung viền & Cạnh (khung_vien): Cạnh viền kim loại, nút nguồn/âm lượng, cổng sạc Type-C, dải loa.\\n"
                "5. Cầm trên tay (tren_tay): Người dùng cầm máy ngang 2 tay chơi game, vuốt chạm trải nghiệm thực tế.\\n\\n"
                "Trả về DUY NHẤT một đối tượng JSON có cấu trúc sau:\\n"
                "{\\n"
                '  "primary_topic": "man_hinh | camera | mat_lung | khung_vien | tren_tay",\\n'
                '  "description": "Mô tả ngắn gọn tiếng Việt đúng trọng tâm (tối đa 15 từ, ví dụ: Cận cảnh màn hình hiển thị OLED viền mỏng)",\\n'
                '  "tags": ["từ khóa 1", "từ khóa 2", "từ khóa 3", "từ khóa 4", "từ khóa 5"]\\n'
                "}"
            )

            GEMINI_CASCADE_ORDER = [
                "gemini-2.5-flash",
                "gemini-3.5-flash",
                "gemini-3.8-flash",
                "gemini-3.7-flash",
                "gemini-3.6-flash",
                "gemini-3.1-flash-lite",
                "gemini-2.5-flash-lite",
                "gemini-2.5-pro",
                "gemini-3.1-pro-preview",
                "gemini-3-flash-preview",
                "gemini-4-argon",
                "gemini-flash-latest"
            ]
            models_to_try = []
            if self.model and self.model != "auto":
                m_clean = self.model.replace("models/", "").strip()
                if m_clean in ["gemini-1.0-pro"]:
                    m_clean = "gemini-2.5-flash"
                models_to_try.append(m_clean)
            for m in GEMINI_CASCADE_ORDER:
                if m not in models_to_try:
                    models_to_try.append(m)

            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {
                                "inline_data": {
                                    "mime_type": "image/jpeg",
                                    "data": img_b64
                                }
                            }
                        ]
                    }
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.2
                }
            }

            while True:
                cur_key = self.get_current_key()
                if not cur_key:
                    self.api_error_occurred = True
                    self.api_error_message = "Tất cả các Gemini API Key đều đã hết hạn mức hôm nay (Quota Exceeded)"
                    return {"error": "ALL_KEYS_EXHAUSTED"}

                cleaned_key = cur_key.strip().replace('"', '').replace("'", "")
                key_has_429 = False

                for cur_model in models_to_try:
                    clean_m = cur_model.replace("models/", "").strip()
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent?key={cleaned_key}"
                    req = urllib.request.Request(
                        url,
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST"
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=45) as response:
                            res_data = response.read().decode("utf-8")
                            res_json = json.loads(res_data)
                            candidates = res_json.get("candidates", [])
                            if candidates and "content" in candidates[0]:
                                parts = candidates[0]["content"].get("parts", [])
                                if parts:
                                    text_resp = next((p.get("text", "") for p in reversed(parts) if not p.get("thought") and p.get("text", "").strip()), parts[-1].get("text", ""))
                                    clean_text = re.sub(r"^```[a-zA-Z]*\\n?", "", text_resp.strip())
                                    clean_text = re.sub(r"\\n?```$", "", clean_text).strip()
                                    parsed = json.loads(clean_text)
                                    if isinstance(parsed, dict) and "description" in parsed:
                                        p_topic = parsed.get("primary_topic", "")
                                        tags = parsed.get("tags", [])
                                        if p_topic and p_topic not in tags:
                                            tags.insert(0, p_topic)
                                        parsed["tags"] = tags
                                        return parsed
                    except urllib.error.HTTPError as h_err:
                        err_body = h_err.read().decode("utf-8", errors="ignore")
                        print(f"[Error] Gemini API HTTP {h_err.code} ({clean_m}): {err_body}", file=sys.stderr)
                        if "API_KEY_INVALID" in err_body or "API_KEY" in err_body or h_err.code in [400, 403]:
                            self.rotate_key(reason="invalid")
                            key_has_429 = True
                            break
                        elif "RESOURCE_EXHAUSTED" in err_body or h_err.code == 429:
                            key_has_429 = True
                            print(f"[Gemini Quota] Model {clean_m} trên Key #{self.current_key_idx+1} đã đạt giới hạn quota. Thử model tiếp theo...", file=sys.stderr)
                            continue
                        elif h_err.code in [500, 503]:
                            time.sleep(1.0)
                            continue
                        continue
                    except Exception as ex:
                        print(f"[Warning] Gemini Vision ({clean_m}) failed for {os.path.basename(file_path)}: {ex}", file=sys.stderr)
                        continue

                # Nếu tất cả model trên key hiện tại đều thất bại và có thêm key dự phòng:
                if self.current_key_idx < len(self.api_keys) - 1:
                    self.rotate_key(reason="quota_exceeded")
                    continue
                else:
                    break

        except Exception as e:
            print(f"[Warning] Gemini Vision frame extraction failed for {file_path}: {e}", file=sys.stderr)
            return None
        return None

    def analyze_broll_vision_ollama(self, file_path, temp_dir, model_name=None):
        """
        Sử dụng mô hình Vision đỉnh cao trên Ollama (Qwen2.5-VL hoặc Gemma 4)
        chạy 100% Offline trên GPU NVIDIA RTX 3060 12GB VRAM.
        """
        available_models = check_ollama_available()
        
        target_model = model_name or self.model or "qwen2.5vl:7b"
        if target_model in ["qwen", "qwen_vl", "qwen2.5vl", "auto", "local"]:
            found_qwen = next((m for m in available_models if "qwen2.5vl" in m.lower()), None)
            if found_qwen:
                target_model = found_qwen
            elif any("gemma4" in m.lower() for m in available_models):
                target_model = "gemma4:latest"
            else:
                target_model = "qwen2.5vl:7b"
        elif target_model == "gemma4" or "gemma" in str(target_model).lower():
            target_model = "gemma4:latest"

        keyframe_path = os.path.join(temp_dir, f"vision_ollama_{hash(file_path) & 0xffffffff}.jpg")
        try:
            cmd = [
                self.ffmpeg_path, "-y",
                "-ss", "1.0",
                "-i", file_path,
                "-vframes", "1",
                "-vf", "scale=768:-1",
                "-q:v", "3",
                keyframe_path
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if not os.path.exists(keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            prompt = (
                "Bạn là đạo diễn review thiết bị công nghệ chuyên nghiệp. Hãy quan sát hình ảnh khung hình video này của smartphone/thiết bị.\n"
                "Xác định chính xác chủ đề trọng tâm của cảnh quay thuộc 1 trong 5 loại sau:\n"
                "1. man_hinh: Cận cảnh màn hình hiển thị, giao diện ứng dụng (TikTok, Web, Cài đặt), viền màn hình mỏng\n"
                "2. camera: Cận cảnh cụm camera sau, các ống kính tròn, đèn flash LED, thông số camera\n"
                "3. mat_lung: Cận cảnh mặt lưng máy, chất liệu kính/nhám, màu sắc, logo thương hiệu\n"
                "4. khung_vien: Cận cảnh khung viền kim loại, nút bấm tăng giảm âm lượng, phím nguồn, cạnh máy, cổng sạc\n"
                "5. tren_tay: Người dùng cầm máy ngang bằng hai tay chơi game, vuốt chạm trải nghiệm thực tế\n\n"
                "Trả về DUY NHẤT một chuỗi JSON hợp lệ có định dạng:\n"
                '{\n  "primary_topic": "man_hinh | camera | mat_lung | khung_vien | tren_tay",\n  "description": "Mô tả ngắn gọn tiếng Việt tối đa 15 từ nêu rõ chi tiết trong ảnh",\n  "tags": ["tag1", "tag2"]\n}'
            )

            payload = {
                "model": target_model,
                "prompt": prompt,
                "images": [img_b64],
                "stream": False,
                "format": "json"
            }

            req = urllib.request.Request(
                "http://localhost:11434/api/generate",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=60) as response:
                res_data = response.read().decode("utf-8")
                res_json = json.loads(res_data)
                raw_text = res_json.get("response", "")
                raw_text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL)
                clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", raw_text.strip())
                clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                parsed = json.loads(clean_text)
                if isinstance(parsed, dict) and "description" in parsed:
                    p_topic = parsed.get("primary_topic", "")
                    tags = parsed.get("tags", [])
                    if p_topic and p_topic not in tags:
                        tags.insert(0, p_topic)
                    parsed["tags"] = tags
                    parsed["model_used"] = target_model
                    return parsed
        except Exception as ex:
            print(f"[Warning] Ollama Vision ({target_model}) error: {ex}", file=sys.stderr)
            return None
        return None

    def analyze_broll_vision_openai(self, file_path, temp_dir):
        """Sử dụng OpenAI GPT-4o-mini Vision để nhận diện nội dung video B-Roll."""
        if not self.api_key:
            return None

        keyframe_path = os.path.join(temp_dir, f"vision_oai_{hash(file_path) & 0xffffffff}.jpg")
        try:
            cmd = [
                self.ffmpeg_path, "-y",
                "-ss", "0.8",
                "-i", file_path,
                "-vframes", "1",
                "-vf", "scale=512:-1",
                "-q:v", "4",
                keyframe_path
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if not os.path.exists(keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            prompt = (
                "Bạn là đạo diễn chuyên gia dựng phim review công nghệ. Hãy phân tích hình ảnh frame video B-Roll này của smartphone.\\n"
                "Xác định CHÍNH XÁC nội dung trọng tâm của cảnh quay thuộc 1 trong 5 chủ đề sau:\\n"
                "1. Màn hình (man_hinh): Màn hình sáng, đang hiển thị giao diện phần mềm, menu cài đặt, video tiktok/youtube, viền màn hình bezel mỏng.\\n"
                "2. Cụm camera (camera): Cận cảnh cụm camera lồi phía sau, ống kính camera tròn, đèn flash LED.\\n"
                "3. Mặt lưng (mat_lung): Mặt lưng máy, màu sắc máy, chất liệu kính/nhám/titan, họa tiết hoặc logo thương hiệu (như REDMI, Apple, Samsung).\\n"
                "4. Khung viền & Cạnh (khung_vien): Cạnh viền kim loại, nút nguồn/âm lượng, cổng sạc Type-C, dải loa.\\n"
                "5. Cầm trên tay (tren_tay): Người dùng cầm máy ngang 2 tay chơi game, vuốt chạm trải nghiệm thực tế.\\n\\n"
                "Trả về DUY NHẤT một đối tượng JSON:\\n"
                '{\\n  "description": "Mô tả ngắn gọn tiếng Việt (tối đa 15 từ)",\\n  "tags": ["camera", "mặt lưng", "điện thoại"]\\n}'
            )

            url = "https://api.openai.com/v1/chat/completions"
            payload = {
                "model": "gpt-4o-mini",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{img_b64}",
                                    "detail": "low"
                                }
                            }
                        ]
                    }
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2
            }

            cleaned_key = self.api_key.strip().replace('"', '').replace("'", "")
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {cleaned_key}"
                },
                method="POST"
            )

            with urllib.request.urlopen(req, timeout=25) as response:
                res_data = response.read().decode("utf-8")
                res_json = json.loads(res_data)
                choices = res_json.get("choices", [])
                if choices and "message" in choices[0]:
                    content = choices[0]["message"].get("content", "")
                    clean_text = re.sub(r"^```[a-zA-Z]*\\n?", "", content.strip())
                    clean_text = re.sub(r"\\n?```$", "", clean_text).strip()
                    return json.loads(clean_text)
        except Exception as e:
            print(f"[Warning] OpenAI Vision analysis failed for {file_path}: {e}", file=sys.stderr)
            return None
        return None

    def analyze_broll_vision_local(self, file_path, temp_dir):
        """
        Phân tích thị giác AI Offline 100% bằng Ollama Vision (Qwen2.5-VL hoặc Gemma 4 trên GPU CUDA).
        Loại bỏ hoàn toàn OpenCLIP cũ.
        """
        res = self.analyze_broll_vision_ollama(file_path, temp_dir)
        if res:
            return res
        return self._analyze_broll_cv_fallback(file_path)

    def _analyze_broll_cv_fallback(self, file_path):
        """Thuật toán Computer Vision nâng cao dự phòng nếu không tải được PyTorch/CLIP."""
        try:
            import cv2
            import numpy as np

            cap = cv2.VideoCapture(file_path)
            if not cap.isOpened():
                return {"description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết", "sản phẩm"]}

            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 100)
            frames = []
            for pct in [0.35, 0.65]:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(total_frames * pct))
                ret, frame = cap.read()
                if ret and frame is not None:
                    frames.append(frame)
            cap.release()

            if not frames:
                return {"description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết", "sản phẩm"]}

            scores = {"camera": 0.0, "man_hinh": 0.0, "mat_lung": 0.0, "khung_vien": 0.0, "tren_tay": 0.0}

            for frame in frames:
                h, w = frame.shape[:2]
                target_w = 480
                target_h = int(h * (target_w / w))
                resized = cv2.resize(frame, (target_w, target_h))
                gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
                hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)

                # Ngưỡng chuẩn: param2=42 để chống bắt nhầm hạt nhiễu / phản chiếu
                blurred = cv2.GaussianBlur(gray, (9, 9), 2)
                circ = cv2.HoughCircles(blurred, cv2.HOUGH_GRADIENT, dp=1.2, minDist=30, param1=60, param2=42, minRadius=12, maxRadius=65)
                if circ is not None and len(circ[0]) > 0:
                    scores["camera"] += 6.0 * min(len(circ[0]), 3)

                # Màn hình sáng
                _, bright_thresh = cv2.threshold(gray, 175, 255, cv2.THRESH_BINARY)
                m_contours, _ = cv2.findContours(bright_thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for cnt in m_contours:
                    area = cv2.contourArea(cnt)
                    if area > (target_w * target_h * 0.15):
                        x, y, cw, ch = cv2.boundingRect(cnt)
                        aspect = max(cw, ch) / (min(cw, ch) + 1e-5)
                        if 1.4 <= aspect <= 2.3:
                            scores["man_hinh"] += 8.0

                # Mặt lưng đồng nhất
                center_roi = gray[int(target_h*0.2):int(target_h*0.8), int(target_w*0.2):int(target_w*0.8)]
                std_dev = np.std(center_roi)
                if std_dev < 32.0:
                    scores["mat_lung"] += 7.0

                # Khung viền
                edges = cv2.Canny(gray, 60, 160)
                lines = cv2.HoughLinesP(edges, 1, np.pi/180, threshold=60, minLineLength=70, maxLineGap=10)
                if lines is not None and len(lines) >= 4:
                    scores["khung_vien"] += 4.5

                # Bàn tay
                lower_skin = np.array([0, 30, 60], dtype=np.uint8)
                upper_skin = np.array([25, 175, 255], dtype=np.uint8)
                skin_mask = cv2.inRange(hsv, lower_skin, upper_skin)
                skin_ratio = np.count_nonzero(skin_mask) / (target_w * target_h)
                if 0.10 <= skin_ratio <= 0.45:
                    scores["tren_tay"] += 2.0

            top_cat = max(scores, key=scores.get)
            if scores[top_cat] >= 3.5:
                if top_cat == "camera":
                    desc = "Cận cảnh cụm camera sau và ống kính"
                    tags = ["camera", "cụm cam", "ống kính", "mắt camera"]
                elif top_cat == "man_hinh":
                    desc = "Cận cảnh màn hình hiển thị OLED và viền mỏng"
                    tags = ["màn hình", "hiển thị", "oled", "viền mỏng"]
                elif top_cat == "mat_lung":
                    desc = "Cận cảnh mặt lưng kính nhám và màu sắc máy"
                    tags = ["mặt lưng", "kính nhám", "màu sắc", "chất liệu"]
                elif top_cat == "khung_vien":
                    desc = "Cận cảnh khung viền kim loại và nút bấm"
                    tags = ["khung viền", "cạnh viền", "nút bấm", "cổng sạc"]
                else:
                    desc = "Cảnh trên tay trải nghiệm sản phẩm thực tế"
                    tags = ["trên tay", "cầm máy"]
            else:
                desc = "Cận cảnh chi tiết sản phẩm"
                tags = ["cận cảnh", "chi tiết", "sản phẩm"]

            return {"description": desc, "tags": tags}
        except Exception as e:
            return {"description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết"]}

    def match_broll_with_transcript(self, transcript_words, broll_clips, settings=None, progress_callback=None):
        """
        Đối soát và chèn B-Roll vào timeline với Chế Độ Thích Ứng Linh Hoạt Theo Lời Thoại.
        """
        if not transcript_words or not broll_clips:
            return []

        settings = settings or {}
        duration_mode = settings.get("duration_mode") or settings.get("durationMode") or "adaptive"
        target_dur = float(
            settings.get("target_duration") or 
            settings.get("maxDuration") or 
            settings.get("max_duration") or 
            5.0
        )
        min_gap = float(
            settings.get("minGap") or 
            settings.get("min_gap") or 
            settings.get("min_gap_between_broll") or 
            3.0
        )
        density = settings.get("density", "standard")
        temp_dir = settings.get("temp_dir") or os.environ.get("TEMP") or "."
        force_refresh = settings.get("force_refresh", True)

        # 1. Đo chính xác thời lượng từng video B-Roll
        for b in broll_clips:
            if not b.get("duration") or b["duration"] <= 0:
                try:
                    import av
                    with av.open(b["path"]) as container:
                        if container.duration:
                            b["duration"] = round(float(container.duration / 1000000.0), 2)
                        else:
                            vs = next((s for s in container.streams if s.type == 'video'), None)
                            if vs and vs.duration and vs.time_base:
                                b["duration"] = round(float(vs.duration * vs.time_base), 2)
                except Exception:
                    b["duration"] = 10.0

        # 2. Gom nhóm lời thoại A-Roll thành các câu hoàn chỉnh theo ngữ đoạn tự nhiên
        sentences = []
        cur_words = []
        for i, w in enumerate(transcript_words):
            if not w.get("keep", True):
                continue
            cur_words.append(w)
            txt = w["word"].strip()
            
            # Kiểm tra khoảng lặng tự nhiên (pause > 0.65s) giữa các từ nói
            has_pause = False
            if i + 1 < len(transcript_words):
                next_w = transcript_words[i + 1]
                if next_w.get("start", 0) - w.get("end", 0) > 0.65:
                    has_pause = True

            is_punct = bool(re.search(r"[.?!]$", txt)) or (bool(re.search(r"[,;:]$", txt)) and len(cur_words) >= 10)
            if is_punct or has_pause or len(cur_words) >= 20:
                s_start = cur_words[0]["start"]
                s_end = cur_words[-1]["end"]
                s_text = " ".join([cw["word"].strip() for cw in cur_words])
                if len(s_text.strip()) > 3:
                    sentences.append({
                        "start": round(s_start, 2),
                        "end": round(s_end, 2),
                        "text": s_text.strip(),
                        "words": cur_words
                    })
                cur_words = []
        if cur_words:
            s_start = cur_words[0]["start"]
            s_end = cur_words[-1]["end"]
            s_text = " ".join([cw["word"].strip() for cw in cur_words])
            if len(s_text.strip()) > 3:
                sentences.append({
                    "start": round(s_start, 2),
                    "end": round(s_end, 2),
                    "text": s_text.strip(),
                    "words": cur_words
                })

        # 3. Phân tích thị giác AI
        # Luôn làm mới nhãn khi người dùng bấm phân tích để phản ánh đúng mô hình được chọn
        if force_refresh or self.engine in ["gemini", "openai", "gpt-4o-mini"]:
            for b in broll_clips:
                b["description"] = ""
                b["tags"] = []

        unlabeled_clips = [b for b in broll_clips if not b.get("description")]
        self.api_error_occurred = False
        self.api_error_message = ""

        # 3. Phân tích nội dung thị giác B-Roll bằng AI
        is_offline_engine = self.engine in ["qwen_vl", "qwen2.5vl", "qwen", "gemma4", "local", "ollama"]

        if is_offline_engine:
            target_model = "gemma4:latest" if self.engine == "gemma4" else "qwen2.5vl:7b"
            model_display = "Gemma 4 (Google 7.5B)" if self.engine == "gemma4" else "Qwen2.5-VL (Top #1 Siêu chính xác)"
            unlabeled_clips = [b for b in broll_clips if not b.get("description")]
            if unlabeled_clips:
                total_unlabeled = len(unlabeled_clips)
                if progress_callback:
                    progress_callback(f"Mô hình AI Offline {model_display} (GPU RTX 3060) đang phân tích {total_unlabeled} clip B-Roll...", progress=20)
                
                success_count = 0
                for idx, clip in enumerate(unlabeled_clips):
                    v_res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name=target_model)
                    if v_res and isinstance(v_res, dict) and "description" in v_res:
                        success_count += 1
                        clip["description"] = v_res.get("description", "")
                        p_top = v_res.get("primary_topic", "")
                        if not p_top:
                            d_chk = (clip["description"] + " " + " ".join(v_res.get("tags", []))).lower()
                            if any(k in d_chk for k in ["cầm", "trên tay", "tay"]): p_top = "tren_tay"
                            elif any(k in d_chk for k in ["khung", "viền", "cạnh", "nút", "phím"]): p_top = "khung_vien"
                            elif any(k in d_chk for k in ["lưng", "mặt sau", "màu sắc"]): p_top = "mat_lung"
                            elif any(k in d_chk for k in ["màn hình", "oled", "amoled", "hiển thị"]): p_top = "man_hinh"
                            elif any(k in d_chk for k in ["camera", "ống kính", "cam"]): p_top = "camera"
                        clip["primary_topic"] = p_top
                        extra_tags = v_res.get("tags", [])
                        cur_tags = clip.get("tags", [])
                        clip["tags"] = list(dict.fromkeys(cur_tags + extra_tags))
                        used_m = v_res.get("model_used", target_model)
                        if progress_callback:
                            pct = 20 + int(((idx + 1) / total_unlabeled) * 50)
                            progress_callback(
                                f"[{used_m}] ({success_count}/{total_unlabeled}) {clip['name']}: {clip['description']}",
                                progress=pct
                            )
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"])
                        clip["description"] = cv_res.get("description", "Cận cảnh chi tiết thiết bị")
                        clip["tags"] = cv_res.get("tags", ["thiết bị"])

        elif self.engine in ["openai", "gpt-4o-mini", "gemini"]:
            unlabeled_clips = [b for b in broll_clips if not b.get("description")]
            if not self.api_key:
                if progress_callback:
                    progress_callback("[Lưu ý] Chưa nhập API Key. Tự động chuyển sang Mô hình AI Offline Qwen2.5-VL (GPU CUDA)...", progress=15)
            elif unlabeled_clips:
                total_unlabeled = len(unlabeled_clips)
                engine_name = "OpenAI GPT-4o-mini Vision" if self.engine in ["openai", "gpt-4o-mini"] else "Google Gemini Vision"
                if progress_callback:
                    progress_callback(f"Đang dùng {engine_name} phân tích hình ảnh {total_unlabeled} clip B-Roll...", progress=15)

                def analyze_cloud(clip):
                    try:
                        if self.engine in ["openai", "gpt-4o-mini"]:
                            res = self.analyze_broll_vision_openai(clip["path"], temp_dir)
                        else:
                            res = self.analyze_broll_vision_gemini(clip["path"], temp_dir)
                        return clip, res
                    except Exception:
                        return clip, None

                completed_count = 0
                success_count = 0
                with ThreadPoolExecutor(max_workers=min(2, max(1, total_unlabeled))) as executor:
                    futures = [executor.submit(analyze_cloud, c) for c in unlabeled_clips]
                    for fut in as_completed(futures):
                        clip, v_res = fut.result()
                        completed_count += 1
                        if v_res and isinstance(v_res, dict) and "description" in v_res:
                            success_count += 1
                            clip["description"] = v_res.get("description", "")
                            p_top = v_res.get("primary_topic", "")
                            if not p_top:
                                d_chk = (clip["description"] + " " + " ".join(v_res.get("tags", []))).lower()
                                if any(k in d_chk for k in ["cầm", "trên tay", "tay"]): p_top = "tren_tay"
                                elif any(k in d_chk for k in ["khung", "viền", "cạnh", "nút", "phím"]): p_top = "khung_vien"
                                elif any(k in d_chk for k in ["lưng", "mặt sau", "màu sắc"]): p_top = "mat_lung"
                                elif any(k in d_chk for k in ["màn hình", "oled", "amoled", "hiển thị"]): p_top = "man_hinh"
                                elif any(k in d_chk for k in ["camera", "ống kính", "cam"]): p_top = "camera"
                            clip["primary_topic"] = p_top
                            extra_tags = v_res.get("tags", [])
                            cur_tags = clip.get("tags", [])
                            clip["tags"] = list(dict.fromkeys(cur_tags + extra_tags))
                            if progress_callback:
                                pct = 15 + int((completed_count / total_unlabeled) * 35)
                                progress_callback(
                                    f"[Google Gemini Vision] ({success_count}/{total_unlabeled}) {clip['name']}: {clip['description']}",
                                    progress=pct
                                )
                        elif v_res and isinstance(v_res, dict) and "error" in v_res:
                            self.api_error_occurred = True
                            break

                if self.api_error_occurred and progress_callback:
                    err_hint = self.api_error_message or "API Key không hợp lệ hoặc hết hạn ngạch"
                    progress_callback(f"[Lưu ý] {err_hint}. Tự động chuyển sang Mô hình AI Offline Qwen2.5-VL...", progress=35)

            # Dự phòng offline qua Qwen2.5-VL nếu còn clip chưa có nhãn
            still_unlabeled = [b for b in broll_clips if not b.get("description")]
            if still_unlabeled:
                if progress_callback:
                    progress_callback(f"Mô hình AI Offline Qwen2.5-VL (GPU RTX 3060) đang phân tích {len(still_unlabeled)} clip B-Roll...", progress=40)
                
                completed_local = 0
                for clip in still_unlabeled:
                    res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name="qwen2.5vl:7b")
                    completed_local += 1
                    if res:
                        clip["description"] = res.get("description", "")
                        extra_tags = res.get("tags", [])
                        cur_tags = clip.get("tags", [])
                        clip["tags"] = list(dict.fromkeys(cur_tags + extra_tags))
                        used_m = res.get("model_used", "qwen2.5vl:7b")
                        if progress_callback:
                            pct = 40 + int((completed_local / len(still_unlabeled)) * 30)
                            progress_callback(
                                f"[{used_m}] ({completed_local}/{len(still_unlabeled)}) {clip['name']}: {clip['description']}",
                                progress=pct
                            )

        # 4. Đối soát thời điểm chèn B-Roll vào timeline thông minh & khoa học
        matched_placements = None

        # Đảm bảo tất cả clip B-Roll đều có primary_topic
        for b in broll_clips:
            if not b.get("primary_topic"):
                d_chk = (b.get("description", "") + " " + b.get("name", "") + " " + " ".join(b.get("tags", []))).lower()
                if any(k in d_chk for k in ["cầm", "trên tay", "tay"]): b["primary_topic"] = "tren_tay"
                elif any(k in d_chk for k in ["khung", "viền", "cạnh", "nút", "phím"]): b["primary_topic"] = "khung_vien"
                elif any(k in d_chk for k in ["lưng", "mặt sau", "màu sắc", "màu"]): b["primary_topic"] = "mat_lung"
                elif any(k in d_chk for k in ["màn hình", "oled", "amoled", "hiển thị", "display"]): b["primary_topic"] = "man_hinh"
                elif any(k in d_chk for k in ["camera", "ống kính", "cam", "lens"]): b["primary_topic"] = "camera"
                else: b["primary_topic"] = "chi_tiet"

        has_gemini_key = bool(self.api_keys and any(k.strip() for k in self.api_keys))

        # ƯU TIÊN SỐ 1: Sử dụng Google Gemini AI làm Đạo diễn phân tích sâu kịch bản A-Roll để đối soát chèn B-Roll
        # nếu có API Key (kể cả khi đã dùng Qwen2.5-VL hay Gemma 4 offline để nhận diện B-Roll)
        if has_gemini_key and not self.api_error_occurred and self.engine != "openai":
            if progress_callback:
                progress_callback("Đạo diễn AI (Google Gemini) đang phân tích chuyên sâu kịch bản A-Roll để chèn B-Roll...", progress=75)
            try:
                matched_placements = self._match_with_gemini_director(sentences, broll_clips, duration_mode, target_dur, min_gap, progress_callback)
            except Exception as ex:
                print(f"[Warning] Gemini Director matching failed: {ex}", file=sys.stderr)
                matched_placements = None

        elif self.api_key and not self.api_error_occurred and self.engine in ["openai", "gpt-4o-mini"]:
            if progress_callback:
                progress_callback("OpenAI GPT-4o-mini đang ghép nối ngữ cảnh B-Roll với lời thoại...", progress=75)
            try:
                matched_placements = self._match_with_openai(sentences, broll_clips, duration_mode, target_dur, min_gap)
            except Exception as ex:
                print(f"[Warning] OpenAI matching failed: {ex}", file=sys.stderr)
                matched_placements = None

        # DỰ PHÒNG CHUYÊN SÂU: Nếu không có API Key hoặc mạng lỗi, dùng Bộ Đối Soát Ngữ Nghĩa Khoa Học (100% Offline)
        if not matched_placements:
            if progress_callback:
                progress_callback("Bộ Ghép Ngữ Nghĩa Chuyên Sâu đang đối soát chính xác chủ đề lời thoại & B-Roll...", progress=85)
            matched_placements = self._match_with_smart_local(sentences, broll_clips, duration_mode, target_dur, min_gap, density=density)

        if progress_callback:
            if duration_mode == "adaptive":
                progress_callback(f"Hoàn tất! Đã chèn {len(matched_placements)} đoạn B-Roll thích ứng linh hoạt theo câu nói vào timeline.", progress=100)
            else:
                progress_callback(f"Hoàn tất! Đã chèn {len(matched_placements)} đoạn B-Roll phù hợp (thời lượng {target_dur:.1f}s) vào timeline.", progress=100)

        return matched_placements

    def _match_with_gemini_director(self, sentences, broll_clips, duration_mode, target_dur, min_gap, progress_callback=None):
        """
        Đạo diễn AI Dựng Phim Chuyên Nghiệp (Google Gemini Multimodal LLM):
        - Phân tích kỹ lưỡng toàn bộ kịch bản A-Roll từ đầu đến cuối (hỗ trợ video 15-30 phút không bị cắt xén).
        - Đối soát đúng chủ đề cốt lõi:
          + Nói về cảm giác cầm nắm, trọng lượng -> chèn B-Roll tren_tay
          + Nói về khung viền, nút bấm, cổng sạc -> chèn B-Roll khung_vien
          + Nói về mặt lưng, màu sắc, kính nhám, logo -> chèn B-Roll mat_lung
          + Nói về màn hình, hiển thị, viền mỏng, 120Hz -> chèn B-Roll man_hinh
          + Nói về camera sau, ống kính, 50MP -> chèn B-Roll camera
        - Căn thời điểm bắt đầu (start) và thời lượng (duration) thích ứng vừa vặn theo lời nói.
        """
        if not sentences or not broll_clips:
            return None

        broll_summary = [
            {
                "broll_id": i,
                "name": b["name"],
                "topic": b.get("primary_topic", "chi_tiet"),
                "description": b.get("description", b["name"]),
                "duration": round(float(b.get("duration", 8.0)), 2)
            }
            for i, b in enumerate(broll_clips)
        ]

        DIRECTOR_SYSTEM_PROMPT = (
            "Bạn là Đạo diễn Dựng phim Review Thiết Bị Công Nghệ & Smartphone chuyên nghiệp (như Schannel, Vật Vờ Studio).\n"
            "Nhiệm vụ: Đọc kỹ kịch bản lời thoại A-Roll và danh sách video B-Roll đã nhận diện để chọn vị trí chèn B-Roll CHÍNH XÁC, ĐÚNG NỘI DUNG, KHÔNG MÁY MÓC.\n\n"
            "CÁC QUY TẮC NGHỆ THUẬT BẮT BUỘC:\n"
            "1. KHỚP NỘI DUNG CHÍNH XÁC 100% (NÓI GÌ - CHÈN ĐÓ):\n"
            "   - Lời thoại nói về CẢM GIÁC CẦM NẮM, TRỌNG LƯỢNG, ĐỘ ĐẦM TAY, CẦM MỘT TAY, KÍCH THƯỚC:\n"
            "     -> BẮT BUỘC chèn B-Roll có topic 'tren_tay' (người dùng cầm máy trên tay, trải nghiệm thực tế).\n"
            "   - Lời thoại nói về KHUNG VIỀN, CẠNH BÊN, NÚT NGUỒN, NÚT ÂM LƯỢNG, CỔNG SẠC TYPE-C, LOA, VIỀN PHẲNG:\n"
            "     -> BẮT BUỘC chèn B-Roll có topic 'khung_vien' (cận cảnh khung viền kim loại, nút bấm, cổng sạc).\n"
            "   - Lời thoại nói về MẶT LƯNG, MÀU SẮC, CHẤT LIỆU KÍNH/NHÁM, HỌA TIẾT, LOGO, BÁM VÂN TAY/MỒ HÔI:\n"
            "     -> BẮT BUỘC chèn B-Roll có topic 'mat_lung' (cận cảnh mặt lưng, logo, màu sắc).\n"
            "   - Lời thoại nói về MÀN HÌNH, TẤM NỀN (OLED/AMOLED), ĐỘ SÁNG, 120HZ, TẦN SỐ QUÉT, VIỀN MỎNG, LƯỚT TIKTOK/WEB:\n"
            "     -> BẮT BUỘC chèn B-Roll có topic 'man_hinh' (màn hình hiển thị nội dung, viền mỏng).\n"
            "   - Lời thoại nói về CAMERA, CỤM CAMERA SAU, ỐNG KÍNH, 50MP, CẢM BIẾN, CHỤP ẢNH, QUAY PHIM, ĐÈN FLASH:\n"
            "     -> BẮT BUỘC chèn B-Roll có topic 'camera' (cận cảnh cụm camera sau và ống kính).\n"
            "   - Lời thoại nói về CHƠI GAME, TEST GAME, LIÊN QUÂN, PUBG, FPS, NHIỆT ĐỘ:\n"
            "     -> BẮT BUỘC chèn B-Roll cầm ngang chơi game thực tế.\n\n"
            "2. ĐỘ DÀI VÀ NHỊP ĐIỆU DỰNG PHIM (PACING):\n"
            "   - 'start': Trùng khớp giây bắt đầu của câu nói nhắc tới chi tiết đó.\n"
            "   - 'duration': Kéo dài tương ứng với đoạn nói về chi tiết đó (tối thiểu 3.0s, tối đa 6.5s hoặc bằng file_duration).\n"
            "   - Giữ khoảng cách tối thiểu 2.5s - 3.5s giữa 2 lần chèn để thấy mặt người dẫn (A-Roll), tạo nhịp thở tự nhiên.\n"
            "   - Luân phiên đổi góc máy B-Roll nếu có nhiều clip cùng chủ đề.\n"
            "   - KHÔNG chèn B-Roll vào những câu nói chào hỏi mở đầu, câu kết, hay nhận xét giá cả mà không tả chi tiết máy.\n\n"
            "YÊU CẦU: Trả về DUY NHẤT một chuỗi JSON hợp lệ theo định dạng:\n"
            '{\n  "placements": [\n    {\n      "broll_id": 0,\n      "start": 12.0,\n      "duration": 4.5,\n      "reason": "Khớp lời thoại mô tả cảm giác cầm nắm và trọng lượng máy"\n    }\n  ]\n}'
        )

        GEMINI_CASCADE_ORDER = [
            "gemini-2.5-flash",
            "gemini-3.5-flash",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.1-flash-lite",
            "gemini-2.5-flash-lite",
            "gemini-2.5-pro",
            "gemini-3.1-pro-preview",
            "gemini-3-flash-preview",
            "gemini-4-argon",
            "gemini-flash-latest"
        ]
        models_to_try = []
        if self.model and self.model != "auto":
            m_clean = self.model.replace("models/", "").strip()
            if m_clean in ["gemini-1.0-pro"]:
                m_clean = "gemini-2.5-flash"
            models_to_try.append(m_clean)
        for m in GEMINI_CASCADE_ORDER:
            if m not in models_to_try:
                models_to_try.append(m)

        # Chia nhỏ kịch bản thành các cửa sổ ngữ cảnh (mỗi cửa sổ ~45 câu, khoảng 2-3 phút)
        # để đảm bảo toàn bộ video 15-20 phút đều được đối soát kỹ lưỡng không bị bỏ sót phần sau!
        CHUNK_SIZE = 45
        OVERLAP = 5
        chunks = []
        i = 0
        while i < len(sentences):
            chunk = sentences[i : i + CHUNK_SIZE]
            chunks.append(chunk)
            if i + CHUNK_SIZE >= len(sentences):
                break
            i += (CHUNK_SIZE - OVERLAP)

        all_raw_placements = []

        for ch_idx, chunk_sentences in enumerate(chunks):
            transcript_summary = [
                {"id": s.get("id", idx), "start": s["start"], "end": s["end"], "text": s["text"]}
                for idx, s in enumerate(chunk_sentences)
            ]
            
            user_content = json.dumps({
                "chunk_info": f"Phần {ch_idx+1}/{len(chunks)} (từ giây {chunk_sentences[0]['start']} đến {chunk_sentences[-1]['end']})",
                "transcript": transcript_summary,
                "brolls": broll_summary
            }, ensure_ascii=False)

            payload = {
                "contents": [{"parts": [{"text": DIRECTOR_SYSTEM_PROMPT + "\n\nDỮ LIỆU ĐỐI SOÁT:\n" + user_content}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}
            }

            chunk_success = False

            while True:
                cur_key = self.get_current_key()
                if not cur_key:
                    break
                cleaned_key = cur_key.strip().replace('"', '').replace("'", "")
                key_had_429 = False

                for m in models_to_try:
                    clean_m = m.replace("models/", "").strip()
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent?key={cleaned_key}"
                    try:
                        req = urllib.request.Request(
                            url,
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST"
                        )
                        with urllib.request.urlopen(req, timeout=35) as response:
                            res_data = response.read().decode("utf-8")
                            res_json = json.loads(res_data)
                            candidates = res_json.get("candidates", [])
                            if candidates and "content" in candidates[0]:
                                parts = candidates[0]["content"].get("parts", [])
                                if parts:
                                    text_resp = next((p.get("text", "") for p in reversed(parts) if not p.get("thought") and p.get("text", "").strip()), parts[-1].get("text", ""))
                                    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", text_resp.strip())
                                    clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                                    parsed = json.loads(clean_text)
                                    raw_pls = parsed.get("placements", [])
                                    if raw_pls:
                                        all_raw_placements.extend(raw_pls)
                                    chunk_success = True
                                    if progress_callback:
                                        pct = 75 + int(((ch_idx + 1) / len(chunks)) * 15)
                                        progress_callback(
                                            f"Đạo diễn Gemini đã đối soát phần {ch_idx+1}/{len(chunks)} ({int(chunk_sentences[0]['start']//60)}:{int(chunk_sentences[0]['start']%60):02d} - {int(chunk_sentences[-1]['end']//60)}:{int(chunk_sentences[-1]['end']%60):02d})...",
                                            progress=pct
                                        )
                                    break
                    except urllib.error.HTTPError as h_err:
                        err_body = h_err.read().decode("utf-8", errors="ignore")
                        if h_err.code == 429:
                            key_had_429 = True
                            continue
                        elif h_err.code in [500, 503]:
                            time.sleep(1.0)
                            continue
                    except Exception as ex:
                        print(f"[Warning] Gemini Director error on chunk {ch_idx+1}: {ex}", file=sys.stderr)
                        continue

                if chunk_success:
                    break

                if key_had_429 and self.current_key_idx < len(self.api_keys) - 1:
                    self.rotate_key(reason="quota_exceeded")
                    continue
                else:
                    break

        if all_raw_placements:
            return self._build_placements(all_raw_placements, broll_clips, duration_mode, target_dur, min_gap)

        return None

    def _match_with_openai(self, sentences, broll_clips, duration_mode, target_dur, min_gap):
        """Dùng OpenAI GPT-4o-mini để chèn B-Roll thích ứng theo lời thoại."""
        cleaned_key = self.api_key.strip().replace('"', '').replace("'", "")
        transcript_summary = [
            {"id": i, "start": round(s["start"], 2), "end": round(s["end"], 2), "text": s["text"]}
            for i, s in enumerate(sentences)
        ]
        broll_summary = [
            {
                "broll_id": i,
                "name": b["name"],
                "tags": b.get("tags", []),
                "description": b.get("description", b["name"]),
                "duration": round(b.get("duration", 10.0), 2)
            }
            for i, b in enumerate(broll_clips)
        ]

        if duration_mode == "adaptive":
            rules = (
                "QUY TẮC DỰNG PHIM (CHẾ ĐỘ TỰ ĐỘNG THEO LỜI THOẠI - ADAPTIVE):\n"
                "1. B-Roll bắt đầu chính xác khi người nói bắt đầu nhắc tới chủ đề đó (start).\n"
                "2. Độ dài (duration) LINH HOẠT KHỚP ĐÚNG ĐỘ DÀI CÂU NÓI hoặc đoạn nhắc tới chi tiết đó (tối thiểu 2.5s, tối đa bằng độ dài file B-Roll hoặc 10s).\n"
                "3. TUYỆT ĐỐI không chèn sai chủ đề.\n"
                "4. Không chèn đè lên nhau."
            )
        else:
            rules = (
                f"QUY TẮC DỰNG PHIM:\n"
                f"1. Mỗi đoạn B-Roll kéo dài {target_dur} giây.\n"
                f"2. Khoảng cách tối thiểu giữa 2 lần chèn là {min_gap} giây.\n"
                f"3. TUYỆT ĐỐI không chèn sai chủ đề."
            )

        prompt = (
            "Bạn là đạo diễn dựng phim chuyên nghiệp. Hãy xem danh sách câu nói video chính (A-Roll) và danh sách clip B-Roll.\n"
            + rules + "\n\n"
            "YÊU CẦU ĐẦU RA: Trả về DUY NHẤT một đối tượng JSON hợp lệ (không kèm markdown):\n"
            '{\n'
            '  "placements": [\n'
            '    {\n'
            '      "broll_id": 0,\n'
            '      "start": 12.5,\n'
            '      "duration": 4.5,\n'
            '      "reason": "Khớp câu nói nhắc đến cụm 3 camera sau"\n'
            '    }\n'
            '  ]\n'
            '}'
        )

        user_content = json.dumps({"transcript": transcript_summary[:80], "brolls": broll_summary}, ensure_ascii=False)
        url = "https://api.openai.com/v1/chat/completions"
        payload = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": "DỮ LIỆU ĐỐI SOÁT:\n" + user_content}
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {cleaned_key}"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            res_data = response.read().decode("utf-8")
            res_json = json.loads(res_data)
            choices = res_json.get("choices", [])
            if choices and "message" in choices[0]:
                content = choices[0]["message"].get("content", "")
                clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", content.strip())
                clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                parsed = json.loads(clean_text)
                raw_placements = parsed.get("placements", [])
                if raw_placements:
                    return self._build_placements(raw_placements, broll_clips, duration_mode, target_dur, min_gap)

        return None

    def _build_placements(self, raw_placements, broll_clips, duration_mode, target_dur, min_gap):
        """Xây dựng và chuẩn hóa danh sách B-roll chèn vào timeline."""
        results = []
        actual_min_gap = 0.5 if duration_mode == "adaptive" else min_gap
        last_end = -actual_min_gap

        raw_placements.sort(key=lambda x: float(x.get("start", 0)))

        for p in raw_placements:
            b_idx = p.get("broll_id")
            if b_idx is not None and 0 <= b_idx < len(broll_clips):
                b_clip = broll_clips[b_idx]
                p_start = float(p.get("start", 0))
                clip_file_dur = float(b_clip.get("duration", 0))

                if duration_mode == "adaptive":
                    raw_dur = float(p.get("duration", 0))
                    if raw_dur > 0:
                        dur = max(2.5, min(raw_dur, clip_file_dur if clip_file_dur > 0 else 10.0, 10.0))
                    else:
                        dur = max(2.5, min(clip_file_dur if clip_file_dur > 0 else 5.0, 6.0))
                else:
                    dur = target_dur
                    if clip_file_dur > 0 and clip_file_dur < target_dur:
                        dur = clip_file_dur

                p_end = p_start + dur

                if p_start >= last_end + actual_min_gap:
                    results.append({
                        "id": f"broll-{len(results)+1}",
                        "path": b_clip["path"],
                        "name": b_clip["name"],
                        "thumbnail": b_clip.get("thumbnail", ""),
                        "start": round(p_start, 2),
                        "end": round(p_end, 2),
                        "duration": round(dur, 2),
                        "reason": p.get("reason", "Khớp ngữ cảnh AI"),
                        "muted": True
                    })
                    last_end = p_end

        return results

    def _match_with_smart_local(self, sentences, broll_clips, duration_mode, target_dur, min_gap, density="standard"):
        """
        Bộ Đối Soát Ngữ Nghĩa Chuyên Sâu & Khoa Học (100% Offline):
        - Phân loại toàn bộ câu nói A-Roll thành 6 chủ đề phần cứng điện thoại chuẩn xác:
          + tren_tay: cảm giác cầm nắm, trọng lượng, đầm tay, cầm trên tay, độ mỏng nhẹ, kích thước
          + khung_vien: khung viền, cạnh viền, viền phẳng, nút bấm, phím nguồn, âm lượng, cổng sạc, loa
          + mat_lung: mặt lưng, mặt sau, kính nhám, màu sắc (tím, xám, bạc...), logo Redmi, bám vân tay
          + man_hinh: màn hình, tấm nền AMOLED/OLED, 120Hz, tần số quét, độ sáng, viền mỏng, xem video
          + camera: camera sau, cụm cam, ống kính, 50MP, cảm biến, chụp ảnh, quay video, đèn flash
          + choi_game: chơi game, liên quân, pubg, fps, hiệu năng, nhiệt độ
        - Khớp trực tiếp với các clip B-Roll có primary_topic tương ứng đã được AI nhận diện.
        - Gom nhóm các câu nói liền mạch và tính thời lượng chèn thích ứng tự nhiên theo câu nói.
        """
        results = []
        actual_min_gap = 2.5 if duration_mode == "adaptive" else min_gap
        last_end = -actual_min_gap

        if not sentences or not broll_clips:
            return []

        # Danh mục từ khóa chuyên sâu phân loại A-Roll (tiếng Việt chuẩn)
        TOPIC_GROUPS = [
            ("tren_tay", [
                "cảm giác cầm", "cầm nắm", "cầm trên tay", "trên tay", "đầm tay", "vừa tay",
                "ôm tay", "trọng lượng", "gam", "nặng", "nhẹ", "dày", "mỏng", "kích thước",
                "trải nghiệm cầm", "mỏi tay", "cầm máy", "cầm một tay", "cầm hai tay", "cầm con này"
            ], 6.0),
            ("khung_vien", [
                "khung viền", "cạnh viền", "viền máy", "viền phẳng", "viền kim loại", "viền nhựa",
                "nút bấm", "phím bấm", "nút nguồn", "phím âm lượng", "tăng giảm âm lượng",
                "cổng sạc", "type-c", "type c", "dải loa", "loa kép", "jack 3.5", "jack tai nghe",
                "cạnh bên", "cạnh đáy", "cạnh trên", "vân tay cạnh bên", "vát phẳng"
            ], 5.5),
            ("mat_lung", [
                "mặt lưng", "lưng máy", "mặt sau", "kính nhám", "nhám mờ", "màu sắc", "màu tím",
                "màu bạc", "màu xám", "màu xanh", "màu đen", "chất liệu", "hoàn thiện",
                "bám vân tay", "mồ hôi", "logo redmi", "logo", "họa tiết", "nhựa bóng", "lưng kính"
            ], 5.5),
            ("man_hinh", [
                "màn hình", "hiển thị", "oled", "amoled", "display", "tấm nền", "120hz",
                "tần số quét", "độ sáng", "nits", "viền màn hình", "viền mỏng", "nốt ruồi",
                "tai thỏ", "full hd", "vuốt chạm", "màu sắc rực rỡ", "lướt web", "xem video", "tiktok", "youtube"
            ], 5.0),
            ("camera", [
                "camera", "cụm camera", "cụm cam", "ống kính", "mắt cam", "mắt camera",
                "chụp ảnh", "bức ảnh", "quay video", "quay phim", "50mp", "108mp", "50 megapixel",
                "cảm biến", "tele", "zoom", "góc rộng", "siêu rộng", "xóa phông", "đèn flash", "lồi", "chụp đêm"
            ], 5.0),
            ("choi_game", [
                "chơi game", "liên quân", "pubg", "genshin", "hiệu năng", "chip", "fps", "combat", "nhiệt độ"
            ], 4.5)
        ]

        broll_meta = []
        for idx, b in enumerate(broll_clips):
            tags = set([t.lower().strip() for t in b.get("tags", []) if len(t.strip()) > 1])
            desc = b.get("description", "").lower()
            name = b.get("name", "").lower()
            topic = b.get("primary_topic", "chi_tiet")
            full_text = f"{name} {desc} {topic} " + " ".join(tags)
            broll_meta.append({
                "idx": idx,
                "clip": b,
                "topic": topic,
                "full_text": full_text,
                "tags": tags
            })

        # 1. Chấm điểm và phân loại từng câu A-Roll
        scored_sentences = []
        for s_idx, s in enumerate(sentences):
            s_text = s["text"].lower()
            best_topic = None
            best_cue = None
            best_weight = 0.0

            for topic_id, keywords, weight in TOPIC_GROUPS:
                for kw in keywords:
                    if kw in s_text:
                        w_score = weight + (len(kw) * 0.1)
                        if w_score > best_weight:
                            best_weight = w_score
                            best_topic = topic_id
                            best_cue = kw

            if best_topic:
                scored_sentences.append({
                    "sent_idx": s_idx,
                    "start": s["start"],
                    "end": s["end"],
                    "text": s["text"],
                    "topic": best_topic,
                    "cue": best_cue,
                    "weight": best_weight
                })

        scored_sentences.sort(key=lambda x: x["start"])

        # 2. Gom nhóm các câu liền kề cùng chủ đề để xác định trọn vẹn đoạn diễn giải
        topic_blocks = []
        cur_block = None
        for cs in scored_sentences:
            if cur_block is None:
                cur_block = {
                    "topic": cs["topic"],
                    "start": cs["start"],
                    "end": cs["end"],
                    "cues": [cs["cue"]],
                    "sentences": [cs]
                }
            else:
                if cs["topic"] == cur_block["topic"] and (cs["start"] - cur_block["end"]) <= 3.5:
                    cur_block["end"] = cs["end"]
                    cur_block["cues"].append(cs["cue"])
                    cur_block["sentences"].append(cs)
                else:
                    topic_blocks.append(cur_block)
                    cur_block = {
                        "topic": cs["topic"],
                        "start": cs["start"],
                        "end": cs["end"],
                        "cues": [cs["cue"]],
                        "sentences": [cs]
                    }
        if cur_block:
            topic_blocks.append(cur_block)

        used_broll_indices = set()
        topic_usage_counter = {}

        TOPIC_NAMES_VI = {
            "camera": "Camera & Ống Kính",
            "man_hinh": "Màn Hình Hiển Thị",
            "mat_lung": "Mặt Lưng & Kính Nhám",
            "khung_vien": "Khung Viền & Nút Bấm",
            "tren_tay": "Cảm Giác Cầm Nắm Trên Tay",
            "choi_game": "Trải Nghiệm Chơi Game"
        }

        # 3. Khớp chính xác B-Roll theo primary_topic
        for block in topic_blocks:
            b_st = block["start"]
            if b_st < last_end + actual_min_gap:
                continue

            topic_id = block["topic"]
            cues = block["cues"]

            # Lọc danh sách clip B-Roll thuộc chủ đề này
            matching_clips = [bm for bm in broll_meta if bm["topic"] == topic_id]
            if not matching_clips:
                # Nếu không khớp topic trực tiếp, tìm theo từ khóa
                topic_kws = dict([(t[0], t[1]) for t in TOPIC_GROUPS]).get(topic_id, [])
                matching_clips = [bm for bm in broll_meta if any(kw in bm["full_text"] for kw in topic_kws)]

            if not matching_clips:
                continue

            # Ưu tiên clip chưa dùng
            unused_matches = [bm for bm in matching_clips if bm["idx"] not in used_broll_indices]
            if unused_matches:
                best_bm = unused_matches[0]
            else:
                # Nếu đã dùng hết, xoay tua theo chỉ số sử dụng
                counter = topic_usage_counter.get(topic_id, 0)
                best_bm = matching_clips[counter % len(matching_clips)]
                topic_usage_counter[topic_id] = counter + 1

            best_b_idx = best_bm["idx"]
            b_clip = broll_clips[best_b_idx]
            clip_dur = float(b_clip.get("duration", 0))

            if duration_mode == "adaptive":
                spoken_dur = block["end"] - block["start"]
                # Thích ứng theo độ dài lời nói: min 3.0s, max 6.5s hoặc bằng clip_dur
                dur = max(3.0, min(spoken_dur + 0.5, clip_dur if clip_dur > 0 else 6.5, 6.5))
            else:
                dur = target_dur
                if clip_dur > 0 and clip_dur < target_dur:
                    dur = clip_dur

            p_start = b_st
            p_end = p_start + dur

            topic_vi = TOPIC_NAMES_VI.get(topic_id, "Ngữ Cảnh")
            cue_str = cues[0] if cues else ""
            reason_msg = f"Khớp {topic_vi}: '{cue_str}'"
            if duration_mode == "adaptive":
                reason_msg += f" (Khớp câu nói {dur:.1f}s)"

            results.append({
                "id": f"broll-{len(results)+1}",
                "path": b_clip["path"],
                "name": b_clip["name"],
                "thumbnail": b_clip.get("thumbnail", ""),
                "start": round(p_start, 2),
                "end": round(p_end, 2),
                "duration": round(dur, 2),
                "reason": reason_msg,
                "muted": True
            })
            used_broll_indices.add(best_b_idx)
            last_end = p_end

        results.sort(key=lambda x: x["start"])
        return results
