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
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from cache_utils import get_autocut_cache_dir, compute_file_fingerprint


def _win_no_window():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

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


_PROTECTED_AROLL_CUES = (
    "xin chào anh em", "chào mừng anh em", "hello anh em", "chào các bạn",
    "đừng quên bấm đăng ký", "nhấn đăng ký kênh", "like và subscribe", "subscribe kênh",
    "link mua hàng", "giỏ hàng", "phần mô tả", "áp mã voucher", "mã giảm giá",
    "nhìn trực tiếp vào đây", "xem trực tiếp trên màn hình", "ảnh mình chụp thực tế",
    "video quay thử", "test thử mic", "cảm ơn anh em đã xem", "hẹn gặp lại anh em"
)


def _is_protected_aroll_sentence(text):
    """Bảo vệ các câu chào, CTA, mã giảm giá hoặc đang live-demo thực tế không để B-Roll đè mất A-Roll."""
    t = (text or "").lower().strip()
    if not t:
        return False
    return any(cue in t for cue in _PROTECTED_AROLL_CUES)


def _compute_protected_zones(sentences):
    """Tính khoảng Pass-Through Intro đầu & Outro cuối theo chuẩn Đức Biết Tech (~8% đầu tối đa 7s, ~10% cuối tối đa 12s)."""
    if not sentences:
        return (0.0, 0.0), (1e9, 1e9)
    total_dur = max(float(s.get("end", 0)) for s in sentences)
    if total_dur < 25.0:
        return (0.0, 0.0), (total_dur + 1.0, total_dur + 2.0)
    intro_end = min(7.0, round(total_dur * 0.08, 2))
    outro_start = max(intro_end + 4.0, total_dur - min(12.0, round(total_dur * 0.10, 2)))
    return (0.0, intro_end), (outro_start, total_dur + 1.0)


def _allocate_broll_source_start(b_clip, target_dur, used_windows_map):
    """
    Chọn mốc SOURCE IN (broll_start) thông minh:
    - Lần dùng đầu tiên: bắt đầu tại best_in_sec (bỏ qua rung tay đầu clip ~0.6-1.2s).
    - Nếu dùng lại clip dài trong cùng video: dịch sang đoạn chưa dùng của clip để tránh lặp frame y hệt.
    """
    b_path = b_clip.get("path", "")
    clip_dur = float(b_clip.get("duration") or 0.0)
    raw_best = b_clip.get("best_in_sec")
    if raw_best is not None:
        base_in = max(0.0, float(raw_best))
    else:
        base_in = 1.0 if clip_dur >= 6.0 else (0.6 if clip_dur >= 4.0 else 0.0)

    if clip_dur <= 0:
        return round(base_in, 2)

    max_valid_start = max(0.0, clip_dur - max(0.5, target_dur))
    used_list = used_windows_map.setdefault(b_path, [])
    if not used_list:
        cand = min(base_in, max_valid_start)
        used_list.append((cand, cand + target_dur))
        return round(cand, 2)

    last_used_end = max(end_t for _, end_t in used_list)
    if last_used_end + 0.5 <= max_valid_start:
        cand = last_used_end + 0.4
    elif base_in + (len(used_list) * target_dur * 0.65) <= max_valid_start:
        cand = base_in + (len(used_list) * target_dur * 0.65)
    else:
        # Xoay nhẹ về đoạn giữa/đầu khác với lần ngay trước đó
        cand = max_valid_start * 0.5 if abs(used_list[-1][0] - base_in) < 0.8 else min(base_in, max_valid_start)

    cand = max(0.0, min(cand, max_valid_start))
    used_list.append((cand, cand + target_dur))
    return round(cand, 2)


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
        env_bin = os.environ.get("FFMPEG_BIN", "")
        default_ffmpeg = os.path.join(env_bin, "ffmpeg.exe") if env_bin else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "bin", "ffmpeg.exe")
        default_ffprobe = os.path.join(env_bin, "ffprobe.exe") if env_bin else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "bin", "ffprobe.exe")
        self.ffmpeg_path = shutil.which("ffmpeg") or (default_ffmpeg if os.path.isfile(default_ffmpeg) else r"C:\\Program Files\\Auto Cut Video AI\\resources\\bin\\ffmpeg.exe")
        self.ffprobe_path = shutil.which("ffprobe") or (default_ffprobe if os.path.isfile(default_ffprobe) else r"C:\\Program Files\\Auto Cut Video AI\\resources\\bin\\ffprobe.exe")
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

        if self.ffmpeg_path:
            out_thumb = os.path.join(get_autocut_cache_dir("temp"), f"thumb_{uuid.uuid4().hex[:8]}.jpg")
            try:
                thumb_time = max(0.5, min(info["duration"] * 0.45, 2.0))
                cmd = [
                    self.ffmpeg_path, "-y",
                    "-ss", str(thumb_time),
                    "-i", file_path,
                    "-vframes", "1",
                    "-vf", "scale=320:-1",
                    "-q:v", "4",
                    out_thumb
                ]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, creationflags=_win_no_window())
                if os.path.exists(out_thumb):
                    with open(out_thumb, "rb") as f:
                        b64 = base64.b64encode(f.read()).decode("utf-8")
                        info["thumbnail"] = f"data:image/jpeg;base64,{b64}"
            except Exception as e:
                print(f"[Warning] Cannot extract B-roll thumbnail: {e}", file=sys.stderr)
            finally:
                if os.path.exists(out_thumb):
                    try:
                        os.remove(out_thumb)
                    except Exception:
                        pass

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

    def _estimate_steady_in_point(self, file_path, duration=None):
        """Ước lượng điểm vào (best_in_sec) ổn định, tránh rung tay giây đầu khi bấm máy."""
        dur = float(duration or 0.0)
        if dur <= 0 and os.path.isfile(file_path):
            try:
                import av
                with av.open(file_path) as c:
                    if c.duration:
                        dur = float(c.duration / 1000000.0)
            except Exception:
                dur = 0.0
        if dur >= 6.0:
            return 1.0
        if dur >= 4.0:
            return 0.6
        return 0.0

    def _extract_broll_frames_and_sharpness(self, file_path):
        """
        Trích xuất 4 khung hình tại [15%, 38%, 62%, 85%] kèm điểm độ nét (Laplacian variance)
        và độ sáng trung bình, tự động tính auto_best_in_sec né các khung bị rung/mờ/tối.
        """
        pcts = [0.15, 0.38, 0.62, 0.85]
        frames_imgs = []
        timestamps = []
        sharp_scores = []
        dur_sec = 10.0

        try:
            import av
            import cv2
            import numpy as np
            with av.open(file_path) as container:
                vs = next((s for s in container.streams if s.type == "video"), None)
                if vs:
                    if container.duration:
                        dur_sec = float(container.duration / 1000000.0)
                    elif vs.duration and vs.time_base:
                        dur_sec = float(vs.duration * vs.time_base)
                    dur_sec = max(1.0, dur_sec)
                    for p in pcts:
                        t_sec = round(dur_sec * p, 2)
                        target_pts = int((dur_sec * p) / vs.time_base) if vs.time_base else int(t_sec * 1000)
                        try:
                            container.seek(target_pts, stream=vs)
                            for frame in container.decode(vs):
                                img = frame.to_image().convert("RGB")
                                img_small = img.resize((480, 270))
                                gray = cv2.cvtColor(np.asarray(img_small), cv2.COLOR_RGB2GRAY)
                                lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                                mean_luma = float(np.mean(gray))
                                if mean_luma < 18.0 or mean_luma > 248.0:
                                    lap_var *= 0.25
                                frames_imgs.append(img_small)
                                timestamps.append(t_sec)
                                sharp_scores.append(round(lap_var, 2))
                                break
                        except Exception:
                            continue
        except Exception:
            pass

        auto_best_in_sec = self._estimate_steady_in_point(file_path, dur_sec)
        if timestamps and sharp_scores:
            max_s = max(sharp_scores)
            if max_s > 0:
                chosen = None
                for ts, sc in zip(timestamps, sharp_scores):
                    if ts >= 0.4 and sc >= max_s * 0.75:
                        chosen = ts
                        break
                if chosen is None:
                    if sharp_scores[0] < max_s * 0.55 and len(timestamps) > 1:
                        chosen = timestamps[1]
                    else:
                        chosen = timestamps[int(sharp_scores.index(max_s))]
                auto_best_in_sec = round(max(0.0, min(chosen, max(0.0, dur_sec - 2.0))), 2)

        return frames_imgs, timestamps, sharp_scores, auto_best_in_sec

    def _extract_broll_contact_sheet(self, file_path, out_jpg_path, return_details=False):
        """
        Trích xuất Contact Sheet 2x2 gồm 4 khung hình có đóng dấu thời gian (15%, 38%, 62%, 85%)
        để AI Vision nhìn toàn cảnh diễn biến clip B-Roll & chọn best_in_sec chuẩn xác.
        """
        frames_imgs, timestamps, sharp_scores, auto_best = self._extract_broll_frames_and_sharpness(file_path)

        try:
            from PIL import Image, ImageDraw
            if frames_imgs:
                sheet = Image.new("RGB", (960, 540), (14, 14, 18))
                draw = ImageDraw.Draw(sheet)
                coords = [(0, 0), (480, 0), (0, 270), (480, 270)]
                for idx in range(min(4, len(frames_imgs))):
                    cx, cy = coords[idx]
                    sheet.paste(frames_imgs[idx], (cx, cy))
                    label = f"t={timestamps[idx]:.1f}s"
                    draw.rectangle([cx + 8, cy + 8, cx + 82, cy + 28], fill=(0, 0, 0))
                    draw.text((cx + 14, cy + 12), label, fill=(255, 220, 100))
                sheet.save(out_jpg_path, "JPEG", quality=85)
                if os.path.isfile(out_jpg_path):
                    if return_details:
                        return True, auto_best, frames_imgs, timestamps, sharp_scores
                    return True
        except Exception:
            pass

        if self.ffmpeg_path:
            cmd = [
                self.ffmpeg_path, "-y",
                "-ss", "1.2",
                "-i", file_path,
                "-vframes", "1",
                "-vf", "scale=640:-1",
                "-q:v", "4",
                out_jpg_path
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, creationflags=_win_no_window())
            if os.path.isfile(out_jpg_path):
                if return_details:
                    return True, auto_best, frames_imgs, timestamps, sharp_scores
                return True
        if return_details:
            return False, auto_best, [], [], []
        return False

    def analyze_broll_vision_gemini(self, file_path, temp_dir):
        """Sử dụng Google Gemini Vision Multimodal nhận diện Contact Sheet 2x2 video B-Roll."""
        if not self.api_key:
            self.api_error_occurred = True
            self.api_error_message = "Chưa có Google Gemini API Key"
            return None

        cleaned_key = self.api_key.strip().replace('"', '').replace("'", "")
        keyframe_path = os.path.join(get_autocut_cache_dir("temp"), f"vision_gemini_{uuid.uuid4().hex[:8]}.jpg")
        try:
            extracted = self._extract_broll_contact_sheet(file_path, keyframe_path)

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
                "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 (từ đầu đến cuối) của 1 clip B-Roll.\n"
                "Nếu là đồ công nghệ, ưu tiên nhóm: man_hinh | camera | mat_lung | khung_vien | ban_phim | tren_tay | choi_game | phu_kien.\n"
                "Nếu thuộc lĩnh vực khác (Vlog, Ẩm thực, Du lịch, Nội thất, Mỹ phẩm...), chọn nhóm: am_thuc | do_uong | du_lich | phong_canh | khong_gian | lam_viec | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu.\n"
                "Đồng thời nhìn nhãn thời gian t=...s để chọn 'best_in_sec' (giây bắt đầu rõ nét, không rung mờ).\n\n"
                "Trả về DUY NHẤT một đối tượng JSON hợp lệ:\n"
                "{\n"
                '  "primary_topic": "tên_nhóm_phù_hợp_nhất",\n'
                '  "secondary_topics": ["topic phụ nếu có"],\n'
                '  "shot_type": "closeup | medium | wide | hands_on | pan | gameplay",\n'
                '  "best_in_sec": 1.0,\n'
                '  "description": "Mô tả ngắn gọn tiếng Việt nêu rõ vật thể/hành động trong ảnh (tối đa 16 từ)",\n'
                '  "tags": ["từ khóa 1", "từ khóa 2", "từ khóa 3", "từ khóa 4", "từ khóa 5"]\n'
                "}"
            )

            GEMINI_CASCADE_ORDER = [
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
                "gemini-2.0-flash",
                "gemini-2.0-flash-lite",
                "gemini-2.5-pro",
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
                                    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", text_resp.strip())
                                    clean_text = re.sub(r"\n?```$", "", clean_text).strip()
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
                        if h_err.code in [400, 403] and (
                            "API_KEY_INVALID" in err_body
                            or "API key not valid" in err_body
                            or "PERMISSION_DENIED" in err_body
                        ):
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
        finally:
            if os.path.exists(keyframe_path):
                try:
                    os.remove(keyframe_path)
                except Exception:
                    pass
        return None

    def analyze_broll_vision_gemini_batch(self, clips_batch, temp_dir):
        """
        Gửi gộp tối đa 5 tấm Contact Sheet 2x2 vào MỘT request Gemini Vision duy nhất.
        Giảm 80% số request API, triệt tiêu lỗi 429 Quota & tăng tốc nhận diện gấp 4-5 lần.
        """
        if not self.api_key or not clips_batch:
            return {}

        sheet_entries = []
        tmp_paths = []
        try:
            def _prep(idx_clip):
                b_idx, clip = idx_clip
                tmp_jpg = os.path.join(get_autocut_cache_dir("temp"), f"vbatch_{b_idx}_{uuid.uuid4().hex[:6]}.jpg")
                ok, auto_best, _, _, _ = self._extract_broll_contact_sheet(clip["path"], tmp_jpg, return_details=True)
                if ok and os.path.isfile(tmp_jpg):
                    with open(tmp_jpg, "rb") as f:
                        img_b64 = base64.b64encode(f.read()).decode("utf-8")
                    return b_idx, clip, tmp_jpg, img_b64, auto_best
                return b_idx, clip, tmp_jpg, None, auto_best

            with ThreadPoolExecutor(max_workers=min(4, len(clips_batch))) as ex:
                for b_idx, clip, tmp_jpg, img_b64, auto_best in ex.map(_prep, enumerate(clips_batch)):
                    tmp_paths.append(tmp_jpg)
                    if clip.get("best_in_sec") is None or float(clip.get("best_in_sec") or 0) <= 0.1:
                        clip["best_in_sec"] = auto_best
                    if img_b64:
                        sheet_entries.append((b_idx, clip["name"], img_b64, auto_best))

            if not sheet_entries:
                return {}

            batch_prompt = (
                f"Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Bên dưới là {len(sheet_entries)} ảnh lưới 2x2 (có đóng dấu t=...s) của {len(sheet_entries)} clip B-Roll.\n"
                "Hãy phân tích CHÍNH XÁC từng clip theo đúng chỉ số clip_index:\n"
                "- Công nghệ: man_hinh | camera | mat_lung | khung_vien | ban_phim | tren_tay | choi_game | phu_kien\n"
                "- Đa lĩnh vực khác: am_thuc | do_uong | du_lich | phong_canh | khong_gian | lam_viec | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu\n"
                "- Chọn best_in_sec rõ nét nhất và viết 5-7 tags tiếng Việt mô tả trực tiếp cảnh quay.\n\n"
                'Trả về DUY NHẤT JSON: {"clips": [{"clip_index": 0, "primary_topic": "...", "secondary_topics": [], "shot_type": "closeup", "best_in_sec": 1.0, "description": "...", "tags": ["..."]}]}'
            )

            parts = [{"text": batch_prompt}]
            for b_idx, cname, img_b64, auto_best in sheet_entries:
                parts.append({"text": f"CLIP_INDEX={b_idx} | file={cname} | gợi_ý_nét={auto_best}s"})
                parts.append({"inline_data": {"mime_type": "image/jpeg", "data": img_b64}})

            GEMINI_CASCADE_ORDER = [
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
                "gemini-2.0-flash",
                "gemini-2.0-flash-lite",
                "gemini-2.5-pro",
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
                "contents": [{"parts": parts}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}
            }

            while True:
                cur_key = self.get_current_key()
                if not cur_key:
                    self.api_error_occurred = True
                    self.api_error_message = "Tất cả các Gemini API Key đều đã hết hạn mức (Quota Exceeded)"
                    return {}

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
                        with urllib.request.urlopen(req, timeout=55) as response:
                            res_json = json.loads(response.read().decode("utf-8"))
                            cands = res_json.get("candidates", [])
                            if cands and "content" in cands[0]:
                                rparts = cands[0]["content"].get("parts", [])
                                if rparts:
                                    text_resp = next((p.get("text", "") for p in reversed(rparts) if not p.get("thought") and p.get("text", "").strip()), rparts[-1].get("text", ""))
                                    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", text_resp.strip())
                                    clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                                    parsed = json.loads(clean_text)
                                    out_map = {}
                                    for item in parsed.get("clips", []):
                                        if isinstance(item, dict) and "clip_index" in item and item.get("description"):
                                            cidx = int(item["clip_index"])
                                            pt = item.get("primary_topic", "")
                                            tgs = item.get("tags", []) or []
                                            if pt and pt not in tgs:
                                                tgs.insert(0, pt)
                                            item["tags"] = tgs
                                            out_map[cidx] = item
                                    if out_map:
                                        return out_map
                    except urllib.error.HTTPError as h_err:
                        err_body = h_err.read().decode("utf-8", errors="ignore")
                        if h_err.code in [400, 403] and ("API_KEY_INVALID" in err_body or "API key not valid" in err_body or "PERMISSION_DENIED" in err_body):
                            self.rotate_key(reason="invalid")
                            key_has_429 = True
                            break
                        elif "RESOURCE_EXHAUSTED" in err_body or h_err.code == 429:
                            key_has_429 = True
                            continue
                        elif h_err.code in [500, 503]:
                            time.sleep(1.0)
                            continue
                    except Exception:
                        continue

                if self.current_key_idx < len(self.api_keys) - 1 and key_has_429:
                    self.rotate_key(reason="quota_exceeded")
                    continue
                break
            return {}
        finally:
            for tp in tmp_paths:
                if tp and os.path.isfile(tp):
                    try:
                        os.remove(tp)
                    except Exception:
                        pass

    def analyze_broll_vision_ollama(self, file_path, temp_dir, model_name=None):
        """
        Sử dụng mô hình Vision đỉnh cao trên Ollama (Qwen2.5-VL hoặc Gemma 4)
        chạy 100% Offline trên GPU CUDA.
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

        keyframe_path = os.path.join(get_autocut_cache_dir("temp"), f"vision_ollama_{uuid.uuid4().hex[:8]}.jpg")
        try:
            if not self._extract_broll_contact_sheet(file_path, keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            prompt = (
                "Bạn là đạo diễn dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 có nhãn t=...s của clip B-Roll.\n"
                "Nếu là đồ công nghệ, chọn nhóm: man_hinh | camera | mat_lung | khung_vien | ban_phim | tren_tay | choi_game | phu_kien.\n"
                "Nếu thuộc lĩnh vực khác (Vlog, Ẩm thực, Du lịch, Nội thất, Mỹ phẩm...), chọn nhóm: am_thuc | do_uong | du_lich | phong_canh | khong_gian | lam_viec | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu.\n"
                "Trả về DUY NHẤT một chuỗi JSON hợp lệ:\n"
                '{\n  "primary_topic": "tên_nhóm_phù_hợp",\n  "secondary_topics": [],\n  "shot_type": "closeup | medium | wide | hands_on | pan | gameplay",\n  "best_in_sec": 1.0,\n  "description": "Mô tả ngắn gọn tiếng Việt tối đa 15 từ nêu rõ chi tiết trong ảnh",\n  "tags": ["tag1", "tag2", "tag3", "tag4"]\n}'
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
        finally:
            if os.path.exists(keyframe_path):
                try:
                    os.remove(keyframe_path)
                except Exception:
                    pass
        return None

    def analyze_broll_vision_openai(self, file_path, temp_dir):
        """Sử dụng OpenAI GPT-4o-mini Vision để nhận diện nội dung video B-Roll."""
        if not self.api_key:
            return None

        keyframe_path = os.path.join(get_autocut_cache_dir("temp"), f"vision_oai_{uuid.uuid4().hex[:8]}.jpg")
        try:
            if not self._extract_broll_contact_sheet(file_path, keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            prompt = (
                "Bạn là đạo diễn dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 có nhãn t=...s của clip B-Roll.\n"
                "Nếu là đồ công nghệ, chọn nhóm: man_hinh | camera | mat_lung | khung_vien | ban_phim | tren_tay | choi_game | phu_kien.\n"
                "Nếu thuộc lĩnh vực khác, chọn: am_thuc | do_uong | du_lich | phong_canh | khong_gian | lam_viec | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu.\n"
                "Trả về DUY NHẤT một đối tượng JSON:\n"
                '{\n  "primary_topic": "tên_nhóm_phù_hợp",\n  "secondary_topics": [],\n  "shot_type": "closeup | medium | wide | hands_on | pan | gameplay",\n  "best_in_sec": 1.0,\n  "description": "Mô tả ngắn gọn tiếng Việt (tối đa 15 từ)",\n  "tags": ["tag1", "tag2", "tag3", "tag4"]\n}'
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
                    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", content.strip())
                    clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                    return json.loads(clean_text)
        except Exception as e:
            print(f"[Warning] OpenAI Vision analysis failed for {file_path}: {e}", file=sys.stderr)
            return None
        finally:
            if os.path.exists(keyframe_path):
                try:
                    os.remove(keyframe_path)
                except Exception:
                    pass
        return None

    def analyze_broll_vision_onnx(self, file_path):
        """Phân tích ngữ nghĩa B-Roll 100% Offline bằng CLIP ViT-B-32 ONNX + chấm điểm độ nét."""
        try:
            from onnx_vision_engine import get_onnx_clip_engine
            engine = get_onnx_clip_engine()
            if not engine.is_ready():
                return None
            frames_imgs, timestamps, sharp_scores, auto_best = self._extract_broll_frames_and_sharpness(file_path)
            if not frames_imgs:
                return None
            res = engine.analyze_frames(frames_imgs, timestamps=timestamps, sharp_scores=sharp_scores)
            if res and res.get("best_in_sec") is None:
                res["best_in_sec"] = auto_best
            return res
        except Exception as ex:
            print(f"[Warning] ONNX CLIP Vision failed for {os.path.basename(file_path)}: {ex}", file=sys.stderr)
            return None

    def analyze_broll_vision_local(self, file_path, temp_dir):
        """
        Phân tích thị giác AI Offline 100%:
        1. CLIP ViT-B-32 ONNX (mọi GPU/CPU, không cần cài thêm Ollama).
        2. Ollama Vision (nếu đang bật) -> fallback OpenCV heuristic.
        """
        res_onnx = self.analyze_broll_vision_onnx(file_path)
        if res_onnx:
            return res_onnx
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
        temp_dir = get_autocut_cache_dir("temp")
        force_refresh = bool(settings.get("force_refresh", False))

        # 0. Nạp bộ nhớ đệm nhãn thị giác B-Roll từ cache tập trung
        vision_cache_file = os.path.join(get_autocut_cache_dir("broll"), "vision_cache_v4.json")
        vision_cache = {}
        if os.path.isfile(vision_cache_file):
            try:
                with open(vision_cache_file, "r", encoding="utf-8") as vc_f:
                    loaded_vc = json.load(vc_f)
                    if isinstance(loaded_vc, dict):
                        vision_cache = loaded_vc
            except Exception:
                vision_cache = {}

        # 1. Đo chính xác thời lượng từng video B-Roll & khôi phục nhãn từ cache nếu không ép làm mới
        for b in broll_clips:
            if not b.get("tags"):
                b["tags"] = self.extract_tags_from_filename(b.get("name") or os.path.basename(b["path"]))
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

            if not force_refresh and not b.get("description") and os.path.isfile(b["path"]):
                try:
                    fp = compute_file_fingerprint(b["path"], extra=f"vision_v4_{self.engine}")
                    cached_item = vision_cache.get(fp) or vision_cache.get(compute_file_fingerprint(b["path"], extra="vision_v4_any"))
                    if isinstance(cached_item, dict) and cached_item.get("description"):
                        b["description"] = cached_item["description"]
                        if cached_item.get("primary_topic"):
                            b["primary_topic"] = cached_item["primary_topic"]
                        if cached_item.get("secondary_topics"):
                            b["secondary_topics"] = cached_item["secondary_topics"]
                        if cached_item.get("shot_type"):
                            b["shot_type"] = cached_item["shot_type"]
                        if cached_item.get("best_in_sec") is not None:
                            b["best_in_sec"] = float(cached_item["best_in_sec"])
                        b["tags"] = list(dict.fromkeys(b.get("tags", []) + cached_item.get("tags", [])))
                except Exception:
                    pass

            if b.get("best_in_sec") is None:
                b["best_in_sec"] = self._estimate_steady_in_point(b.get("path", ""), b.get("duration", 0.0))

        # 2. Gom nhóm lời thoại A-Roll thành các câu hoàn chỉnh theo ngữ đoạn tự nhiên
        sentences = []
        cur_words = []
        for i, w in enumerate(transcript_words):
            if not w.get("keep", True):
                continue
            cur_words.append(w)
            txt = w["word"].strip()

            # Kiểm tra khoảng lặng ngắt nhịp (>= 0.28s) giữa các từ nói
            has_pause = False
            if i + 1 < len(transcript_words):
                next_w = transcript_words[i + 1]
                if next_w.get("start", 0) - w.get("end", 0) >= 0.45:
                    has_pause = True

            is_punct = bool(re.search(r"[.?!]$", txt)) or (bool(re.search(r"[,;:]$", txt)) and len(cur_words) >= 8)
            if is_punct or has_pause or len(cur_words) >= 18:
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

        # 3. Phân tích thị giác AI (ưu tiên dùng cache nếu đã nhận diện trước đó, trừ khi force_refresh=True)
        if force_refresh:
            for b in broll_clips:
                b["description"] = ""
                b["primary_topic"] = ""
                b["tags"] = self.extract_tags_from_filename(b.get("name") or os.path.basename(b["path"]))

        unlabeled_clips = [b for b in broll_clips if not b.get("description")]
        if not unlabeled_clips and progress_callback:
            progress_callback(f"Đã nạp nhãn thị giác từ bộ nhớ đệm cho {len(broll_clips)} clip B-Roll.", progress=70)
        self.api_error_occurred = False
        self.api_error_message = ""

        # 3. Phân tích nội dung thị giác B-Roll bằng AI
        def _apply_vision_result(clip, v_res):
            clip["description"] = v_res.get("description", "")
            if v_res.get("best_in_sec") is not None:
                clip["best_in_sec"] = float(v_res.get("best_in_sec", 0.8))
            if v_res.get("shot_type"):
                clip["shot_type"] = v_res["shot_type"]
            if v_res.get("secondary_topics"):
                clip["secondary_topics"] = v_res["secondary_topics"]
            p_top = v_res.get("primary_topic", "")
            if p_top:
                clip["primary_topic"] = p_top
            extra_tags = v_res.get("tags", []) or []
            cur_tags = clip.get("tags", []) or []
            clip["tags"] = list(dict.fromkeys(cur_tags + extra_tags))

        is_onnx_engine = self.engine in ["clip_onnx", "clip_local", "onnx"]
        is_ollama_engine = self.engine in ["qwen_vl", "qwen2.5vl", "qwen", "gemma4", "local", "ollama"]

        if is_onnx_engine:
            unlabeled_clips = [b for b in broll_clips if not b.get("description")]
            if unlabeled_clips:
                total_unlabeled = len(unlabeled_clips)
                if progress_callback:
                    progress_callback(f"CLIP ONNX Semantic Vision đang phân tích {total_unlabeled} clip B-Roll (100% Offline)...", progress=20)
                for idx, clip in enumerate(unlabeled_clips):
                    v_res = self.analyze_broll_vision_onnx(clip["path"])
                    if v_res and isinstance(v_res, dict) and v_res.get("description"):
                        _apply_vision_result(clip, v_res)
                        used_m = v_res.get("model_used", "CLIP-ONNX")
                        if progress_callback:
                            pct = 20 + int(((idx + 1) / total_unlabeled) * 50)
                            progress_callback(f"[{used_m}] ({idx + 1}/{total_unlabeled}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"])
                        clip["description"] = cv_res.get("description", "Cận cảnh chi tiết sản phẩm")
                        clip["tags"] = cv_res.get("tags", ["chi tiết"])

        elif is_ollama_engine:
            target_model = "gemma4:latest" if self.engine == "gemma4" else "qwen2.5vl:7b"
            model_display = "Gemma 4 (Google 7.5B)" if self.engine == "gemma4" else "Qwen2.5-VL (Ollama GPU)"
            unlabeled_clips = [b for b in broll_clips if not b.get("description")]
            if unlabeled_clips:
                total_unlabeled = len(unlabeled_clips)
                avail_ollama = check_ollama_available()
                if avail_ollama:
                    if progress_callback:
                        progress_callback(f"Mô hình AI Offline {model_display} đang phân tích {total_unlabeled} clip B-Roll...", progress=20)
                    success_count = 0
                    for idx, clip in enumerate(unlabeled_clips):
                        v_res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name=target_model)
                        if v_res and isinstance(v_res, dict) and "description" in v_res:
                            success_count += 1
                            _apply_vision_result(clip, v_res)
                            used_m = v_res.get("model_used", target_model)
                            if progress_callback:
                                pct = 20 + int(((idx + 1) / total_unlabeled) * 50)
                                progress_callback(f"[{used_m}] ({success_count}/{total_unlabeled}) {clip['name']}: {clip['description']}", progress=pct)
                else:
                    if progress_callback:
                        progress_callback("Không thấy Ollama đang chạy — tự động chuyển sang CLIP ONNX Semantic Offline...", progress=25)

                # Tự động fallback CLIP ONNX nếu Ollama không chạy hoặc sót clip
                still_need_onnx = [b for b in unlabeled_clips if not b.get("description")]
                for idx, clip in enumerate(still_need_onnx):
                    v_res = self.analyze_broll_vision_onnx(clip["path"])
                    if v_res and v_res.get("description"):
                        _apply_vision_result(clip, v_res)
                        if progress_callback:
                            pct = 35 + int(((idx + 1) / len(still_need_onnx)) * 35)
                            progress_callback(f"[{v_res.get('model_used', 'CLIP-ONNX')}] ({idx + 1}/{len(still_need_onnx)}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"])
                        clip["description"] = cv_res.get("description", "Cận cảnh chi tiết sản phẩm")
                        clip["tags"] = cv_res.get("tags", ["chi tiết"])

        elif self.engine in ["openai", "gpt-4o-mini", "gemini"]:
            unlabeled_clips = [b for b in broll_clips if not b.get("description")]
            if not self.api_key:
                if progress_callback:
                    progress_callback("[Lưu ý] Chưa nhập API Key. Tự động chuyển sang CLIP ONNX Semantic Offline (GPU/CPU)...", progress=15)
            elif unlabeled_clips:
                total_unlabeled = len(unlabeled_clips)
                engine_name = "OpenAI GPT-4o-mini Vision" if self.engine in ["openai", "gpt-4o-mini"] else "Google Gemini Vision (Batch x5)"

                if self.engine == "gemini" and total_unlabeled >= 2:
                    if progress_callback:
                        progress_callback(f"Đang dùng {engine_name} phân tích gộp {total_unlabeled} clip B-Roll (tiết kiệm 80% Quota)...", progress=15)
                    BATCH_SIZE = 5
                    success_count = 0
                    for b_start_i in range(0, total_unlabeled, BATCH_SIZE):
                        batch = unlabeled_clips[b_start_i:b_start_i + BATCH_SIZE]
                        batch_res = self.analyze_broll_vision_gemini_batch(batch, temp_dir)
                        for local_i, clip in enumerate(batch):
                            v_res = batch_res.get(local_i)
                            if v_res and isinstance(v_res, dict) and v_res.get("description"):
                                success_count += 1
                                _apply_vision_result(clip, v_res)
                        if progress_callback:
                            done_cnt = min(total_unlabeled, b_start_i + len(batch))
                            pct = 15 + int((done_cnt / total_unlabeled) * 35)
                            progress_callback(f"[Gemini Vision Batch] Đã nhận diện {success_count}/{total_unlabeled} clip B-Roll...", progress=pct)
                        if self.api_error_occurred:
                            break

                # Xử lý lẻ cho OpenAI hoặc bất kỳ clip Gemini nào chưa có kết quả từ batch
                remaining_cloud = [b for b in unlabeled_clips if not b.get("description")]
                if remaining_cloud and not self.api_error_occurred:
                    if self.engine != "gemini" and progress_callback:
                        progress_callback(f"Đang dùng {engine_name} phân tích Contact Sheet {len(remaining_cloud)} clip B-Roll...", progress=15)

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
                    with ThreadPoolExecutor(max_workers=min(2, max(1, len(remaining_cloud)))) as executor:
                        futures = [executor.submit(analyze_cloud, c) for c in remaining_cloud]
                        for fut in as_completed(futures):
                            clip, v_res = fut.result()
                            completed_count += 1
                            if v_res and isinstance(v_res, dict) and "description" in v_res:
                                success_count += 1
                                _apply_vision_result(clip, v_res)
                                if progress_callback:
                                    pct = 25 + int((completed_count / len(remaining_cloud)) * 25)
                                    progress_callback(f"[{engine_name}] ({success_count}/{len(remaining_cloud)}) {clip['name']}: {clip['description']}", progress=pct)
                            elif v_res and isinstance(v_res, dict) and "error" in v_res:
                                self.api_error_occurred = True
                                break

                if self.api_error_occurred and progress_callback:
                    err_hint = self.api_error_message or "API Key không hợp lệ hoặc hết hạn ngạch"
                    progress_callback(f"[Lưu ý] {err_hint}. Tự động chuyển sang AI Offline...", progress=35)

            # Dự phòng offline qua CLIP ONNX (hoặc Ollama nếu có) cho các clip chưa có nhãn
            still_unlabeled = [b for b in broll_clips if not b.get("description")]
            if still_unlabeled:
                if progress_callback:
                    progress_callback(f"CLIP ONNX Offline đang phân tích ngữ nghĩa {len(still_unlabeled)} clip B-Roll...", progress=45)
                for idx, clip in enumerate(still_unlabeled):
                    res = self.analyze_broll_vision_onnx(clip["path"])
                    if not res and check_ollama_available():
                        res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name="qwen2.5vl:7b")
                    if res and res.get("description"):
                        _apply_vision_result(clip, res)
                        if progress_callback:
                            pct = 45 + int(((idx + 1) / len(still_unlabeled)) * 25)
                            progress_callback(f"[{res.get('model_used', 'CLIP-ONNX')}] ({idx + 1}/{len(still_unlabeled)}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"])
                        clip["description"] = cv_res.get("description", "Cận cảnh chi tiết")
                        clip["tags"] = cv_res.get("tags", ["chi tiết"])

        # 4. Đối soát thời điểm chèn B-Roll vào timeline thông minh & khoa học
        matched_placements = None

        # Đảm bảo tất cả clip B-Roll đều có primary_topic & lưu cache nhãn thị giác xuống ổ đĩa
        cache_dirty = False
        for b in broll_clips:
            if not b.get("primary_topic"):
                d_chk = (b.get("description", "") + " " + b.get("name", "") + " " + " ".join(b.get("tags", []))).lower()
                if any(k in d_chk for k in ["bàn phím", "phím", "rgb", "wasd", "quạt", "tản nhiệt", "touchpad", "ram", "ssd", "keyboard"]): b["primary_topic"] = "ban_phim"
                elif any(k in d_chk for k in ["chơi game", "gaming", "pubg", "liên quân", "genshin", "fps"]): b["primary_topic"] = "choi_game"
                elif any(k in d_chk for k in ["cầm", "trên tay", "tay", "workstation"]): b["primary_topic"] = "tren_tay"
                elif any(k in d_chk for k in ["khung", "viền", "cạnh", "nút", "cổng", "thunderbolt", "usb", "hdmi", "loa"]): b["primary_topic"] = "khung_vien"
                elif any(k in d_chk for k in ["lưng", "mặt sau", "vỏ", "nhôm", "góc cạnh", "màu sắc", "màu", "ngoại hình"]): b["primary_topic"] = "mat_lung"
                elif any(k in d_chk for k in ["màn hình", "oled", "amoled", "miniled", "ips", "hiển thị", "display", "hz", "hdr"]): b["primary_topic"] = "man_hinh"
                elif any(k in d_chk for k in ["camera", "ống kính", "cam", "lens", "webcam"]): b["primary_topic"] = "camera"
                elif any(k in d_chk for k in ["hộp", "sạc", "cáp", "ốp", "phụ kiện", "unbox"]): b["primary_topic"] = "phu_kien"
                elif any(k in d_chk for k in ["món ăn", "ẩm thực", "nấu ăn", "bếp", "đồ ăn"]): b["primary_topic"] = "am_thuc"
                elif any(k in d_chk for k in ["cà phê", "cafe", "trà", "đồ uống", "pha chế"]): b["primary_topic"] = "do_uong"
                elif any(k in d_chk for k in ["du lịch", "đường phố", "thành phố", "sân bay", "lái xe"]): b["primary_topic"] = "du_lich"
                elif any(k in d_chk for k in ["phong cảnh", "núi", "biển", "thiên nhiên", "hoàng hôn"]): b["primary_topic"] = "phong_canh"
                elif any(k in d_chk for k in ["nội thất", "phòng", "căn hộ", "nhà", "studio"]): b["primary_topic"] = "khong_gian"
                elif any(k in d_chk for k in ["làm việc", "văn phòng", "code", "phần mềm", "dựng video"]): b["primary_topic"] = "lam_viec"
                elif any(k in d_chk for k in ["mỹ phẩm", "skincare", "làm đẹp", "serum"]): b["primary_topic"] = "my_pham"
                elif any(k in d_chk for k in ["thời trang", "quần áo", "giày", "outfit"]): b["primary_topic"] = "thoi_trang"
                elif any(k in d_chk for k in ["thể thao", "gym", "chạy bộ"]): b["primary_topic"] = "the_thao"
                elif any(k in d_chk for k in ["biểu cảm", "khuôn mặt"]): b["primary_topic"] = "bieu_cam"
                elif any(k in d_chk for k in ["đời sống", "vlog", "bạn bè", "gia đình"]): b["primary_topic"] = "doi_song"
                else: b["primary_topic"] = "chi_tiet"

            if b.get("description") and os.path.isfile(b.get("path", "")):
                try:
                    entry_val = {
                        "description": b.get("description", ""),
                        "primary_topic": b.get("primary_topic", "chi_tiet"),
                        "secondary_topics": b.get("secondary_topics", []),
                        "shot_type": b.get("shot_type", ""),
                        "best_in_sec": b.get("best_in_sec"),
                        "tags": b.get("tags", [])
                    }
                    fp_eng = compute_file_fingerprint(b["path"], extra=f"vision_v4_{self.engine}")
                    fp_any = compute_file_fingerprint(b["path"], extra="vision_v4_any")
                    if vision_cache.get(fp_eng) != entry_val:
                        vision_cache[fp_eng] = entry_val
                        vision_cache[fp_any] = entry_val
                        cache_dirty = True
                except Exception:
                    pass

        if cache_dirty:
            try:
                tmp_vc = f"{vision_cache_file}.{os.getpid()}.tmp"
                with open(tmp_vc, "w", encoding="utf-8") as vc_f:
                    json.dump(vision_cache, vc_f, ensure_ascii=False, indent=2)
                os.replace(tmp_vc, vision_cache_file)
            except Exception:
                pass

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
            "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp (chuẩn nhịp cắt thực chiến: ~55-60% A-Roll, ~35-40% B-Roll, 100% Hard Cut).\n"
            "Nhiệm vụ: Đọc kỹ kịch bản lời thoại A-Roll và kho B-Roll đã phân tích thị giác để đặt B-Roll CHÍNH XÁC theo ý nghĩa & nhịp dựng.\n\n"
            "QUY TẮC DỰNG PHIM BẮT BUỘC:\n"
            "1. KHỚP NỘI DUNG 100% (NÓI GÌ - CHÈN ĐÓ) CHO MỌI CHỦ ĐỀ:\n"
            "   - Đối với Review Công Nghệ: khớp đúng tren_tay, khung_vien, ban_phim, mat_lung, man_hinh, camera, choi_game, phu_kien.\n"
            "   - Đối với Vlog / Ẩm thực / Du lịch / Giáo dục / Đa lĩnh vực: đối chiếu trực tiếp mô tả `description` & `tags` của từng B-Roll với nội dung câu nói.\n\n"
            "2. NHỊP ĐIỆU & VÙNG BẢO VỆ PASS-THROUGH:\n"
            "   - KHÔNG chèn đè lên Intro mở đầu (~7s đầu khi chào hỏi/hook), đoạn Outro kết bài / kêu gọi đăng ký / đọc voucher (~10-12s cuối),\n"
            "     hay lúc diễn giả đang live-demo thực tế trước ống kính ('nhìn trực tiếp vào đây', 'ảnh mình chụp thực tế').\n"
            "   - Mọi điểm 'start' PHẢI bám đúng mốc đầu câu nói/vế câu, tránh cắt ngang giữa chữ.\n"
            "   - Thời lượng mỗi B-Roll 'duration': 3.2s - 7.5s (ngắn 4.0-5.5s cho recap nhanh cuối bài), không vượt quá file duration.\n"
            "   - Giữ khoảng thở A-Roll >= 2.8s giữa 2 B-Roll.\n"
            "   - TUYỆT ĐỐI không lặp cùng 1 broll_id 2 lần liên tiếp!\n\n"
            "YÊU CẦU: Trả về DUY NHẤT một chuỗi JSON hợp lệ theo định dạng:\n"
            '{\n  "placements": [\n    {\n      "broll_id": 0,\n      "start": 12.0,\n      "duration": 4.8,\n      "reason": "Khớp lời thoại mô tả trực tiếp cảnh quay"\n    }\n  ]\n}'
        )

        GEMINI_CASCADE_ORDER = [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-2.0-flash",
            "gemini-2.0-flash-lite",
            "gemini-2.5-pro",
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
            return self._build_placements(all_raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=sentences)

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
            "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Hãy đọc kỹ từng đoạn kịch bản A-Roll và kho B-Roll đã gắn nhãn.\n"
            + rules + "\n"
            "BẢO VỆ PASS-THROUGH: Không chèn đè lên Intro đầu (~7s) hay Outro/CTA (~10s cuối) hoặc lúc live-demo chỉ tay trực tiếp. Không lặp 1 broll_id 2 lần liên tiếp.\n\n"
            "YÊU CẦU ĐẦU RA: Trả về DUY NHẤT một đối tượng JSON hợp lệ (không kèm markdown):\n"
            '{\n'
            '  "placements": [\n'
            '    {\n'
            '      "broll_id": 0,\n'
            '      "start": 12.5,\n'
            '      "duration": 4.5,\n'
            '      "reason": "Khớp ngữ cảnh câu nói"\n'
            '    }\n'
            '  ]\n'
            '}'
        )

        # Chia cửa sổ ngữ cảnh 45 câu (gối đầu 5 câu) để không bao giờ cắt cụt video dài!
        CHUNK_SIZE = 45
        OVERLAP = 5
        chunks = []
        idx_c = 0
        while idx_c < len(transcript_summary):
            chunks.append(transcript_summary[idx_c:idx_c + CHUNK_SIZE])
            if idx_c + CHUNK_SIZE >= len(transcript_summary):
                break
            idx_c += (CHUNK_SIZE - OVERLAP)

        all_raw_placements = []
        url = "https://api.openai.com/v1/chat/completions"
        for ch_idx, chunk_items in enumerate(chunks):
            user_content = json.dumps({
                "chunk_info": f"Phần {ch_idx+1}/{len(chunks)}",
                "transcript": chunk_items,
                "brolls": broll_summary
            }, ensure_ascii=False)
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
            with urllib.request.urlopen(req, timeout=35) as response:
                res_data = response.read().decode("utf-8")
                res_json = json.loads(res_data)
                choices = res_json.get("choices", [])
                if choices and "message" in choices[0]:
                    content = choices[0]["message"].get("content", "")
                    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", content.strip())
                    clean_text = re.sub(r"\n?```$", "", clean_text).strip()
                    parsed = json.loads(clean_text)
                    raw_pls = parsed.get("placements", [])
                    if raw_pls:
                        all_raw_placements.extend(raw_pls)

        if all_raw_placements:
            return self._build_placements(all_raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=sentences)

        return None

    def _build_placements(self, raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=None):
        """Xây dựng và chuẩn hóa danh sách B-roll chèn vào timeline kèm broll_start chống lặp & vùng bảo vệ."""
        results = []
        actual_min_gap = 2.8 if duration_mode == "adaptive" else max(0.5, float(min_gap or 2.8))
        last_end = -actual_min_gap
        last_broll_path = None
        used_windows_map = {}

        intro_zone, outro_zone = _compute_protected_zones(sentences or [])

        raw_placements.sort(key=lambda x: float(x.get("start", 0)))

        for p in raw_placements:
            b_idx = p.get("broll_id")
            if b_idx is not None and 0 <= b_idx < len(broll_clips):
                b_clip = broll_clips[b_idx]
                p_start = float(p.get("start", 0))
                if p_start < intro_zone[1] or p_start >= outro_zone[0]:
                    continue

                if sentences:
                    # Bám mốc câu nói chứa hoặc gần nhất (trong vòng 0.6s) và kiểm tra live-demo/CTA
                    matching_s = min(sentences, key=lambda s: abs(float(s["start"]) - p_start))
                    if abs(float(matching_s["start"]) - p_start) <= 0.6:
                        if _is_protected_aroll_sentence(matching_s.get("text", "")):
                            continue
                        p_start = float(matching_s["start"])

                # Tránh đặt trùng 1 file B-Roll 2 lần liên tiếp nếu còn lựa chọn khác cùng topic
                if b_clip.get("path") == last_broll_path:
                    alt_clip = next(
                        (c for c in broll_clips if c.get("path") != last_broll_path and c.get("primary_topic") == b_clip.get("primary_topic")),
                        None
                    )
                    if alt_clip is not None:
                        b_clip = alt_clip

                clip_file_dur = float(b_clip.get("duration", 0))

                if duration_mode == "adaptive":
                    raw_dur = float(p.get("duration", 0))
                    if raw_dur > 0:
                        dur = max(3.0, min(raw_dur, clip_file_dur if clip_file_dur > 0 else 8.0, 8.0))
                    else:
                        dur = max(3.0, min(clip_file_dur if clip_file_dur > 0 else 5.0, 6.0))
                else:
                    dur = target_dur
                    if clip_file_dur > 0 and clip_file_dur < target_dur:
                        dur = clip_file_dur

                # Không để B-Roll tràn vào Outro Pass-through
                if outro_zone[0] > p_start and p_start + dur > outro_zone[0]:
                    dur = round(outro_zone[0] - p_start, 2)
                if dur < 2.2:
                    continue

                p_end = p_start + dur

                if p_start >= last_end + actual_min_gap:
                    b_src_start = _allocate_broll_source_start(b_clip, dur, used_windows_map)
                    results.append({
                        "id": f"broll-{len(results)+1}",
                        "path": b_clip["path"],
                        "name": b_clip["name"],
                        "thumbnail": b_clip.get("thumbnail", ""),
                        "start": round(p_start, 2),
                        "end": round(p_end, 2),
                        "broll_start": b_src_start,
                        "duration": round(dur, 2),
                        "reason": p.get("reason", "Khớp ngữ cảnh AI"),
                        "muted": True
                    })
                    last_end = p_end
                    last_broll_path = b_clip["path"]

        return results

    def _match_with_smart_local(self, sentences, broll_clips, duration_mode="adaptive", target_dur=4.5, min_gap=2.8, density="standard"):
        """
        Bộ Đối Soát Ngữ Nghĩa Chuyên Sâu theo nhịp dựng Đức Biết Tech (100% Offline):
        - Bảo vệ Intro Hook & Outro CTA Pass-Through + câu Live-Demo thực tế.
        - Phân loại câu nói A-Roll theo 8 chủ đề phần cứng công nghệ + recap nhanh cuối bài.
        - Tự động tránh lặp clip liên tiếp và dịch broll_start (SOURCE IN) sang phần chưa dùng.
        """
        results = []
        actual_min_gap = 2.8 if duration_mode == "adaptive" else max(0.5, float(min_gap or 2.8))
        last_end = -actual_min_gap
        last_broll_path = None
        used_windows_map = {}

        if not sentences or not broll_clips:
            return []

        intro_zone, outro_zone = _compute_protected_zones(sentences)

        # Danh mục từ khóa chuyên sâu phân loại A-Roll (smartphone, laptop, PC, phụ kiện công nghệ)
        TOPIC_GROUPS = [
            ("choi_game", [
                "chơi game", "liên quân", "pubg", "genshin", "valorant", "cs2", "fps",
                "tựa game", "combat", "mượt mà khi chơi", "nhiệt độ gaming", "độ ổn định khung hình"
            ], 6.2),
            ("tren_tay", [
                "cảm giác cầm", "cầm nắm", "cầm trên tay", "trên tay", "đầm tay", "vừa tay",
                "ôm tay", "trọng lượng", "gam", "kg", "nặng", "nhẹ", "kích thước",
                "trải nghiệm cầm", "mỏi tay", "cầm máy", "cầm một tay", "cầm hai tay", "cầm con này",
                "đặt cố định", "góc gaming", "workstation", "mang đi di chuyển", "dựng video", "render"
            ], 6.0),
            ("khung_vien", [
                "khung viền", "cạnh viền", "viền máy", "viền phẳng", "viền kim loại", "viền nhựa",
                "nút bấm", "phím bấm", "nút nguồn", "phím âm lượng", "tăng giảm âm lượng",
                "cổng sạc", "type-c", "type c", "usb-c", "usb-a", "thunderbolt", "hdmi", "cổng kết nối",
                "dải loa", "loa kép", "6 loa", "jack 3.5", "jack tai nghe",
                "cạnh bên", "cạnh đáy", "cạnh trên", "cạnh trước", "vân tay cạnh bên", "vát phẳng"
            ], 5.5),
            ("ban_phim", [
                "bàn phím", "phím wasd", "mũi tên", "công tắc từ tính", "phản hồi", "led rgb",
                "touchpad", "quạt kim loại", "aeroblade", "tản nhiệt", "keo tản nhiệt", "kim loại lỏng",
                "ống dẫn nhiệt", "khe ram", "64gb ram", "ssd", "core ultra", "rtx", "card đồ họa"
            ], 5.6),
            ("mat_lung", [
                "ngoại hình", "mặt lưng", "lưng máy", "mặt sau", "kính nhám", "nhám mờ", "màu sắc", "màu tím",
                "màu bạc", "màu xám", "màu xanh", "màu đen", "chất liệu", "chất liệu nhôm", "hoàn thiện",
                "góc cạnh", "bám vân tay", "mồ hôi", "logo", "họa tiết", "nhựa bóng", "lưng kính", "vỏ máy"
            ], 5.5),
            ("man_hinh", [
                "màn hình", "hiển thị", "oled", "amoled", "miniled", "mini led", "ips", "display", "tấm nền",
                "120hz", "240hz", "4k", "dual mode", "tần số quét", "độ sáng", "nits", "hdr", "dci-p3",
                "tương phản", "viền màn hình", "viền mỏng", "nốt ruồi", "18 inch", "màn hình rời",
                "tai thỏ", "full hd", "vuốt chạm", "màu sắc rực rỡ", "lướt web", "xem video", "tiktok", "youtube"
            ], 5.2),
            ("camera", [
                "camera", "cụm camera", "cụm cam", "ống kính", "mắt cam", "mắt camera", "webcam",
                "chụp ảnh", "bức ảnh", "quay video", "quay phim", "50mp", "108mp", "50 megapixel",
                "cảm biến", "tele", "zoom", "góc rộng", "siêu rộng", "xóa phông", "đèn flash", "lồi", "chụp đêm"
            ], 5.2),
            ("phu_kien", [
                "mở hộp", "trong hộp", "củ sạc", "dây cáp", "ốp lưng", "sạc nhanh", "phụ kiện đi kèm",
                "tai nghe", "đồng hồ thông minh", "smartwatch"
            ], 5.0),
            # Mở rộng đa lĩnh vực (Vlog, Ẩm thực, Du lịch, Nội thất, Văn phòng, Mỹ phẩm, Thời trang, Thể thao)
            ("am_thuc", [
                "món ăn", "đồ ăn", "ẩm thực", "nấu ăn", "bữa ăn", "đặc sản", "nhà hàng", "quán ăn",
                "thơm ngon", "hương vị", "gia vị", "nướng", "lẩu", "phở", "bún", "cơm", "bánh"
            ], 5.4),
            ("do_uong", [
                "cà phê", "cafe", "trà sữa", "trà đào", "espresso", "latte", "matcha", "đồ uống",
                "pha chế", "quán cafe", "ly nước", "nước ép", "cocktail"
            ], 5.4),
            ("phong_canh", [
                "phong cảnh", "thiên nhiên", "núi rừng", "bãi biển", "hoàng hôn", "bình minh",
                "bầu trời", "rừng cây", "cảnh đẹp", "thung lũng", "dòng sông", "ngọn núi"
            ], 5.2),
            ("du_lich", [
                "du lịch", "chuyến đi", "khám phá", "sân bay", "vali", "khách sạn", "đường phố",
                "thành phố", "đô thị", "xe máy", "ô tô", "cung đường", "check-in", "di chuyển"
            ], 5.2),
            ("khong_gian", [
                "nội thất", "căn hộ", "phòng khách", "phòng ngủ", "decor", "ánh sáng", "không gian",
                "kiến trúc", "cửa sổ", "góc làm việc", "phòng thu", "studio", "chung cư"
            ], 5.2),
            ("lam_viec", [
                "công việc", "văn phòng", "năng suất", "phần mềm", "lập trình", "code", "dự án",
                "timeline", "biểu đồ", "báo cáo", "tài liệu", "thiết kế", "ứng dụng", "họp"
            ], 5.0),
            ("my_pham", [
                "mỹ phẩm", "skincare", "chăm sóc da", "làm đẹp", "kem chống nắng", "serum",
                "sữa rửa mặt", "son môi", "trang điểm", "dưỡng ẩm", "làn da"
            ], 5.3),
            ("thoi_trang", [
                "thời trang", "quần áo", "trang phục", "áo khoác", "giày", "sneaker", "phụ kiện thời trang",
                "phong cách", "phối đồ", "outfit", "túi xách"
            ], 5.2),
            ("the_thao", [
                "thể thao", "tập gym", "chạy bộ", "tập luyện", "sức khỏe", "vận động", "bài tập",
                "đạp xe", "thể hình", "cardio", "giảm cân"
            ], 5.2),
            ("doi_song", [
                "cuộc sống", "thói quen", "hàng ngày", "bạn bè", "gia đình", "trò chuyện", "chia sẻ",
                "trải nghiệm thực tế", "buổi sáng", "cuối tuần", "biểu cảm", "cảm xúc"
            ], 4.6)
        ]

        broll_meta = []
        for idx, b in enumerate(broll_clips):
            tags = set([t.lower().strip() for t in b.get("tags", []) if len(t.strip()) > 1])
            desc = b.get("description", "").lower()
            name = (b.get("name") or os.path.basename(b.get("path", ""))).lower()
            topic = b.get("primary_topic", "chi_tiet")
            full_text = f"{name} {desc} {topic} " + " ".join(tags)
            broll_meta.append({
                "idx": idx,
                "clip": b,
                "topic": topic,
                "full_text": full_text,
                "tags": tags
            })

        _TAG_STOPWORDS = {
            "cận", "cảnh", "chi", "tiết", "hình", "ảnh", "video", "quay", "thực", "tế",
            "những", "đang", "trong", "trên", "của", "với", "cho", "một", "rất", "này"
        }

        # 1. Chấm điểm và phân loại từng câu A-Roll (bỏ qua vùng Intro/Outro Pass-through & câu CTA/Live-Demo)
        scored_sentences = []
        for s_idx, s in enumerate(sentences):
            s_start = float(s.get("start", 0))
            if s_start < intro_zone[1] or s_start >= outro_zone[0]:
                continue
            if _is_protected_aroll_sentence(s.get("text", "")):
                continue

            s_text = s["text"].lower()
            is_recap = any(rk in s_text for rk in ("tóm lại", "tổng kết", "nhìn chung", "chốt lại", "điểm đáng tiền nhất"))
            best_topic = None
            best_cue = None
            best_weight = 0.0
            direct_clip_idx = None

            for topic_id, keywords, weight in TOPIC_GROUPS:
                for kw in keywords:
                    if kw in s_text:
                        w_score = weight + (len(kw) * 0.1)
                        if w_score > best_weight:
                            best_weight = w_score
                            best_topic = topic_id
                            best_cue = kw

            # Dynamic Semantic Tag Scorer: nếu chưa trúng từ khóa cứng, đối chiếu trực tiếp tags & mô tả clip B-Roll
            if best_topic is None:
                best_tag_score = 0.0
                for bm in broll_meta:
                    t_score = 0.0
                    matched_kw = None
                    for tag in bm["tags"]:
                        t_clean = re.sub(r"[^a-zA-Z0-9à-ỹÀ-Ỹ\s\-]", "", tag).strip()
                        if len(t_clean) >= 3 and t_clean not in _TAG_STOPWORDS and _word_match(t_clean, s_text):
                            pts = 2.0 + len(t_clean.split()) * 1.2
                            t_score += pts
                            if not matched_kw:
                                matched_kw = t_clean
                    if t_score >= 3.0 and t_score > best_tag_score:
                        best_tag_score = t_score
                        best_topic = bm["topic"] or "chi_tiet"
                        best_cue = matched_kw or "ngữ cảnh"
                        best_weight = 4.5 + t_score
                        direct_clip_idx = bm["idx"]

            if best_topic:
                scored_sentences.append({
                    "sent_idx": s_idx,
                    "start": s["start"],
                    "end": s["end"],
                    "text": s["text"],
                    "topic": best_topic,
                    "cue": best_cue,
                    "weight": best_weight,
                    "is_recap": is_recap,
                    "direct_clip_idx": direct_clip_idx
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
                    "sentences": [cs],
                    "is_recap": cs["is_recap"]
                }
            else:
                if cs["topic"] == cur_block["topic"] and (cs["start"] - cur_block["end"]) <= 3.5:
                    cur_block["end"] = cs["end"]
                    cur_block["cues"].append(cs["cue"])
                    cur_block["sentences"].append(cs)
                    cur_block["is_recap"] = cur_block["is_recap"] or cs["is_recap"]
                else:
                    topic_blocks.append(cur_block)
                    cur_block = {
                        "topic": cs["topic"],
                        "start": cs["start"],
                        "end": cs["end"],
                        "cues": [cs["cue"]],
                        "sentences": [cs],
                        "is_recap": cs["is_recap"]
                    }
        if cur_block:
            topic_blocks.append(cur_block)

        used_broll_indices = set()
        topic_usage_counter = {}

        TOPIC_NAMES_VI = {
            "camera": "Camera & Ống Kính",
            "man_hinh": "Màn Hình Hiển Thị",
            "mat_lung": "Ngoại Hình & Mặt Lưng",
            "khung_vien": "Khung Viền & Cổng Kết Nối",
            "ban_phim": "Bàn Phím & Tản Nhiệt",
            "tren_tay": "Trải Nghiệm Trên Tay",
            "choi_game": "Trải Nghiệm Chơi Game",
            "phu_kien": "Hộp & Phụ Kiện",
            "am_thuc": "Ẩm Thực & Món Ăn",
            "do_uong": "Đồ Uống & Cafe",
            "phong_canh": "Phong Cảnh & Thiên Nhiên",
            "du_lich": "Du Lịch & Đô Thị",
            "khong_gian": "Không Gian & Nội Thất",
            "lam_viec": "Công Việc & Phần Mềm",
            "my_pham": "Mỹ Phẩm & Làm Đẹp",
            "thoi_trang": "Thời Trang & Phong Cách",
            "the_thao": "Thể Thao & Sức Khỏe",
            "doi_song": "Đời Sống & Vlog",
            "bieu_cam": "Biểu Cảm & Cảm Xúc",
            "tai_lieu": "Tài Liệu & Ứng Dụng"
        }

        # 3. Khớp chính xác B-Roll theo primary_topic hoặc tag trực tiếp, tránh lặp liên tiếp & phân bổ broll_start
        for block in topic_blocks:
            b_st = float(block["start"])
            if b_st < last_end + actual_min_gap:
                continue

            topic_id = block["topic"]
            cues = block["cues"]
            direct_idxs = [s.get("direct_clip_idx") for s in block.get("sentences", []) if s.get("direct_clip_idx") is not None]

            matching_clips = [bm for bm in broll_meta if bm["topic"] == topic_id]
            if not matching_clips and direct_idxs:
                matching_clips = [bm for bm in broll_meta if bm["idx"] in direct_idxs]
            if not matching_clips and topic_id == "choi_game":
                matching_clips = [bm for bm in broll_meta if bm["topic"] == "tren_tay"]
            if not matching_clips:
                topic_kws = dict([(t[0], t[1]) for t in TOPIC_GROUPS]).get(topic_id, [])
                matching_clips = [bm for bm in broll_meta if any(kw in bm["full_text"] for kw in topic_kws)]

            if not matching_clips:
                continue

            non_repeat = [bm for bm in matching_clips if bm["clip"].get("path") != last_broll_path]
            pool = non_repeat if non_repeat else matching_clips

            unused_matches = [bm for bm in pool if bm["idx"] not in used_broll_indices]
            if unused_matches:
                best_bm = unused_matches[0]
            else:
                counter = topic_usage_counter.get(topic_id, 0)
                best_bm = pool[counter % len(pool)]
                topic_usage_counter[topic_id] = counter + 1

            best_b_idx = best_bm["idx"]
            b_clip = broll_clips[best_b_idx]
            clip_dur = float(b_clip.get("duration", 0))

            if duration_mode == "adaptive":
                spoken_dur = block["end"] - block["start"]
                max_cap = 5.5 if block.get("is_recap") else 7.5
                dur = max(3.2, min(spoken_dur + 0.4, clip_dur if clip_dur > 0 else max_cap, max_cap))
            else:
                dur = target_dur
                if clip_dur > 0 and clip_dur < target_dur:
                    dur = clip_dur

            if outro_zone[0] > b_st and b_st + dur > outro_zone[0]:
                dur = round(outro_zone[0] - b_st, 2)
            if dur < 2.2:
                continue

            p_start = b_st
            p_end = p_start + dur
            b_src_start = _allocate_broll_source_start(b_clip, dur, used_windows_map)

            topic_vi = TOPIC_NAMES_VI.get(topic_id, "Ngữ Cảnh")
            cue_str = cues[0] if cues else ""
            reason_msg = f"Khớp {topic_vi}: '{cue_str}'"
            if duration_mode == "adaptive":
                reason_msg += f" (Hard Cut {dur:.1f}s)"

            results.append({
                "id": f"broll-{len(results)+1}",
                "path": b_clip["path"],
                "name": b_clip.get("name") or os.path.basename(b_clip["path"]),
                "thumbnail": b_clip.get("thumbnail", ""),
                "start": round(p_start, 2),
                "end": round(p_end, 2),
                "broll_start": b_src_start,
                "duration": round(dur, 2),
                "reason": reason_msg,
                "muted": True
            })
            used_broll_indices.add(best_b_idx)
            last_end = p_end
            last_broll_path = b_clip["path"]

        results.sort(key=lambda x: x["start"])
        return results
