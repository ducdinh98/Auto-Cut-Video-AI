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


_AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".wma", ".opus", ".aiff")

_PRODUCT_CATEGORY_LABELS_VI = {
    "smartwatch": "Đồng Hồ Thông Minh / Thiết Bị Đeo",
    "audio": "Tai Nghe / Loa / Micro",
    "laptop": "Laptop / Máy Tính Xách Tay",
    "pc_gear": "PC / Linh Kiện & Gaming Gear",
    "tablet": "Máy Tính Bảng / Tablet",
    "camera_gear": "Máy Ảnh / Action Cam / Flycam / Studio",
    "smartphone": "Điện Thoại / Smartphone",
    "power_storage": "Sạc Dự Phòng / Củ Sạc / Hub & Lưu Trữ",
    "smarthome": "Nhà Thông Minh & Gia Dụng Công Nghệ",
    "auto_ev": "Ô Tô / Xe Điện / Phụ Kiện Xe",
    "general": "Đa Lĩnh Vực / Chung",
}

_PRODUCT_CATEGORY_KEYWORDS = {
    "smartwatch": [
        "watch", "smartwatch", "đồng hồ", "đeo tay", "cổ tay", "dây đeo", "mặt đồng hồ",
        "núm xoay", "bezel", "nhịp tim", "spo2", "ecg", "giấc ngủ", "đo bước chân",
        "garmin", "apple watch", "galaxy watch", "huawei watch", "gt 4", "gt 5", "watch fit",
        "amazfit", "miband", "mi band", "band ", "coros", "suunto", "watch 6"
    ],
    "audio": [
        "tai nghe", "earbuds", "headphone", "airpods", "buds", "anc", "chống ồn", "xuyên âm",
        "loa", "speaker", "soundbar", "micro", "mic ", "thu âm", "podcast", "dac", "amp",
        "sony wh", "sony wf", "jbl", "marshall", "bose", "sennheiser", "rode", "shure", "boya", "dji mic"
    ],
    "laptop": [
        "laptop", "macbook", "ultrabook", "thinkpad", "vivobook", "zenbook", "rog", "legion",
        "predator", "nitro", "inspiron", "xps", "surface laptop", "touchpad", "bản lề", "máy tính xách tay"
    ],
    "pc_gear": [
        "bàn phím cơ", "mechanical keyboard", "keycap", "switch", "chuột", "mouse", "màn hình rời",
        "monitor", "card đồ họa", "rtx", "gpu", "cpu", "mainboard", "pc ", "case pc", "tản nhiệt nước",
        "router", "wifi", "mesh", "nas", "webcam", "ghế công thái học", "keychron", "logitech", "razer"
    ],
    "tablet": [
        "tablet", "máy tính bảng", "ipad", "galaxy tab", "matepad", "xiaomi pad", "bút cảm ứng",
        "apple pencil", "s pen", "stylus", "folio"
    ],
    "camera_gear": [
        "máy ảnh", "mirrorless", "dslr", "ống kính", "lens", "action cam", "gopro", "osmo action",
        "insta360", "pocket 3", "gimbal", "flycam", "drone", "mavic", "sony alpha", "fujifilm",
        "canon", "nikon", "softbox", "tripod", "đèn studio"
    ],
    "smartphone": [
        "điện thoại", "smartphone", "iphone", "galaxy s", "galaxy z", "redmi", "poco", "oppo find",
        "reno", "vivo x", "pixel ", "cụm camera", "mặt lưng kính", "tai thỏ", "nốt ruồi", "sim ", "5g"
    ],
    "power_storage": [
        "sạc dự phòng", "power bank", "củ sạc", "gan", "cáp sạc", "usb-c hub", "dock", "ssd di động",
        "ổ cứng di động", "thẻ nhớ", "anker", "ugreen", "baseus", "cuktech", "magsafe", "công suất sạc"
    ],
    "smarthome": [
        "robot hút bụi", "máy hút bụi", "lọc không khí", "nhà thông minh", "smarthome", "khóa thông minh",
        "camera an ninh", "máy chiếu", "smart tv", "tivi", "nồi chiên", "máy pha cà phê", "bàn chải điện",
        "máy sấy tóc", "roborock", "dreame", "ecovacs", "dyson", "tineco"
    ],
    "auto_ev": [
        "ô tô", "xe điện", "xe hơi", "vinfast", "tesla", "byd", "vô lăng", "khoang lái", "carplay",
        "camera hành trình", "dashcam", "trạm sạc", "xe máy điện"
    ],
}


def detect_product_context(input_path="", transcript_words=None, broll_clips=None, manual_category="auto"):
    """Nhận diện tự động loại sản phẩm / ngữ cảnh B-Roll từ tên file A-Roll, lời thoại và kho clip."""
    man_cat = str(manual_category or "auto").strip().lower()
    raw_name = os.path.splitext(os.path.basename(str(input_path or "")))[0]
    cleaned_hint = re.sub(r"[_\-.]+", " ", raw_name).strip()
    generic_names = {"audio", "voice", "record", "recording", "video", "clip", "final", "test", "untitled", "aroll", "a roll"}
    product_hint = "" if cleaned_hint.lower() in generic_names or len(cleaned_hint) <= 2 else cleaned_hint

    if man_cat and man_cat not in ("auto", "default"):
        return {
            "category": man_cat,
            "label_vi": _PRODUCT_CATEGORY_LABELS_VI.get(man_cat, man_cat),
            "confidence": 1.0,
            "product_hint": product_hint,
            "source": "manual",
        }

    fname_text = f" {cleaned_hint.lower()} "
    broll_text = " ".join(
        re.sub(r"[_\-.]+", " ", os.path.splitext(str(b.get("name") or os.path.basename(b.get("path", ""))))[0]).lower()
        for b in (broll_clips or [])[:80]
    )
    broll_text = f" {broll_text} "

    words_sample = []
    for w in (transcript_words or [])[:400]:
        if w.get("keep", True):
            wt = str(w.get("word") or "").strip().lower()
            if wt:
                words_sample.append(wt)
    speech_text = f" {' '.join(words_sample)} "

    scores = {}
    for cat, kws in _PRODUCT_CATEGORY_KEYWORDS.items():
        sc = 0.0
        for kw in kws:
            kw_l = kw.lower()
            if kw_l in fname_text:
                sc += 3.5 * (1.2 if len(kw_l) >= 6 else 1.0)
            if speech_text and kw_l in speech_text:
                hits = min(3, speech_text.count(kw_l))
                sc += (1.2 + 0.4 * (hits - 1)) * (1.15 if len(kw_l) >= 6 else 1.0)
            if broll_text and kw_l in broll_text:
                sc += 1.0
        if sc > 0:
            scores[cat] = sc

    if not scores:
        return {
            "category": "general",
            "label_vi": _PRODUCT_CATEGORY_LABELS_VI["general"],
            "confidence": 0.2,
            "product_hint": product_hint,
            "source": "auto",
        }

    ranked = sorted(scores.items(), key=lambda x: -x[1])
    best_cat, best_sc = ranked[0]
    second_sc = ranked[1][1] if len(ranked) > 1 else 0.0
    conf = min(0.99, round(0.45 + (best_sc - second_sc * 0.4) / 10.0, 2))
    if best_sc < 1.5:
        best_cat = "general"
        conf = 0.25

    return {
        "category": best_cat,
        "label_vi": _PRODUCT_CATEGORY_LABELS_VI.get(best_cat, "Đa Lĩnh Vực"),
        "confidence": conf,
        "product_hint": product_hint,
        "source": "auto",
    }


def choose_dominant_broll_canvas(clips):
    """Chọn kích thước khung hình chuẩn (width, height, fps) theo đa số hướng & độ phân giải phổ biến nhất trong kho B-Roll."""
    valid = []
    for c in (clips or []):
        if not isinstance(c, dict):
            continue
        w = int(c.get("width") or 0)
        h = int(c.get("height") or 0)
        fps = float(c.get("fps") or 30.0)
        if w > 0 and h > 0:
            valid.append((max(2, (w // 2) * 2), max(2, (h // 2) * 2), fps if fps > 0 else 30.0))
    if not valid:
        return None

    n_port = sum(1 for w, h, _ in valid if h > w)
    n_land = sum(1 for w, h, _ in valid if w >= h)
    if n_port > n_land:
        pool = [x for x in valid if x[1] > x[0]]
        orient = "portrait"
    elif n_land > n_port:
        pool = [x for x in valid if x[0] >= x[1]]
        orient = "landscape"
    else:
        pool = valid
        orient = "portrait" if valid[0][1] > valid[0][0] else "landscape"

    counts = {}
    fps_map = {}
    for w, h, fps in pool:
        counts[(w, h)] = counts.get((w, h), 0) + 1
        fps_map.setdefault((w, h), []).append(fps)

    best_wh = max(counts.keys(), key=lambda wh: (counts[wh], wh[0] * wh[1]))
    fps_list = sorted(fps_map[best_wh])
    chosen_fps = fps_list[len(fps_list) // 2] if fps_list else 30.0
    bw, bh = best_wh
    if bw == bh:
        orient = "square"
    elif bh > bw:
        orient = "portrait"
    else:
        orient = "landscape"
    return {"width": bw, "height": bh, "fps": round(float(chosen_fps), 3), "orientation": orient}


_RELATED_TOPICS = {
    "mat_dong_ho": ["man_hinh", "thao_tac_ui", "thiet_ke"],
    "deo_co_tay": ["tren_tay", "the_thao_watch", "day_deo"],
    "day_deo": ["chat_lieu", "thiet_ke", "deo_co_tay"],
    "num_xoay": ["khung_vien", "thiet_ke", "mat_dong_ho"],
    "cam_bien": ["suc_khoe", "chat_lieu"],
    "suc_khoe": ["cam_bien", "the_thao_watch", "ung_dung_app"],
    "the_thao_watch": ["the_thao", "deo_co_tay", "suc_khoe"],
    "thao_tac_ui": ["man_hinh", "mat_dong_ho", "ung_dung_app"],
    "tai_nghe": ["deo_tai_nghe", "over_ear", "phu_kien"],
    "deo_tai_nghe": ["tai_nghe", "tren_tay", "over_ear"],
    "over_ear": ["tai_nghe", "thiet_ke", "deo_tai_nghe"],
    "loa": ["thiet_ke", "khong_gian"],
    "micro": ["thiet_ke", "lam_viec"],
    "am_thanh_app": ["ung_dung_app", "man_hinh"],
    "chuot": ["ban_phim", "lam_viec", "choi_game"],
    "linh_kien": ["tan_nhiet", "ban_phim", "hieu_nang"],
    "tan_nhiet": ["ban_phim", "linh_kien", "hieu_nang"],
    "luu_tru": ["linh_kien", "hub_dock", "hieu_nang"],
    "mang_ket_noi": ["lam_viec", "thiet_ke"],
    "but_cam_ung": ["man_hinh", "lam_viec", "tai_lieu"],
    "may_anh": ["camera", "tren_tay", "thiet_ke"],
    "camera": ["may_anh", "action_cam", "man_hinh"],
    "action_cam": ["camera", "the_thao", "khang_nuoc"],
    "gimbal": ["may_anh", "tren_tay"],
    "drone": ["phong_canh", "may_anh"],
    "anh_sang_studio": ["khong_gian", "may_anh"],
    "the_nho_pin": ["phu_kien", "sac_pin"],
    "sac_du_phong": ["sac_pin", "cu_sac_cap"],
    "cu_sac_cap": ["sac_pin", "sac_du_phong", "phu_kien"],
    "hub_dock": ["khung_vien", "luu_tru", "phu_kien"],
    "do_cong_suat": ["hieu_nang", "sac_pin", "cu_sac_cap"],
    "sac_pin": ["sac_du_phong", "cu_sac_cap", "phu_kien"],
    "khang_nuoc": ["chat_lieu", "the_thao_watch"],
    "thiet_ke": ["mat_lung", "chat_lieu", "khung_vien"],
    "chat_lieu": ["thiet_ke", "mat_lung", "khung_vien"],
    "mat_lung": ["thiet_ke", "chat_lieu"],
    "hieu_nang": ["choi_game", "tan_nhiet", "suc_khoe"],
    "so_sanh": ["thiet_ke", "man_hinh"],
    "ung_dung_app": ["man_hinh", "thao_tac_ui", "am_thanh_app"],
    "robot_hut_bui": ["khong_gian", "ung_dung_app"],
    "may_hut_bui": ["khong_gian", "tren_tay"],
    "loc_khong_khi": ["khong_gian", "thiet_ke"],
    "an_ninh": ["ung_dung_app", "khong_gian"],
    "tv_may_chieu": ["man_hinh", "khong_gian"],
    "den_thong_minh": ["khong_gian", "thiet_ke"],
    "gia_dung_bep": ["am_thuc", "do_uong", "khong_gian"],
    "cham_soc_ca_nhan": ["thiet_ke", "tren_tay"],
    "ngoai_that_xe": ["du_lich", "thiet_ke"],
    "noi_that_xe": ["khong_gian", "thiet_ke"],
    "man_hinh_xe": ["man_hinh", "ung_dung_app"],
    "camera_hanh_trinh": ["camera", "du_lich"],
    "sac_xe": ["sac_pin", "ngoai_that_xe"],
}

_BROLL_TOPIC_GROUPS = [
    ("mat_dong_ho", [
        "mặt đồng hồ", "watch face", "kim đồng hồ", "mặt tròn", "mặt vuông", "always on display", "aod"
    ], 6.4),
    ("deo_co_tay", [
        "đeo trên tay", "đeo cổ tay", "cổ tay", "trên cổ tay", "cảm giác đeo", "đeo rất nhẹ", "nhẹ tay", "ôm tay"
    ], 6.3),
    ("day_deo", [
        "dây đeo", "dây silicon", "dây da", "dây titan", "dây vải", "khóa cài", "thay dây", "dây đồng hồ"
    ], 6.2),
    ("num_xoay", [
        "núm xoay", "digital crown", "viền bezel", "vòng bezel", "nút xoay", "nút bấm cạnh"
    ], 6.2),
    ("cam_bien", [
        "cảm biến nhịp tim", "cảm biến mặt đáy", "mặt đáy", "đèn xanh", "đèn led đo", "cảm biến sinh trắc"
    ], 6.3),
    ("suc_khoe", [
        "nhịp tim", "spo2", "oxy trong máu", "điện tâm đồ", "ecg", "giấc ngủ", "theo dõi giấc ngủ",
        "stress", "căng thẳng", "calo", "bước chân", "sức khỏe", "chu kỳ"
    ], 6.2),
    ("the_thao_watch", [
        "chế độ luyện tập", "bài tập chạy", "đo quãng đường", "gps", "bản đồ chạy", "nhịp chạy", "pace"
    ], 6.1),
    ("thao_tac_ui", [
        "thao tác vuốt", "vuốt chạm", "trả lời cuộc gọi", "nhận thông báo", "tin nhắn trên đồng hồ", "giao diện mượt"
    ], 5.8),
    ("tai_nghe", [
        "tai nghe", "true wireless", "airpods", "earbuds", "hộp sạc tai nghe", "mở nắp hộp", "in-ear"
    ], 6.2),
    ("deo_tai_nghe", [
        "đeo tai nghe", "cảm giác đeo tai", "bám tai", "chống ồn chủ động", "anc", "xuyên âm", "cách âm"
    ], 6.2),
    ("over_ear", [
        "chụp tai", "over-ear", "over ear", "đệm tai", "headband", "headphone"
    ], 6.2),
    ("loa", [
        "loa bluetooth", "chiếc loa", "công suất loa", "dải bass", "âm trầm", "loa di động", "soundbar"
    ], 6.1),
    ("micro", [
        "micro", "mic thu âm", "mic cài áo", "lọc tạp âm", "thu âm", "podcast"
    ], 6.1),
    ("am_thanh_app", [
        "chỉnh eq", "equalizer", "chất âm", "codec ldac", "aptx", "núm âm lượng", "dac"
    ], 5.8),
    ("chuot", [
        "con chuột", "chuột không dây", "chuột gaming", "mắt đọc", "con lăn", "switch chuột", "dpi", "polling rate"
    ], 6.2),
    ("linh_kien", [
        "card đồ họa", "vga", "mainboard", "bo mạch chủ", "thùng pc", "case máy tính", "nguồn psu", "bộ xử lý"
    ], 6.2),
    ("tan_nhiet", [
        "tản nhiệt", "quạt tản nhiệt", "aeroblade", "keo tản nhiệt", "kim loại lỏng", "ống dẫn nhiệt", "tản nhiệt nước", "aio"
    ], 6.0),
    ("luu_tru", [
        "ổ cứng", "ssd di động", "nvme", "tốc độ đọc ghi", "dung lượng lưu trữ", "thẻ nhớ", "ram "
    ], 6.0),
    ("mang_ket_noi", [
        "router", "wifi 6", "wifi 7", "bộ phát wifi", "mesh", "cổng lan", "nas"
    ], 6.0),
    ("but_cam_ung", [
        "bút cảm ứng", "stylus", "apple pencil", "s pen", "viết vẽ", "độ trễ bút", "lực nhấn"
    ], 6.2),
    ("may_anh", [
        "máy ảnh", "mirrorless", "dslr", "body máy", "kính ngắm", "viewfinder", "màn trập"
    ], 6.2),
    ("action_cam", [
        "action cam", "gopro", "osmo action", "insta360", "camera 360", "gắn mũ bảo hiểm"
    ], 6.2),
    ("gimbal", [
        "gimbal", "tay cầm chống rung", "chống rung 3 trục", "cân gimbal"
    ], 6.2),
    ("drone", [
        "flycam", "drone", "bay trên cao", "cánh quạt", "tay cầm điều khiển"
    ], 6.2),
    ("anh_sang_studio", [
        "đèn studio", "softbox", "chân máy", "tripod", "đèn led quay", "hậu trường quay"
    ], 5.9),
    ("the_nho_pin", [
        "thẻ nhớ sd", "cfexpress", "pin máy ảnh", "khe thẻ"
    ], 5.9),
    ("sac_du_phong", [
        "sạc dự phòng", "pin dự phòng", "power bank", "mah", "magsafe"
    ], 6.2),
    ("cu_sac_cap", [
        "củ sạc", "sạc gan", "dây cáp", "cáp sạc", "bọc dù", "pd 3.1"
    ], 6.1),
    ("hub_dock", [
        "cổng chuyển", "usb-c hub", "hub mở rộng", "docking station", "đầu đọc thẻ"
    ], 6.1),
    ("do_cong_suat", [
        "đo công suất", "watt", "công suất thực", "nhiệt độ sạc", "dòng điện"
    ], 6.0),
    ("robot_hut_bui", [
        "robot hút bụi", "trạm sạc tự đổ rác", "giẻ lau", "lực hút", "lidar", "tránh vật cản"
    ], 6.3),
    ("may_hut_bui", [
        "máy hút bụi cầm tay", "đầu hút", "hộp bụi", "tia laser soi bụi"
    ], 6.2),
    ("loc_khong_khi", [
        "máy lọc không khí", "màng lọc hepa", "bụi mịn", "pm2.5", "máy hút ẩm", "quạt thông minh"
    ], 6.2),
    ("an_ninh", [
        "camera an ninh", "khóa thông minh", "khóa vân tay", "chuông cửa", "báo động"
    ], 6.2),
    ("tv_may_chieu", [
        "tivi", "smart tv", "máy chiếu", "độ phân giải 4k", "rạp phim tại gia"
    ], 6.1),
    ("den_thong_minh", [
        "đèn thông minh", "dải led", "công tắc thông minh", "đổi màu ánh sáng"
    ], 6.0),
    ("gia_dung_bep", [
        "máy pha cà phê", "nồi chiên không dầu", "ấm đun", "máy xay", "nhà bếp"
    ], 6.0),
    ("cham_soc_ca_nhan", [
        "bàn chải điện", "máy sấy tóc", "máy cạo râu", "cân điện tử", "súng massage"
    ], 6.1),
    ("ngoai_that_xe", [
        "ngoại thất", "đầu xe", "đèn pha", "mâm xe", "bánh xe", "xe điện", "ô tô"
    ], 6.1),
    ("noi_that_xe", [
        "nội thất xe", "khoang lái", "vô lăng", "ghế ngồi", "cửa sổ trời"
    ], 6.1),
    ("man_hinh_xe", [
        "màn hình trung tâm", "carplay", "android auto", "bản đồ dẫn đường", "taplo"
    ], 6.1),
    ("camera_hanh_trinh", [
        "camera hành trình", "dashcam", "camera 360", "cảm biến lùi"
    ], 6.1),
    ("sac_xe", [
        "trạm sạc", "cắm sạc xe", "pin xe điện", "quãng đường di chuyển"
    ], 6.1),
    ("sac_pin", [
        "pin", "sạc pin", "thời lượng pin", "sạc nhanh", "sạc không dây", "đế sạc", "cắm sạc", "dùng được mấy ngày"
    ], 5.6),
    ("khang_nuoc", [
        "kháng nước", "chống nước", "5atm", "ip68", "ip67", "ipx", "đi mưa", "bơi lội", "rửa tay", "giọt nước"
    ], 5.9),
    ("thiet_ke", [
        "thiết kế", "kiểu dáng", "ngoại hình", "tổng thể", "mỏng nhẹ", "gọn gàng", "sang trọng", "tối giản"
    ], 5.2),
    ("chat_lieu", [
        "chất liệu", "hoàn thiện", "khung titan", "vỏ nhôm", "thép không gỉ", "kính sapphire", "nhám mờ", "bám vân tay"
    ], 5.5),
    ("hieu_nang", [
        "hiệu năng", "điểm benchmark", "trọng lượng", "cân nặng", "gam", "kg", "nhiệt độ", "tốc độ xử lý"
    ], 5.4),
    ("so_sanh", [
        "so sánh", "đặt cạnh", "khác biệt", "nâng cấp so với", "thế hệ trước"
    ], 5.6),
    ("ung_dung_app", [
        "ứng dụng", "kết nối app", "đồng bộ điện thoại", "app quản lý", "cài đặt trên điện thoại"
    ], 5.6),
    ("choi_game", [
        "chơi game", "liên quân", "pubg", "genshin", "valorant", "cs2", "fps",
        "tựa game", "combat", "mượt mà khi chơi", "nhiệt độ gaming", "độ ổn định khung hình"
    ], 6.2),
    ("tren_tay", [
        "cảm giác cầm", "cầm nắm", "cầm trên tay", "trên tay", "đầm tay", "vừa tay",
        "kích thước", "trải nghiệm cầm", "mỏi tay", "cầm máy", "cầm một tay", "cầm hai tay",
        "mang đi di chuyển", "workstation"
    ], 5.7),
    ("khung_vien", [
        "khung viền", "cạnh viền", "viền máy", "viền phẳng", "viền kim loại", "viền nhựa",
        "nút bấm", "phím bấm", "nút nguồn", "phím âm lượng", "tăng giảm âm lượng",
        "cổng sạc", "type-c", "type c", "usb-c", "usb-a", "thunderbolt", "hdmi", "cổng kết nối",
        "dải loa", "loa kép", "6 loa", "jack 3.5", "jack tai nghe",
        "cạnh bên", "cạnh đáy", "cạnh trên", "cạnh trước", "vân tay cạnh bên", "vát phẳng"
    ], 5.5),
    ("ban_phim", [
        "bàn phím", "phím wasd", "mũi tên", "công tắc từ tính", "phản hồi", "led rgb",
        "touchpad", "khe ram", "64gb ram", "core ultra"
    ], 5.6),
    ("mat_lung", [
        "mặt lưng", "lưng máy", "mặt sau", "kính nhám", "màu sắc", "màu tím",
        "màu bạc", "màu xám", "màu xanh", "màu đen", "góc cạnh", "mồ hôi", "logo", "họa tiết", "nhựa bóng", "lưng kính", "vỏ máy"
    ], 5.4),
    ("man_hinh", [
        "màn hình", "hiển thị", "oled", "amoled", "miniled", "mini led", "ips", "display", "tấm nền",
        "120hz", "240hz", "4k", "dual mode", "tần số quét", "độ sáng", "nits", "hdr", "dci-p3",
        "tương phản", "viền màn hình", "viền mỏng", "nốt ruồi", "18 inch", "màn hình rời",
        "tai thỏ", "full hd", "màu sắc rực rỡ", "lướt web", "xem video", "tiktok", "youtube"
    ], 5.2),
    ("camera", [
        "camera", "cụm camera", "cụm cam", "ống kính", "mắt cam", "mắt camera", "webcam",
        "chụp ảnh", "bức ảnh", "quay video", "quay phim", "50mp", "108mp", "50 megapixel",
        "tele", "zoom", "góc rộng", "siêu rộng", "xóa phông", "đèn flash", "chụp đêm"
    ], 5.2),
    ("phu_kien", [
        "mở hộp", "trong hộp", "phụ kiện đi kèm", "unbox", "hộp đựng", "phụ kiện"
    ], 5.0),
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
        "thành phố", "đô thị", "xe máy", "cung đường", "check-in", "di chuyển"
    ], 5.2),
    ("khong_gian", [
        "nội thất", "căn hộ", "phòng khách", "phòng ngủ", "decor", "ánh sáng", "không gian",
        "kiến trúc", "cửa sổ", "góc làm việc", "phòng thu", "studio", "chung cư"
    ], 5.2),
    ("lam_viec", [
        "công việc", "văn phòng", "năng suất", "phần mềm", "lập trình", "code", "dự án",
        "timeline", "biểu đồ", "báo cáo", "tài liệu", "họp", "dựng video", "render"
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
        "thể thao", "tập gym", "chạy bộ", "tập luyện", "vận động", "bài tập",
        "đạp xe", "thể hình", "cardio", "giảm cân", "bơi"
    ], 5.2),
    ("doi_song", [
        "cuộc sống", "thói quen", "hàng ngày", "bạn bè", "gia đình", "trò chuyện", "chia sẻ",
        "trải nghiệm thực tế", "buổi sáng", "cuối tuần", "biểu cảm", "cảm xúc"
    ], 4.6)
]

_BROLL_TOPIC_NAMES_VI = {
    "mat_dong_ho": "Mặt Đồng Hồ",
    "deo_co_tay": "Đeo Trên Cổ Tay",
    "day_deo": "Dây Đeo & Khóa Cài",
    "num_xoay": "Núm Xoay & Viền Bezel",
    "cam_bien": "Cảm Biến Mặt Đáy",
    "suc_khoe": "Chỉ Số Sức Khỏe",
    "the_thao_watch": "Luyện Tập & GPS",
    "thao_tac_ui": "Thao Tác Giao Diện",
    "tai_nghe": "Tai Nghe & Hộp Sạc",
    "deo_tai_nghe": "Đeo Tai Nghe & ANC",
    "over_ear": "Tai Nghe Chụp Tai",
    "loa": "Loa & Âm Thanh",
    "micro": "Micro Thu Âm",
    "am_thanh_app": "EQ & Điều Khiển Âm Thanh",
    "chuot": "Chuột Máy Tính",
    "linh_kien": "Linh Kiện & Phần Cứng PC",
    "tan_nhiet": "Tản Nhiệt & Quạt",
    "luu_tru": "Ổ Cứng & Lưu Trữ",
    "mang_ket_noi": "Wi-Fi & Thiết Bị Mạng",
    "but_cam_ung": "Bút Cảm Ứng & Vẽ",
    "may_anh": "Thân Máy Ảnh",
    "action_cam": "Action Cam & 360",
    "gimbal": "Gimbal Chống Rung",
    "drone": "Flycam / Drone",
    "anh_sang_studio": "Đèn & Setup Studio",
    "the_nho_pin": "Thẻ Nhớ & Pin",
    "sac_du_phong": "Pin Sạc Dự Phòng",
    "cu_sac_cap": "Củ Sạc & Dây Cáp",
    "hub_dock": "USB-C Hub & Dock",
    "do_cong_suat": "Đo Công Suất Sạc",
    "robot_hut_bui": "Robot Hút Bụi",
    "may_hut_bui": "Máy Hút Bụi Cầm Tay",
    "loc_khong_khi": "Máy Lọc Không Khí",
    "an_ninh": "Camera & Khóa Thông Minh",
    "tv_may_chieu": "Smart TV & Máy Chiếu",
    "den_thong_minh": "Đèn & Công Tắc Thông Minh",
    "gia_dung_bep": "Thiết Bị Bếp Thông Minh",
    "cham_soc_ca_nhan": "Chăm Sóc Cá Nhân",
    "ngoai_that_xe": "Ngoại Thất Xe",
    "noi_that_xe": "Nội Thất Khoang Lái",
    "man_hinh_xe": "Màn Hình Trung Tâm Xe",
    "camera_hanh_trinh": "Camera Hành Trình",
    "sac_xe": "Trụ Sạc Xe Điện",
    "sac_pin": "Pin & Sạc",
    "khang_nuoc": "Kháng Nước & Độ Bền",
    "thiet_ke": "Thiết Kế & Ngoại Hình",
    "chat_lieu": "Chất Liệu & Hoàn Thiện",
    "hieu_nang": "Hiệu Năng & Thông Số",
    "so_sanh": "So Sánh Sản Phẩm",
    "ung_dung_app": "Ứng Dụng Điều Khiển",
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
        self.last_project_canvas = None
        self.last_product_context = None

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

    def _probe_broll_dimensions(self, file_path):
        """Đo chính xác width, height (đã xoay đúng chiều), fps, duration và góc xoay CCW của clip B-Roll."""
        res_info = {"width": 0, "height": 0, "fps": 30.0, "duration": 0.0, "ccw_rot": 0}
        if not file_path or not os.path.isfile(file_path):
            return res_info
        if self.ffprobe_path and os.path.isfile(self.ffprobe_path):
            try:
                cmd = [
                    self.ffprobe_path, "-v", "quiet",
                    "-print_format", "json",
                    "-show_format", "-show_streams",
                    file_path
                ]
                pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=_win_no_window())
                if pr.returncode == 0 and pr.stdout:
                    data = json.loads(pr.stdout)
                    dur = float((data.get("format") or {}).get("duration") or 0.0)
                    for st in data.get("streams", []):
                        if st.get("codec_type") != "video":
                            continue
                        disp = st.get("disposition") or {}
                        if disp.get("attached_pic") == 1:
                            continue
                        w = int(st.get("width") or 0)
                        h = int(st.get("height") or 0)
                        if w <= 0 or h <= 0:
                            continue
                        ccw_rot = 0
                        sd_rot = None
                        for sd in st.get("side_data_list") or []:
                            if "rotation" in sd:
                                try:
                                    sd_rot = int(float(sd["rotation"]))
                                    break
                                except Exception:
                                    pass
                        if sd_rot is not None:
                            ccw_rot = sd_rot % 360
                        else:
                            tags = st.get("tags") or {}
                            if "rotate" in tags:
                                try:
                                    ccw_rot = (-int(float(tags["rotate"]))) % 360
                                except Exception:
                                    ccw_rot = 0
                        if ccw_rot in (90, 270):
                            w, h = h, w
                        fps_val = 30.0
                        fr = st.get("avg_frame_rate") or st.get("r_frame_rate") or "30/1"
                        if "/" in str(fr):
                            num, den = str(fr).split("/", 1)
                            try:
                                if float(den) > 0 and float(num) > 0:
                                    fps_val = float(num) / float(den)
                            except Exception:
                                pass
                        elif fr:
                            try:
                                if float(fr) > 0:
                                    fps_val = float(fr)
                            except Exception:
                                pass
                        if dur <= 0 and st.get("duration"):
                            try:
                                dur = float(st["duration"])
                            except Exception:
                                pass
                        res_info.update({
                            "width": max(2, (w // 2) * 2),
                            "height": max(2, (h // 2) * 2),
                            "fps": round(fps_val, 3),
                            "duration": round(dur, 2) if dur > 0 else 0.0,
                            "ccw_rot": ccw_rot,
                        })
                        return res_info
            except Exception:
                pass
        try:
            import av
            with av.open(file_path) as container:
                vs = next((s for s in container.streams if s.type == "video"), None)
                if vs:
                    dur = float(container.duration / 1000000.0) if container.duration else 0.0
                    if dur <= 0 and vs.duration and vs.time_base:
                        dur = float(vs.duration * vs.time_base)
                    w = int(vs.width or 0)
                    h = int(vs.height or 0)
                    ccw_rot = 0
                    meta = getattr(vs, "metadata", None) or {}
                    if "rotate" in meta:
                        try:
                            ccw_rot = (-int(float(meta["rotate"]))) % 360
                        except Exception:
                            ccw_rot = 0
                    if ccw_rot in (90, 270) and w > 0 and h > 0:
                        w, h = h, w
                    res_info.update({
                        "width": max(2, (w // 2) * 2) if w > 0 else 0,
                        "height": max(2, (h // 2) * 2) if h > 0 else 0,
                        "fps": round(float(vs.average_rate or 30.0), 3),
                        "duration": round(dur, 2) if dur > 0 else 0.0,
                        "ccw_rot": ccw_rot,
                    })
        except Exception:
            pass
        return res_info

    def probe_broll_clip(self, file_path, temp_dir=None):
        """Lấy thông tin video B-Roll (đã tính xoay khung hình) và trích xuất thumbnail nhẹ."""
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

        probed = self._probe_broll_dimensions(file_path)
        if probed["duration"] > 0:
            info["duration"] = probed["duration"]
        if probed["width"] > 0 and probed["height"] > 0:
            info["width"] = probed["width"]
            info["height"] = probed["height"]
        if probed["fps"] > 0:
            info["fps"] = probed["fps"]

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
        Trích xuất 4 khung hình tại [15%, 38%, 62%, 85%] (xoay đúng chiều hiển thị & giữ nguyên tỷ lệ khung hình),
        kèm điểm độ nét (Laplacian variance) và độ sáng trung bình, tự động chọn auto_best_in_sec.
        """
        pcts = [0.15, 0.38, 0.62, 0.85]
        frames_imgs = []
        timestamps = []
        sharp_scores = []
        dim_info = self._probe_broll_dimensions(file_path)
        dur_sec = float(dim_info.get("duration") or 10.0)
        ccw_rot = int(dim_info.get("ccw_rot") or 0)

        try:
            import av
            import cv2
            import numpy as np
            from PIL import Image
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
                                if ccw_rot == 90:
                                    img = img.transpose(Image.Transpose.ROTATE_90)
                                elif ccw_rot == 180:
                                    img = img.transpose(Image.Transpose.ROTATE_180)
                                elif ccw_rot == 270:
                                    img = img.transpose(Image.Transpose.ROTATE_270)
                                img_small = img.copy()
                                img_small.thumbnail((512, 512), Image.BICUBIC)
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
        Trích xuất Contact Sheet 2x2 gồm 4 khung hình đứng thẳng đúng tỷ lệ (ngang 960x540 hoặc dọc 540x960)
        có đóng dấu thời gian (15%, 38%, 62%, 85%) để AI Vision nhìn toàn cảnh clip B-Roll & chọn best_in_sec.
        """
        frames_imgs, timestamps, sharp_scores, auto_best = self._extract_broll_frames_and_sharpness(file_path)

        try:
            from PIL import Image, ImageDraw, ImageOps
            if frames_imgs:
                fw, fh = frames_imgs[0].size
                is_portrait = fh > fw
                tile_w, tile_h = (270, 480) if is_portrait else (480, 270)
                sheet = Image.new("RGB", (tile_w * 2, tile_h * 2), (14, 14, 18))
                draw = ImageDraw.Draw(sheet)
                coords = [(0, 0), (tile_w, 0), (0, tile_h), (tile_w, tile_h)]
                for idx in range(min(4, len(frames_imgs))):
                    cx, cy = coords[idx]
                    fitted = ImageOps.pad(frames_imgs[idx], (tile_w, tile_h), method=Image.BICUBIC, color=(14, 14, 18))
                    sheet.paste(fitted, (cx, cy))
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

    def _build_vision_prompt_context(self, product_context=None):
        if isinstance(product_context, dict) and product_context.get("category") not in ("", "general", "auto", None):
            lbl = product_context.get("label_vi") or product_context.get("category")
            hint = product_context.get("product_hint") or ""
            hint_str = f" ({hint})" if hint else ""
            return f"NGỮ CẢNH SẢN PHẨM CHÍNH: {lbl}{hint_str}. Hãy nhận diện chính xác đúng loại sản phẩm thực tế trong ảnh, TUYỆT ĐỐI KHÔNG gán nhầm thành điện thoại nếu trong ảnh là đồng hồ, tai nghe, laptop, máy ảnh, gia dụng...\n"
        return "Lưu ý: Sản phẩm có thể là bất kỳ thiết bị công nghệ nào (đồng hồ thông minh, tai nghe, loa, laptop, PC, tablet, máy ảnh, drone, gia dụng thông minh, sạc dự phòng, xe điện, điện thoại) hoặc cảnh đời sống.\n"

    def analyze_broll_vision_gemini(self, file_path, temp_dir, product_context=None):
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

            ctx_hint = self._build_vision_prompt_context(product_context)
            prompt = (
                "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 (từ đầu đến cuối) của 1 clip B-Roll.\n"
                + ctx_hint +
                "Chọn primary_topic phù hợp nhất:\n"
                "- Chung công nghệ: thiet_ke | chat_lieu | khung_vien | man_hinh | tren_tay | phu_kien | sac_pin | khang_nuoc | hieu_nang | so_sanh | ung_dung_app\n"
                "- Smartwatch: mat_dong_ho | deo_co_tay | day_deo | num_xoay | cam_bien | suc_khoe | the_thao_watch | thao_tac_ui\n"
                "- Audio: tai_nghe | deo_tai_nghe | over_ear | loa | micro | am_thanh_app\n"
                "- Laptop/PC/Tablet: ban_phim | chuot | linh_kien | tan_nhiet | luu_tru | mang_ket_noi | but_cam_ung | choi_game\n"
                "- Camera/Sạc/Gia dụng/Xe: may_anh | camera | action_cam | gimbal | drone | anh_sang_studio | the_nho_pin | sac_du_phong | cu_sac_cap | hub_dock | do_cong_suat | robot_hut_bui | may_hut_bui | loc_khong_khi | an_ninh | tv_may_chieu | den_thong_minh | gia_dung_bep | cham_soc_ca_nhan | ngoai_that_xe | noi_that_xe | man_hinh_xe | camera_hanh_trinh | sac_xe | mat_lung\n"
                "- Đời sống/Đa lĩnh vực: lam_viec | tai_lieu | am_thuc | do_uong | phong_canh | du_lich | khong_gian | my_pham | thoi_trang | the_thao | doi_song | bieu_cam\n"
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

    def analyze_broll_vision_gemini_batch(self, clips_batch, temp_dir, product_context=None):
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

            ctx_hint = self._build_vision_prompt_context(product_context)
            batch_prompt = (
                f"Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Bên dưới là {len(sheet_entries)} ảnh lưới 2x2 (có đóng dấu t=...s) của {len(sheet_entries)} clip B-Roll.\n"
                + ctx_hint +
                "Hãy phân tích CHÍNH XÁC từng clip theo đúng chỉ số clip_index:\n"
                "- Công nghệ chung & Smartwatch/Audio/Laptop/PC/Camera/Sạc/Gia dụng/Xe: thiet_ke | chat_lieu | khung_vien | man_hinh | tren_tay | phu_kien | sac_pin | khang_nuoc | hieu_nang | so_sanh | ung_dung_app | mat_dong_ho | deo_co_tay | day_deo | num_xoay | cam_bien | suc_khoe | the_thao_watch | thao_tac_ui | tai_nghe | deo_tai_nghe | over_ear | loa | micro | am_thanh_app | ban_phim | chuot | linh_kien | tan_nhiet | luu_tru | mang_ket_noi | but_cam_ung | choi_game | may_anh | camera | action_cam | gimbal | drone | anh_sang_studio | the_nho_pin | sac_du_phong | cu_sac_cap | hub_dock | do_cong_suat | robot_hut_bui | may_hut_bui | loc_khong_khi | an_ninh | tv_may_chieu | den_thong_minh | gia_dung_bep | cham_soc_ca_nhan | ngoai_that_xe | noi_that_xe | man_hinh_xe | camera_hanh_trinh | sac_xe | mat_lung\n"
                "- Đa lĩnh vực khác: lam_viec | tai_lieu | am_thuc | do_uong | phong_canh | du_lich | khong_gian | my_pham | thoi_trang | the_thao | doi_song | bieu_cam\n"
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

    def analyze_broll_vision_ollama(self, file_path, temp_dir, model_name=None, product_context=None):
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

            ctx_hint = self._build_vision_prompt_context(product_context)
            prompt = (
                "Bạn là đạo diễn dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 có nhãn t=...s của clip B-Roll.\n"
                + ctx_hint +
                "Chọn nhóm: thiet_ke | chat_lieu | khung_vien | man_hinh | tren_tay | phu_kien | sac_pin | khang_nuoc | hieu_nang | so_sanh | ung_dung_app | mat_dong_ho | deo_co_tay | day_deo | num_xoay | cam_bien | suc_khoe | the_thao_watch | thao_tac_ui | tai_nghe | deo_tai_nghe | over_ear | loa | micro | ban_phim | chuot | linh_kien | tan_nhiet | may_anh | camera | action_cam | gimbal | drone | sac_du_phong | cu_sac_cap | robot_hut_bui | loc_khong_khi | tv_may_chieu | ngoai_that_xe | noi_that_xe | mat_lung | choi_game | lam_viec | am_thuc | do_uong | du_lich | phong_canh | khong_gian | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu.\n"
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

    def analyze_broll_vision_openai(self, file_path, temp_dir, product_context=None):
        """Sử dụng OpenAI GPT-4o-mini Vision để nhận diện nội dung video B-Roll."""
        if not self.api_key:
            return None

        keyframe_path = os.path.join(get_autocut_cache_dir("temp"), f"vision_oai_{uuid.uuid4().hex[:8]}.jpg")
        try:
            if not self._extract_broll_contact_sheet(file_path, keyframe_path):
                return None

            with open(keyframe_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode("utf-8")

            ctx_hint = self._build_vision_prompt_context(product_context)
            prompt = (
                "Bạn là đạo diễn dựng phim đa lĩnh vực chuyên nghiệp. Ảnh này là lưới 2x2 có nhãn t=...s của clip B-Roll.\n"
                + ctx_hint +
                "Chọn nhóm phù hợp: thiet_ke | chat_lieu | khung_vien | man_hinh | tren_tay | phu_kien | sac_pin | khang_nuoc | hieu_nang | so_sanh | ung_dung_app | mat_dong_ho | deo_co_tay | day_deo | num_xoay | cam_bien | suc_khoe | the_thao_watch | thao_tac_ui | tai_nghe | deo_tai_nghe | over_ear | loa | micro | ban_phim | chuot | linh_kien | tan_nhiet | may_anh | camera | action_cam | gimbal | drone | sac_du_phong | cu_sac_cap | robot_hut_bui | loc_khong_khi | tv_may_chieu | ngoai_that_xe | noi_that_xe | mat_lung | choi_game | lam_viec | am_thuc | do_uong | du_lich | phong_canh | khong_gian | my_pham | thoi_trang | the_thao | doi_song | bieu_cam | tai_lieu.\n"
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

    def analyze_broll_vision_onnx(self, file_path, product_context=None):
        """Phân tích ngữ nghĩa B-Roll 100% Offline bằng CLIP ViT-B-32 ONNX + chấm điểm độ nét."""
        try:
            from onnx_vision_engine import get_onnx_clip_engine
            engine = get_onnx_clip_engine()
            if not engine.is_ready():
                return None
            frames_imgs, timestamps, sharp_scores, auto_best = self._extract_broll_frames_and_sharpness(file_path)
            if not frames_imgs:
                return None
            res = engine.analyze_frames(frames_imgs, timestamps=timestamps, sharp_scores=sharp_scores, product_context=product_context)
            if res and res.get("best_in_sec") is None:
                res["best_in_sec"] = auto_best
            return res
        except Exception as ex:
            print(f"[Warning] ONNX CLIP Vision failed for {os.path.basename(file_path)}: {ex}", file=sys.stderr)
            return None

    def analyze_broll_vision_local(self, file_path, temp_dir, product_context=None):
        """
        Phân tích thị giác AI Offline 100%:
        1. CLIP ViT-B-32 ONNX (mọi GPU/CPU, không cần cài thêm Ollama).
        2. Ollama Vision (nếu đang bật) -> fallback OpenCV heuristic.
        """
        res_onnx = self.analyze_broll_vision_onnx(file_path, product_context=product_context)
        if res_onnx:
            return res_onnx
        res = self.analyze_broll_vision_ollama(file_path, temp_dir, product_context=product_context)
        if res:
            return res
        return self._analyze_broll_cv_fallback(file_path, product_context=product_context)

    def _analyze_broll_cv_fallback(self, file_path, product_context=None):
        """Thuật toán Computer Vision dự phòng an toàn (tôn trọng loại sản phẩm, không gán bừa thành điện thoại)."""
        try:
            import cv2
            import numpy as np

            active_cat = ""
            if isinstance(product_context, dict):
                active_cat = str(product_context.get("category") or "").strip().lower()

            cap = cv2.VideoCapture(file_path)
            if not cap.isOpened():
                return {"primary_topic": "chi_tiet", "description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết", "sản phẩm"]}

            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 100)
            frames = []
            for pct in [0.35, 0.65]:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(total_frames * pct))
                ret, frame = cap.read()
                if ret and frame is not None:
                    frames.append(frame)
            cap.release()

            if not frames:
                return {"primary_topic": "chi_tiet", "description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết", "sản phẩm"]}

            scores = {"circle_obj": 0.0, "man_hinh": 0.0, "chat_lieu": 0.0, "khung_vien": 0.0, "tren_tay": 0.0}

            for frame in frames:
                h, w = frame.shape[:2]
                target_w = 480
                target_h = max(60, int(h * (target_w / max(1, w))))
                resized = cv2.resize(frame, (target_w, target_h))
                gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
                hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)

                blurred = cv2.GaussianBlur(gray, (9, 9), 2)
                circ = cv2.HoughCircles(blurred, cv2.HOUGH_GRADIENT, dp=1.2, minDist=30, param1=60, param2=42, minRadius=12, maxRadius=65)
                if circ is not None and len(circ[0]) > 0:
                    scores["circle_obj"] += 6.0 * min(len(circ[0]), 3)

                _, bright_thresh = cv2.threshold(gray, 175, 255, cv2.THRESH_BINARY)
                m_contours, _ = cv2.findContours(bright_thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for cnt in m_contours:
                    area = cv2.contourArea(cnt)
                    if area > (target_w * target_h * 0.15):
                        x, y, cw, ch = cv2.boundingRect(cnt)
                        aspect = max(cw, ch) / (min(cw, ch) + 1e-5)
                        if 1.4 <= aspect <= 2.3:
                            scores["man_hinh"] += 8.0

                center_roi = gray[int(target_h*0.2):int(target_h*0.8), int(target_w*0.2):int(target_w*0.8)]
                std_dev = np.std(center_roi)
                if std_dev < 32.0:
                    scores["chat_lieu"] += 7.0

                edges = cv2.Canny(gray, 60, 160)
                lines = cv2.HoughLinesP(edges, 1, np.pi/180, threshold=60, minLineLength=70, maxLineGap=10)
                if lines is not None and len(lines) >= 4:
                    scores["khung_vien"] += 4.5

                lower_skin = np.array([0, 30, 60], dtype=np.uint8)
                upper_skin = np.array([25, 175, 255], dtype=np.uint8)
                skin_mask = cv2.inRange(hsv, lower_skin, upper_skin)
                skin_ratio = np.count_nonzero(skin_mask) / (target_w * target_h)
                if 0.10 <= skin_ratio <= 0.45:
                    scores["tren_tay"] += 2.5

            top_cat = max(scores, key=scores.get)
            if scores[top_cat] >= 3.5:
                if top_cat == "circle_obj":
                    if active_cat == "smartwatch":
                        return {"primary_topic": "mat_dong_ho", "description": "Cận cảnh mặt đồng hồ thông minh", "tags": ["mặt đồng hồ", "đồng hồ thông minh", "smartwatch"]}
                    if active_cat == "audio":
                        return {"primary_topic": "loa", "description": "Cận cảnh loa hoặc tai nghe", "tags": ["loa", "tai nghe", "âm thanh"]}
                    if active_cat in ("smartphone", "camera_gear"):
                        return {"primary_topic": "camera", "description": "Cận cảnh ống kính camera", "tags": ["camera", "ống kính"]}
                    return {"primary_topic": "thiet_ke", "description": "Cận cảnh chi tiết sản phẩm", "tags": ["thiết kế", "chi tiết", "sản phẩm"]}
                elif top_cat == "man_hinh":
                    return {"primary_topic": "man_hinh", "description": "Cận cảnh màn hình hiển thị sắc nét", "tags": ["màn hình", "hiển thị", "giao diện"]}
                elif top_cat == "chat_lieu":
                    return {"primary_topic": "chat_lieu", "description": "Cận cảnh chất liệu hoàn thiện và màu sắc sản phẩm", "tags": ["chất liệu", "thiết kế", "màu sắc"]}
                elif top_cat == "khung_vien":
                    return {"primary_topic": "khung_vien", "description": "Cận cảnh khung viền, nút bấm và cổng kết nối", "tags": ["khung viền", "cạnh bên", "nút bấm", "cổng kết nối"]}
                else:
                    return {"primary_topic": "tren_tay", "description": "Cảnh trên tay trải nghiệm sản phẩm thực tế", "tags": ["trên tay", "trải nghiệm", "sản phẩm"]}
            return {"primary_topic": "thiet_ke", "description": "Cận cảnh chi tiết sản phẩm", "tags": ["cận cảnh", "chi tiết", "sản phẩm"]}
        except Exception:
            return {"primary_topic": "thiet_ke", "description": "Cận cảnh chi tiết sản phẩm", "tags": ["chi tiết", "sản phẩm"]}

    def match_broll_with_transcript(self, transcript_words, broll_clips, settings=None, progress_callback=None):
        """
        Đối soát và chèn B-Roll vào timeline với Chế Độ Thích Ứng Linh Hoạt Theo Lời Thoại,
        hỗ trợ chế độ Phủ Full 100% (audio_full) khi A-Roll là định dạng Audio.
        """
        if not broll_clips:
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

        is_audio_only = bool(settings.get("is_audio_only", False))
        a_roll_path = str(settings.get("input_path") or settings.get("video_path") or "")
        if not is_audio_only and a_roll_path.lower().endswith(_AUDIO_EXTENSIONS):
            is_audio_only = True

        full_cover_requested = (duration_mode == "audio_full") or bool(settings.get("full_cover_on_audio", False))
        full_cover_active = full_cover_requested and is_audio_only
        effective_duration_mode = "adaptive" if duration_mode == "audio_full" else duration_mode

        media_duration = float(settings.get("media_duration") or settings.get("audio_duration") or 0.0)
        keep_segs = settings.get("keep_segments") or []
        max_keep_end = max((float(seg.get("end", 0.0)) for seg in keep_segs), default=0.0)
        max_word_end = max((float(w.get("end", 0.0)) for w in (transcript_words or [])), default=0.0)
        total_timeline_end = max(media_duration, max_keep_end, max_word_end)

        if not transcript_words:
            if not full_cover_active or total_timeline_end <= 0.05:
                return []

        if full_cover_requested and not is_audio_only and progress_callback:
            progress_callback("A-Roll là định dạng Video → tự động dùng chế độ chèn thông minh theo lời thoại (Adaptive).", progress=10)
        elif full_cover_active and progress_callback:
            progress_callback(f"Phát hiện A-Roll định dạng Audio ({total_timeline_end:.1f}s) → kích hoạt chế độ Phủ Full 100% B-Roll (không khoảng đen).", progress=10)

        # 0. Nhận diện ngữ cảnh loại sản phẩm & nạp bộ nhớ đệm nhãn thị giác v5
        manual_cat = settings.get("product_category") or settings.get("productCategory") or "auto"
        product_context = detect_product_context(
            input_path=a_roll_path,
            transcript_words=transcript_words,
            broll_clips=broll_clips,
            manual_category=manual_cat,
        )
        self.last_product_context = product_context
        active_cat = product_context.get("category", "general")
        if progress_callback and active_cat not in ("", "general", "auto"):
            hint_part = f" ({product_context['product_hint']})" if product_context.get("product_hint") else ""
            progress_callback(f"Ngữ cảnh sản phẩm: {product_context['label_vi']}{hint_part}.", progress=12)

        vision_cache_file = os.path.join(get_autocut_cache_dir("broll"), "vision_cache_v5.json")
        vision_cache = {}
        if os.path.isfile(vision_cache_file):
            try:
                with open(vision_cache_file, "r", encoding="utf-8") as vc_f:
                    loaded_vc = json.load(vc_f)
                    if isinstance(loaded_vc, dict):
                        vision_cache = loaded_vc
            except Exception:
                vision_cache = {}

        # 1. Đo chính xác kích thước xoay đúng chiều, FPS, thời lượng từng video B-Roll & khôi phục nhãn từ cache v5
        for b in broll_clips:
            if not b.get("tags"):
                b["tags"] = self.extract_tags_from_filename(b.get("name") or os.path.basename(b["path"]))
            need_dims = not (int(b.get("width") or 0) > 0 and int(b.get("height") or 0) > 0)
            need_dur = not b.get("duration") or float(b.get("duration") or 0) <= 0
            if (need_dims or need_dur) and os.path.isfile(b.get("path", "")):
                probed = self._probe_broll_dimensions(b["path"])
                if need_dims and probed["width"] > 0 and probed["height"] > 0:
                    b["width"] = probed["width"]
                    b["height"] = probed["height"]
                if (not b.get("fps") or float(b.get("fps") or 0) <= 0) and probed["fps"] > 0:
                    b["fps"] = probed["fps"]
                if need_dur:
                    b["duration"] = probed["duration"] if probed["duration"] > 0 else 10.0
            if not b.get("duration") or float(b.get("duration") or 0) <= 0:
                b["duration"] = 10.0

            if not force_refresh and not b.get("description") and os.path.isfile(b["path"]):
                try:
                    fp = compute_file_fingerprint(b["path"], extra=f"vision_v5_{self.engine}_{active_cat}")
                    cached_item = vision_cache.get(fp) or vision_cache.get(compute_file_fingerprint(b["path"], extra=f"vision_v5_any_{active_cat}"))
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

        self.last_project_canvas = choose_dominant_broll_canvas(broll_clips)

        # 2. Gom nhóm lời thoại A-Roll thành các câu hoàn chỉnh theo ngữ đoạn tự nhiên
        sentences = []
        cur_words = []
        for i, w in enumerate(transcript_words or []):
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

        if not sentences and full_cover_active and total_timeline_end > 0.05:
            matched_placements = self._fill_timeline_full_coverage(
                [],
                broll_clips,
                total_timeline_end,
                sentences=[],
                target_dur=target_dur
            )
            if progress_callback:
                progress_callback(
                    f"Hoàn tất! Đã phủ Full 100% B-Roll ({len(matched_placements)} đoạn, {total_timeline_end:.1f}s) cho A-Roll Audio.",
                    progress=100
                )
            return matched_placements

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
                    v_res = self.analyze_broll_vision_onnx(clip["path"], product_context=product_context)
                    if v_res and isinstance(v_res, dict) and v_res.get("description"):
                        _apply_vision_result(clip, v_res)
                        used_m = v_res.get("model_used", "CLIP-ONNX")
                        if progress_callback:
                            pct = 20 + int(((idx + 1) / total_unlabeled) * 50)
                            progress_callback(f"[{used_m}] ({idx + 1}/{total_unlabeled}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"], product_context=product_context)
                        clip["primary_topic"] = cv_res.get("primary_topic", "thiet_ke")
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
                        v_res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name=target_model, product_context=product_context)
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
                    v_res = self.analyze_broll_vision_onnx(clip["path"], product_context=product_context)
                    if v_res and v_res.get("description"):
                        _apply_vision_result(clip, v_res)
                        if progress_callback:
                            pct = 35 + int(((idx + 1) / len(still_need_onnx)) * 35)
                            progress_callback(f"[{v_res.get('model_used', 'CLIP-ONNX')}] ({idx + 1}/{len(still_need_onnx)}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"], product_context=product_context)
                        clip["primary_topic"] = cv_res.get("primary_topic", "thiet_ke")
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
                        batch_res = self.analyze_broll_vision_gemini_batch(batch, temp_dir, product_context=product_context)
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
                                res = self.analyze_broll_vision_openai(clip["path"], temp_dir, product_context=product_context)
                            else:
                                res = self.analyze_broll_vision_gemini(clip["path"], temp_dir, product_context=product_context)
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
                    res = self.analyze_broll_vision_onnx(clip["path"], product_context=product_context)
                    if not res and check_ollama_available():
                        res = self.analyze_broll_vision_ollama(clip["path"], temp_dir, model_name="qwen2.5vl:7b", product_context=product_context)
                    if res and res.get("description"):
                        _apply_vision_result(clip, res)
                        if progress_callback:
                            pct = 45 + int(((idx + 1) / len(still_unlabeled)) * 25)
                            progress_callback(f"[{res.get('model_used', 'CLIP-ONNX')}] ({idx + 1}/{len(still_unlabeled)}) {clip['name']}: {clip['description']}", progress=pct)
                    else:
                        cv_res = self._analyze_broll_cv_fallback(clip["path"], product_context=product_context)
                        clip["primary_topic"] = cv_res.get("primary_topic", "thiet_ke")
                        clip["description"] = cv_res.get("description", "Cận cảnh chi tiết")
                        clip["tags"] = cv_res.get("tags", ["chi tiết"])

        # 4. Đối soát thời điểm chèn B-Roll vào timeline thông minh & khoa học
        matched_placements = None

        # Đảm bảo tất cả clip B-Roll đều có primary_topic & lưu cache nhãn thị giác v5 xuống ổ đĩa
        cache_dirty = False
        for b in broll_clips:
            if not b.get("primary_topic"):
                d_chk = (b.get("description", "") + " " + b.get("name", "") + " " + " ".join(b.get("tags", []))).lower()
                inferred_topic = "chi_tiet"
                for t_id, t_kws, _ in _BROLL_TOPIC_GROUPS:
                    if any(kw in d_chk for kw in t_kws):
                        inferred_topic = t_id
                        break
                b["primary_topic"] = inferred_topic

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
                    fp_eng = compute_file_fingerprint(b["path"], extra=f"vision_v5_{self.engine}_{active_cat}")
                    fp_any = compute_file_fingerprint(b["path"], extra=f"vision_v5_any_{active_cat}")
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
        if has_gemini_key and not self.api_error_occurred and self.engine != "openai":
            if progress_callback:
                progress_callback("Đạo diễn AI (Google Gemini) đang phân tích chuyên sâu kịch bản A-Roll để chèn B-Roll...", progress=75)
            try:
                matched_placements = self._match_with_gemini_director(sentences, broll_clips, effective_duration_mode, target_dur, min_gap, progress_callback, full_cover=full_cover_active, product_context=product_context)
            except Exception as ex:
                print(f"[Warning] Gemini Director matching failed: {ex}", file=sys.stderr)
                matched_placements = None

        elif self.api_key and not self.api_error_occurred and self.engine in ["openai", "gpt-4o-mini"]:
            if progress_callback:
                progress_callback("OpenAI GPT-4o-mini đang ghép nối ngữ cảnh B-Roll với lời thoại...", progress=75)
            try:
                matched_placements = self._match_with_openai(sentences, broll_clips, effective_duration_mode, target_dur, min_gap, full_cover=full_cover_active, product_context=product_context)
            except Exception as ex:
                print(f"[Warning] OpenAI matching failed: {ex}", file=sys.stderr)
                matched_placements = None

        # DỰ PHÒNG CHUYÊN SÂU: Nếu không có API Key hoặc mạng lỗi, dùng Bộ Đối Soát Ngữ Nghĩa Khoa Học (100% Offline)
        if not matched_placements:
            if progress_callback:
                progress_callback("Bộ Ghép Ngữ Nghĩa Chuyên Sâu đang đối soát chính xác chủ đề lời thoại & B-Roll...", progress=85)
            matched_placements = self._match_with_smart_local(sentences, broll_clips, effective_duration_mode, target_dur, min_gap, density=density, full_cover=full_cover_active)

        if full_cover_active and total_timeline_end > 0.05:
            if progress_callback:
                progress_callback("Đang lấp kín 100% khoảng trống timeline bằng B-Roll (0 khoảng đen)...", progress=95)
            matched_placements = self._fill_timeline_full_coverage(
                matched_placements or [],
                broll_clips,
                total_timeline_end,
                sentences=sentences,
                target_dur=target_dur
            )

        if progress_callback:
            if full_cover_active:
                progress_callback(f"Hoàn tất! Đã phủ Full 100% B-Roll ({len(matched_placements)} đoạn, {total_timeline_end:.1f}s) cho A-Roll Audio.", progress=100)
            elif duration_mode == "audio_full":
                progress_callback(f"Hoàn tất! A-Roll là Video nên đã chèn {len(matched_placements)} đoạn B-Roll thích ứng theo lời thoại.", progress=100)
            elif effective_duration_mode == "adaptive":
                progress_callback(f"Hoàn tất! Đã chèn {len(matched_placements)} đoạn B-Roll thích ứng linh hoạt theo câu nói vào timeline.", progress=100)
            else:
                progress_callback(f"Hoàn tất! Đã chèn {len(matched_placements)} đoạn B-Roll phù hợp (thời lượng {target_dur:.1f}s) vào timeline.", progress=100)

        return matched_placements

    def _match_with_gemini_director(self, sentences, broll_clips, duration_mode, target_dur, min_gap, progress_callback=None, full_cover=False, product_context=None):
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
                "tags": b.get("tags", []),
                "description": b.get("description", b["name"]),
                "duration": round(float(b.get("duration", 8.0)), 2)
            }
            for i, b in enumerate(broll_clips)
        ]

        ctx_line = self._build_vision_prompt_context(product_context)
        if full_cover:
            pace_max = max(4.5, round(float(target_dur or 5.0), 1))
            DIRECTOR_SYSTEM_PROMPT = (
                "Bạn là Đạo diễn Dựng phim chuyên nghiệp cho podcast / voiceover (A-Roll CHỈ CÓ ÂM THANH, KHÔNG CÓ HÌNH NGƯỜI NÓI).\n"
                + ctx_line +
                "Nhiệm vụ: Phủ B-Roll LIÊN TỤC 100% từ giây 0.0 đến hết bài (bao gồm cả Intro và Outro, min_gap = 0s, KHÔNG ĐỂ KHOẢNG ĐEN).\n\n"
                "QUY TẮC BẮT BUỘC:\n"
                "1. KHỚP NỘI DUNG (NÓI GÌ - CHÈN ĐÓ): đối chiếu trực tiếp `topic`, `description` & `tags` của từng B-Roll với từng câu nói.\n"
                "2. PHỦ KÍN 100% KHÔNG KHOẢNG TRỐNG:\n"
                "   - KHÔNG chừa khoảng trống Intro/Outro/giữa câu (`min_gap = 0`), các B-Roll nối đuôi nhau liên tục (Hard Cut).\n"
                f"   - Nhịp chuyển cảnh mỗi B-Roll 'duration': khoảng 2.5s - {pace_max}s, không vượt quá file duration.\n"
                "   - TUYỆT ĐỐI không lặp cùng 1 broll_id 2 lần liên tiếp (nếu có >= 2 clip).\n\n"
                "YÊU CẦU: Trả về DUY NHẤT một chuỗi JSON hợp lệ theo định dạng:\n"
                '{\n  "placements": [\n    {\n      "broll_id": 0,\n      "start": 0.0,\n      "duration": 4.5,\n      "reason": "Khớp lời thoại mô tả trực tiếp cảnh quay"\n    }\n  ]\n}'
            )
        else:
            DIRECTOR_SYSTEM_PROMPT = (
                "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp (chuẩn nhịp cắt thực chiến: ~55-60% A-Roll, ~35-40% B-Roll, 100% Hard Cut).\n"
                + ctx_line +
                "Nhiệm vụ: Đọc kỹ kịch bản lời thoại A-Roll và kho B-Roll đã phân tích thị giác để đặt B-Roll CHÍNH XÁC theo ý nghĩa & nhịp dựng.\n\n"
                "QUY TẮC DỰNG PHIM BẮT BUỘC:\n"
                "1. KHỚP NỘI DUNG 100% (NÓI GÌ - CHÈN ĐÓ) CHO MỌI CHỦ ĐỀ & MỌI SẢN PHẨM:\n"
                "   - Đối chiếu trực tiếp `topic`, `description` & `tags` của từng B-Roll với nội dung câu nói (đồng hồ thông minh, tai nghe/loa, laptop/PC, máy ảnh/drone, gia dụng, xe, điện thoại, hay đời sống/du lịch...).\n\n"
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
            return self._build_placements(all_raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=sentences, full_cover=full_cover)

        return None

    def _match_with_openai(self, sentences, broll_clips, duration_mode, target_dur, min_gap, full_cover=False, product_context=None):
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
                "topic": b.get("primary_topic", "chi_tiet"),
                "tags": b.get("tags", []),
                "description": b.get("description", b["name"]),
                "duration": round(b.get("duration", 10.0), 2)
            }
            for i, b in enumerate(broll_clips)
        ]

        ctx_line = self._build_vision_prompt_context(product_context)

        if full_cover:
            pace_max = max(4.5, round(float(target_dur or 5.0), 1))
            rules = (
                "QUY TẮC DỰNG PHIM (CHẾ ĐỘ PHỦ FULL 100% CHO A-ROLL AUDIO):\n"
                "1. A-Roll CHỈ CÓ ÂM THANH — phủ B-Roll liên tục từ 0.0s đến hết (cả Intro và Outro, min_gap = 0s, không có khoảng đen).\n"
                f"2. Độ dài mỗi B-Roll khoảng 2.5s - {pace_max}s (không vượt quá độ dài file B-Roll).\n"
                "3. Khớp chủ đề mô tả & tags với câu nói; không lặp 1 broll_id 2 lần liên tiếp."
            )
            pass_through_note = ""
        elif duration_mode == "adaptive":
            rules = (
                "QUY TẮC DỰNG PHIM (CHẾ ĐỘ TỰ ĐỘNG THEO LỜI THOẠI - ADAPTIVE):\n"
                "1. B-Roll bắt đầu chính xác khi người nói bắt đầu nhắc tới chủ đề đó (start).\n"
                "2. Độ dài (duration) LINH HOẠT KHỚP ĐÚNG ĐỘ DÀI CÂU NÓI hoặc đoạn nhắc tới chi tiết đó (tối thiểu 2.5s, tối đa bằng độ dài file B-Roll hoặc 10s).\n"
                "3. TUYỆT ĐỐI không chèn sai chủ đề.\n"
                "4. Không chèn đè lên nhau."
            )
            pass_through_note = "BẢO VỆ PASS-THROUGH: Không chèn đè lên Intro đầu (~7s) hay Outro/CTA (~10s cuối) hoặc lúc live-demo chỉ tay trực tiếp. Không lặp 1 broll_id 2 lần liên tiếp.\n\n"
        else:
            rules = (
                f"QUY TẮC DỰNG PHIM:\n"
                f"1. Mỗi đoạn B-Roll kéo dài {target_dur} giây.\n"
                f"2. Khoảng cách tối thiểu giữa 2 lần chèn là {min_gap} giây.\n"
                f"3. TUYỆT ĐỐI không chèn sai chủ đề."
            )
            pass_through_note = "BẢO VỆ PASS-THROUGH: Không chèn đè lên Intro đầu (~7s) hay Outro/CTA (~10s cuối) hoặc lúc live-demo chỉ tay trực tiếp. Không lặp 1 broll_id 2 lần liên tiếp.\n\n"

        prompt = (
            "Bạn là Đạo diễn Dựng phim đa lĩnh vực chuyên nghiệp. Hãy đọc kỹ từng đoạn kịch bản A-Roll và kho B-Roll đã gắn nhãn.\n"
            + ctx_line
            + rules + "\n"
            + pass_through_note +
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
            return self._build_placements(all_raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=sentences, full_cover=full_cover)

        return None

    def _build_placements(self, raw_placements, broll_clips, duration_mode, target_dur, min_gap, sentences=None, full_cover=False):
        """Xây dựng và chuẩn hóa danh sách B-roll chèn vào timeline kèm broll_start chống lặp & vùng bảo vệ."""
        results = []
        if full_cover:
            actual_min_gap = 0.0
            last_end = 0.0
            intro_zone, outro_zone = (0.0, 0.0), (1e9, 1e9)
        else:
            actual_min_gap = 2.8 if duration_mode == "adaptive" else max(0.5, float(min_gap or 2.8))
            last_end = -actual_min_gap
            intro_zone, outro_zone = _compute_protected_zones(sentences or [])

        last_broll_path = None
        used_windows_map = {}

        raw_placements.sort(key=lambda x: float(x.get("start", 0)))

        for p in raw_placements:
            b_idx = p.get("broll_id")
            if b_idx is not None and 0 <= b_idx < len(broll_clips):
                b_clip = broll_clips[b_idx]
                p_start = float(p.get("start", 0))
                if not full_cover and (p_start < intro_zone[1] or p_start >= outro_zone[0]):
                    continue

                if sentences:
                    # Bám mốc câu nói chứa hoặc gần nhất (trong vòng 0.6s) và kiểm tra live-demo/CTA
                    matching_s = min(sentences, key=lambda s: abs(float(s["start"]) - p_start))
                    if abs(float(matching_s["start"]) - p_start) <= 0.6:
                        if not full_cover and _is_protected_aroll_sentence(matching_s.get("text", "")):
                            continue
                        p_start = float(matching_s["start"])

                if full_cover and p_start < last_end:
                    p_start = last_end

                # Tránh đặt trùng 1 file B-Roll 2 lần liên tiếp nếu còn lựa chọn khác cùng topic
                if b_clip.get("path") == last_broll_path:
                    alt_clip = next(
                        (c for c in broll_clips if c.get("path") != last_broll_path and c.get("primary_topic") == b_clip.get("primary_topic")),
                        None
                    )
                    if alt_clip is None and full_cover and len(broll_clips) >= 2:
                        alt_clip = next((c for c in broll_clips if c.get("path") != last_broll_path), None)
                    if alt_clip is not None:
                        b_clip = alt_clip

                clip_file_dur = float(b_clip.get("duration", 0))

                if full_cover:
                    raw_dur = float(p.get("duration", 0))
                    pace_cap = max(4.0, float(target_dur or 5.0) * 1.4)
                    max_allowed = min(clip_file_dur, pace_cap) if clip_file_dur > 0 else pace_cap
                    min_allowed = min(1.5, clip_file_dur) if clip_file_dur > 0 else 1.5
                    if raw_dur > 0:
                        dur = max(min_allowed, min(raw_dur, max_allowed))
                    else:
                        dur = max(min_allowed, min(float(target_dur or 5.0), max_allowed))
                elif duration_mode == "adaptive":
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
                if not full_cover and outro_zone[0] > p_start and p_start + dur > outro_zone[0]:
                    dur = round(outro_zone[0] - p_start, 2)
                min_keep_dur = 1.5 if full_cover else 2.2
                if dur < min_keep_dur:
                    continue

                p_end = p_start + dur

                if p_start >= last_end + actual_min_gap - 1e-6:
                    b_src_start = _allocate_broll_source_start(b_clip, dur, used_windows_map)
                    results.append({
                        "id": f"broll-{len(results)+1}",
                        "path": b_clip["path"],
                        "name": b_clip["name"],
                        "thumbnail": b_clip.get("thumbnail", ""),
                        "width": int(b_clip.get("width") or 0),
                        "height": int(b_clip.get("height") or 0),
                        "start": round(p_start, 2),
                        "end": round(p_end, 2),
                        "broll_start": b_src_start,
                        "duration": round(dur, 2),
                        "file_duration": round(clip_file_dur, 3) if clip_file_dur > 0 else round(dur, 3),
                        "reason": p.get("reason", "Khớp ngữ cảnh AI"),
                        "muted": True
                    })
                    last_end = p_end
                    last_broll_path = b_clip["path"]

        return results

    def _match_with_smart_local(self, sentences, broll_clips, duration_mode="adaptive", target_dur=4.5, min_gap=2.8, density="standard", full_cover=False):
        """
        Bộ Đối Soát Ngữ Nghĩa Chuyên Sâu theo nhịp dựng Đức Biết Tech (100% Offline):
        - Bảo vệ Intro Hook & Outro CTA Pass-Through + câu Live-Demo thực tế (tắt khi full_cover=True cho Audio).
        - Phân loại câu nói A-Roll theo 8 chủ đề phần cứng công nghệ + đa lĩnh vực + recap nhanh cuối bài.
        - Tự động tránh lặp clip liên tiếp và dịch broll_start (SOURCE IN) sang phần chưa dùng.
        """
        results = []
        if full_cover:
            actual_min_gap = 0.0
            last_end = 0.0
        else:
            actual_min_gap = 2.8 if duration_mode == "adaptive" else max(0.5, float(min_gap or 2.8))
            last_end = -actual_min_gap
        last_broll_path = None
        used_windows_map = {}

        if not sentences or not broll_clips:
            return []

        intro_zone, outro_zone = ((0.0, 0.0), (1e9, 1e9)) if full_cover else _compute_protected_zones(sentences)
        TOPIC_GROUPS = _BROLL_TOPIC_GROUPS

        broll_meta = []
        for idx, b in enumerate(broll_clips):
            tags = set([t.lower().strip() for t in b.get("tags", []) if len(t.strip()) > 1])
            desc = b.get("description", "").lower()
            name = (b.get("name") or os.path.basename(b.get("path", ""))).lower()
            topic = b.get("primary_topic", "chi_tiet")
            sec_topics = [str(st).strip() for st in (b.get("secondary_topics") or []) if st]
            full_text = f"{name} {desc} {topic} " + " ".join(tags)
            broll_meta.append({
                "idx": idx,
                "clip": b,
                "topic": topic,
                "sec_topics": sec_topics,
                "full_text": full_text,
                "tags": tags
            })

        _TAG_STOPWORDS = {
            "cận", "cảnh", "chi", "tiết", "hình", "ảnh", "video", "quay", "thực", "tế",
            "những", "đang", "trong", "trên", "của", "với", "cho", "một", "rất", "này",
            "sản", "phẩm", "bên", "ngoài", "hiển", "thị", "trải", "nghiệm"
        }

        # 1. Chấm điểm và phân loại từng câu A-Roll (bỏ qua vùng Intro/Outro Pass-through & câu CTA/Live-Demo)
        scored_sentences = []
        for s_idx, s in enumerate(sentences):
            s_start = float(s.get("start", 0))
            if not full_cover:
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

        TOPIC_NAMES_VI = _BROLL_TOPIC_NAMES_VI

        # 3. Khớp chính xác B-Roll theo primary_topic hoặc tag trực tiếp, tránh lặp liên tiếp & phân bổ broll_start
        for block in topic_blocks:
            b_st = float(block["start"])
            if b_st < last_end + actual_min_gap:
                if full_cover and float(block["end"]) - last_end >= 1.5:
                    b_st = last_end
                else:
                    continue

            topic_id = block["topic"]
            cues = block["cues"]
            direct_idxs = [s.get("direct_clip_idx") for s in block.get("sentences", []) if s.get("direct_clip_idx") is not None]

            matching_clips = [bm for bm in broll_meta if bm["topic"] == topic_id]
            if not matching_clips:
                matching_clips = [bm for bm in broll_meta if topic_id in bm.get("sec_topics", [])]
            if not matching_clips and direct_idxs:
                matching_clips = [bm for bm in broll_meta if bm["idx"] in direct_idxs]
            if not matching_clips:
                rel_topics = _RELATED_TOPICS.get(topic_id, [])
                if rel_topics:
                    matching_clips = [bm for bm in broll_meta if bm["topic"] in rel_topics or any(rt in bm.get("sec_topics", []) for rt in rel_topics)]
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

            if full_cover:
                spoken_dur = max(0.0, float(block["end"]) - b_st)
                pace_cap = min(max(4.0, float(target_dur or 5.0) * 1.4), 9.0)
                max_cap = min(clip_dur, pace_cap) if clip_dur > 0 else pace_cap
                min_cap = min(1.5, clip_dur) if clip_dur > 0 else 1.5
                dur = max(min_cap, min(spoken_dur + 0.4, max_cap))
            elif duration_mode == "adaptive":
                spoken_dur = block["end"] - block["start"]
                max_cap = 5.5 if block.get("is_recap") else 7.5
                dur = max(3.2, min(spoken_dur + 0.4, clip_dur if clip_dur > 0 else max_cap, max_cap))
            else:
                dur = target_dur
                if clip_dur > 0 and clip_dur < target_dur:
                    dur = clip_dur

            if not full_cover and outro_zone[0] > b_st and b_st + dur > outro_zone[0]:
                dur = round(outro_zone[0] - b_st, 2)
            min_keep_dur = 1.5 if full_cover else 2.2
            if dur < min_keep_dur:
                continue

            p_start = b_st
            p_end = p_start + dur
            b_src_start = _allocate_broll_source_start(b_clip, dur, used_windows_map)

            topic_vi = TOPIC_NAMES_VI.get(topic_id, "Ngữ Cảnh")
            cue_str = cues[0] if cues else ""
            reason_msg = f"Khớp {topic_vi}: '{cue_str}'"
            if duration_mode == "adaptive" or full_cover:
                reason_msg += f" (Hard Cut {dur:.1f}s)"

            results.append({
                "id": f"broll-{len(results)+1}",
                "path": b_clip["path"],
                "name": b_clip.get("name") or os.path.basename(b_clip["path"]),
                "thumbnail": b_clip.get("thumbnail", ""),
                "width": int(b_clip.get("width") or 0),
                "height": int(b_clip.get("height") or 0),
                "start": round(p_start, 2),
                "end": round(p_end, 2),
                "broll_start": b_src_start,
                "duration": round(dur, 2),
                "file_duration": round(clip_dur, 3) if clip_dur > 0 else round(dur, 3),
                "reason": reason_msg,
                "muted": True
            })
            used_broll_indices.add(best_b_idx)
            last_end = p_end
            last_broll_path = b_clip["path"]

        results.sort(key=lambda x: x["start"])
        return results

    def _fill_timeline_full_coverage(self, anchors, broll_clips, total_duration, sentences=None, target_dur=5.0):
        """
        Lấp kín 100% timeline [0.0, total_duration] cho chế độ A-Roll Audio (0 khoảng đen).
        Giữ lại các đoạn B-Roll neo (anchors) khớp lời thoại, xử lý chồng lấn, lấp đầy mọi khoảng trống
        bằng các clip hợp ngữ cảnh / luân phiên đều và hàn kín ranh giới không sai số.
        """
        if not broll_clips or total_duration <= 0.05:
            return []

        total_duration = round(float(total_duration), 3)
        pace = max(2.0, min(12.0, float(target_dur or 5.0)))
        sentences = sentences or []

        clip_info = []
        clip_by_path = {}
        for idx, b in enumerate(broll_clips):
            b_path = b.get("path", "")
            if not b_path:
                continue
            file_dur = float(b.get("duration") or 0.0)
            if file_dur <= 0.2:
                file_dur = 5.0
            tags = {t.lower().strip() for t in (b.get("tags") or []) if len(str(t).strip()) > 1}
            desc = (b.get("description") or "").lower()
            name = (b.get("name") or os.path.basename(b_path)).lower()
            topic = b.get("primary_topic") or "chi_tiet"
            full_text = f"{name} {desc} {topic} " + " ".join(tags)
            info = {
                "idx": idx,
                "clip": b,
                "path": b_path,
                "name": b.get("name") or os.path.basename(b_path),
                "thumbnail": b.get("thumbnail", ""),
                "width": int(b.get("width") or 0),
                "height": int(b.get("height") or 0),
                "file_dur": file_dur,
                "tags": tags,
                "desc": desc,
                "topic": topic,
                "sec_topics": [str(st).strip() for st in (b.get("secondary_topics") or []) if st],
                "full_text": full_text,
            }
            clip_info.append(info)
            clip_by_path.setdefault(b_path, info)

        if not clip_info:
            return []

        # 1. Chuẩn hóa & chống chồng lấn cho các đoạn neo (anchors)
        norm_anchors = []
        used_windows_map = {}
        usage_counts = {ci["path"]: 0 for ci in clip_info}
        prev_end = 0.0
        min_anchor_dur = 0.8 if total_duration >= 1.2 else 0.1

        for raw_a in sorted(anchors or [], key=lambda x: float(x.get("start", 0.0))):
            b_path = raw_a.get("path", "")
            ci = clip_by_path.get(b_path)
            if ci is None:
                continue
            s = max(0.0, min(total_duration, float(raw_a.get("start", 0.0))))
            e = max(0.0, min(total_duration, float(raw_a.get("end", s))))
            if s < prev_end:
                s = prev_end
            if e - s < min_anchor_dur:
                continue
            file_dur = ci["file_dur"]
            if e - s > file_dur:
                e = min(total_duration, s + file_dur)
            dur = e - s
            if dur < min_anchor_dur:
                continue
            b_src = float(raw_a.get("broll_start", 0.0) or 0.0)
            b_src = max(0.0, min(b_src, max(0.0, file_dur - dur)))
            used_windows_map.setdefault(b_path, []).append((b_src, b_src + dur))
            usage_counts[b_path] = usage_counts.get(b_path, 0) + 1
            norm_anchors.append({
                "path": b_path,
                "name": raw_a.get("name") or ci["name"],
                "thumbnail": raw_a.get("thumbnail") or ci["thumbnail"],
                "width": ci["width"],
                "height": ci["height"],
                "start": s,
                "end": e,
                "broll_start": b_src,
                "duration": dur,
                "file_duration": file_dur,
                "reason": raw_a.get("reason") or "Khớp ngữ cảnh AI",
                "muted": True,
                "full_cover": True,
            })
            prev_end = e

        def _score_and_pick_clip(win_start, win_end, prev_path, next_path, rem_len):
            local_texts = []
            for s in sentences:
                ss, se = float(s.get("start", 0.0)), float(s.get("end", 0.0))
                if se >= win_start and ss <= win_end:
                    local_texts.append((s.get("text") or "").lower())
            if not local_texts and sentences:
                nearest = min(sentences, key=lambda s: min(abs(float(s.get("start", 0.0)) - win_start), abs(float(s.get("end", 0.0)) - win_start)))
                if min(abs(float(nearest.get("start", 0.0)) - win_start), abs(float(nearest.get("end", 0.0)) - win_start)) <= 4.0:
                    local_texts.append((nearest.get("text") or "").lower())
            ctx_text = " ".join(local_texts).strip()

            ctx_topic = None
            ctx_cue = None
            best_t_w = 0.0
            if ctx_text:
                for topic_id, kws, w in _BROLL_TOPIC_GROUPS:
                    for kw in kws:
                        if kw in ctx_text:
                            sc = w + len(kw) * 0.1
                            if sc > best_t_w:
                                best_t_w = sc
                                ctx_topic = topic_id
                                ctx_cue = kw

            best_ci = clip_info[0]
            best_score = -1e18
            best_reason_meta = None

            for ci in clip_info:
                score = 0.0
                matched_topic = None
                matched_cue = None

                if ctx_topic and ci["topic"] == ctx_topic:
                    score += 12.0
                    matched_topic = ctx_topic
                    matched_cue = ctx_cue
                elif ctx_topic and ctx_topic in ci.get("sec_topics", []):
                    score += 9.0
                    matched_topic = ctx_topic
                    matched_cue = ctx_cue
                elif ctx_topic and (ci["topic"] in _RELATED_TOPICS.get(ctx_topic, [])):
                    score += 7.0
                    matched_topic = ctx_topic
                    matched_cue = ctx_cue
                elif ctx_topic:
                    topic_kws = dict((t[0], t[1]) for t in _BROLL_TOPIC_GROUPS).get(ctx_topic, [])
                    if any(kw in ci["full_text"] for kw in topic_kws):
                        score += 6.0
                        matched_topic = ctx_topic
                        matched_cue = ctx_cue

                if ctx_text:
                    for tag in ci["tags"]:
                        t_clean = re.sub(r"[^a-zA-Z0-9à-ỹÀ-Ỹ\s\-]", "", tag).strip()
                        if len(t_clean) >= 3 and _word_match(t_clean, ctx_text):
                            score += 4.0
                            if not matched_cue:
                                matched_topic = ci["topic"]
                                matched_cue = t_clean
                    for d_tok in re.findall(r"[a-zA-Z0-9à-ỹÀ-Ỹ]{3,}", ci["desc"]):
                        if d_tok not in ("cận", "cảnh", "chi", "tiết", "hình", "ảnh", "sản", "phẩm", "hiển", "thị", "trên", "trong", "với", "màu") and _word_match(d_tok, ctx_text):
                            score += 1.5

                score -= 2.5 * usage_counts.get(ci["path"], 0)

                if len(clip_info) >= 2 and ci["path"] == prev_path:
                    score -= 100.0
                if next_path and rem_len <= pace * 1.4 and ci["path"] == next_path:
                    if len(clip_info) >= 3 or (len(clip_info) >= 2 and next_path != prev_path):
                        score -= 30.0

                if ci["file_dur"] >= min(rem_len, pace):
                    score += 1.0

                if score > best_score:
                    best_score = score
                    best_ci = ci
                    best_reason_meta = (matched_topic, matched_cue)

            return best_ci, best_reason_meta

        def _fill_range(g_start, g_end, prev_path, next_path):
            filled = []
            cur = g_start
            cur_prev = prev_path
            iters = 0
            max_iters = max(64, int((g_end - g_start) / 0.05) + 32)
            while g_end - cur > 0.001 and iters < max_iters:
                iters += 1
                rem = g_end - cur
                ci, r_meta = _score_and_pick_clip(cur, min(g_end, cur + pace), cur_prev, next_path, rem)
                f_dur = ci["file_dur"]

                if rem <= min(f_dur, pace):
                    seg_dur = rem
                elif rem > pace and (rem - pace) < 1.5:
                    if rem <= min(f_dur, pace * 1.35):
                        seg_dur = rem
                    else:
                        seg_dur = min(f_dur, rem / 2.0)
                else:
                    seg_dur = min(rem, pace, f_dur)
                    min_snap = cur + max(2.0, pace * 0.65)
                    max_snap = cur + min(rem, pace * 1.25, f_dur)
                    best_snap = None
                    for s in sentences:
                        s_end = float(s.get("end", 0.0))
                        if min_snap <= s_end <= max_snap:
                            tail = g_end - s_end
                            if tail <= 0.001 or tail >= 1.8:
                                best_snap = s_end
                                break
                    if best_snap is not None:
                        seg_dur = best_snap - cur

                seg_dur = min(rem, max(0.05, seg_dur))
                if rem < 0.05:
                    seg_dur = rem

                if seg_dur >= f_dur - 0.05:
                    b_src = 0.0
                else:
                    b_src = _allocate_broll_source_start(ci["clip"], seg_dur, used_windows_map)
                    b_src = max(0.0, min(b_src, max(0.0, f_dur - seg_dur)))

                if r_meta and r_meta[1]:
                    topic_vi = _BROLL_TOPIC_NAMES_VI.get(r_meta[0], "Ngữ Cảnh")
                    reason_txt = f"Phủ full 100% Audio • Khớp {topic_vi}: '{r_meta[1]}' ({seg_dur:.1f}s)"
                else:
                    reason_txt = f"Phủ full 100% Audio • Tự động lấp khoảng trống ({seg_dur:.1f}s)"

                filled.append({
                    "path": ci["path"],
                    "name": ci["name"],
                    "thumbnail": ci["thumbnail"],
                    "width": ci["width"],
                    "height": ci["height"],
                    "start": cur,
                    "end": cur + seg_dur,
                    "broll_start": b_src,
                    "duration": seg_dur,
                    "file_duration": f_dur,
                    "reason": reason_txt,
                    "muted": True,
                    "full_cover": True,
                })
                cur += seg_dur
                cur_prev = ci["path"]
                usage_counts[ci["path"]] = usage_counts.get(ci["path"], 0) + 1
            return filled

        # 2. Tìm và lấp mọi khoảng trống trước, giữa và sau các neo
        merged = []
        if not norm_anchors:
            merged = _fill_range(0.0, total_duration, None, None)
        else:
            cursor = 0.0
            for idx, anc in enumerate(norm_anchors):
                gap_s = cursor
                gap_e = anc["start"]
                gap_len = gap_e - gap_s
                if gap_len > 0.001:
                    prev_item = merged[-1] if merged else None
                    if gap_len < 1.2:
                        if prev_item is not None and (gap_e - prev_item["start"]) <= prev_item["file_duration"] + 1e-6:
                            prev_item["end"] = gap_e
                            new_dur = prev_item["end"] - prev_item["start"]
                            prev_item["duration"] = new_dur
                            prev_item["broll_start"] = max(0.0, min(prev_item["broll_start"], max(0.0, prev_item["file_duration"] - new_dur)))
                        elif (anc["end"] - gap_s) <= anc["file_duration"] + 1e-6:
                            anc["start"] = gap_s
                            new_dur = anc["end"] - anc["start"]
                            anc["duration"] = new_dur
                            anc["broll_start"] = max(0.0, min(anc["broll_start"], max(0.0, anc["file_duration"] - new_dur)))
                        else:
                            prev_p = prev_item["path"] if prev_item else None
                            merged.extend(_fill_range(gap_s, gap_e, prev_p, anc["path"]))
                    else:
                        prev_p = prev_item["path"] if prev_item else None
                        merged.extend(_fill_range(gap_s, gap_e, prev_p, anc["path"]))

                merged.append(anc)
                cursor = anc["end"]

            if total_duration - cursor > 0.001:
                gap_s = cursor
                gap_e = total_duration
                gap_len = gap_e - gap_s
                prev_item = merged[-1] if merged else None
                if gap_len < 1.2 and prev_item is not None and (gap_e - prev_item["start"]) <= prev_item["file_duration"] + 1e-6:
                    prev_item["end"] = gap_e
                    new_dur = prev_item["end"] - prev_item["start"]
                    prev_item["duration"] = new_dur
                    prev_item["broll_start"] = max(0.0, min(prev_item["broll_start"], max(0.0, prev_item["file_duration"] - new_dur)))
                else:
                    prev_p = prev_item["path"] if prev_item else None
                    merged.extend(_fill_range(gap_s, gap_e, prev_p, None))

        # 3. Hàn kín ranh giới tuyệt đối (Seam-Weld Pass)
        merged.sort(key=lambda x: x["start"])
        items = [it for it in merged if (it["end"] - it["start"]) > 0.0005]
        if not items:
            return []

        items[0]["start"] = 0.0
        for k in range(len(items) - 1):
            mid = round(items[k]["end"], 3)
            if mid <= items[k]["start"]:
                mid = round(min(total_duration, items[k]["start"] + 0.05), 3)
            items[k]["end"] = mid
            items[k + 1]["start"] = mid

        items = [it for it in items if it["start"] < total_duration - 0.0005 and (it["end"] - it["start"]) > 0.0005]
        if not items:
            return []

        target_end = round(total_duration, 3)
        last_item = items[-1]
        if last_item["end"] < target_end - 0.0005:
            if (target_end - last_item["start"]) <= last_item["file_duration"] + 1e-6:
                last_item["end"] = target_end
            else:
                items.extend(_fill_range(last_item["end"], target_end, last_item["path"], None))
        elif last_item["end"] > target_end:
            last_item["end"] = target_end

        # Kiểm tra lại ranh giới sau bước hàn cuối
        cleaned = []
        for it in items:
            if it["start"] >= target_end - 0.0005:
                continue
            s_r = round(max(0.0, it["start"]), 3)
            e_r = round(min(target_end, it["end"]), 3)
            if cleaned:
                s_r = cleaned[-1]["end"]
            if e_r - s_r <= 0.0005:
                continue
            dur_r = round(e_r - s_r, 3)
            f_dur = float(it["file_duration"])
            b_src = round(max(0.0, min(float(it.get("broll_start", 0.0) or 0.0), max(0.0, f_dur - dur_r))), 3)
            it_ci = clip_by_path.get(it["path"])
            cleaned.append({
                "id": f"broll-{len(cleaned)+1}",
                "path": it["path"],
                "name": it["name"],
                "thumbnail": it.get("thumbnail", ""),
                "width": int(it.get("width") or (it_ci["width"] if it_ci else 0)),
                "height": int(it.get("height") or (it_ci["height"] if it_ci else 0)),
                "start": s_r,
                "end": e_r,
                "broll_start": b_src,
                "duration": dur_r,
                "file_duration": round(f_dur, 3),
                "reason": it.get("reason", "Phủ full 100% Audio"),
                "muted": True,
                "full_cover": True,
            })

        if cleaned:
            cleaned[0]["start"] = 0.0
            cleaned[0]["duration"] = round(cleaned[0]["end"] - cleaned[0]["start"], 3)
            cleaned[-1]["end"] = target_end
            cleaned[-1]["duration"] = round(cleaned[-1]["end"] - cleaned[-1]["start"], 3)
            f_dur_last = float(cleaned[-1]["file_duration"])
            cleaned[-1]["broll_start"] = round(
                max(0.0, min(cleaned[-1]["broll_start"], max(0.0, f_dur_last - cleaned[-1]["duration"]))),
                3
            )

        return cleaned
