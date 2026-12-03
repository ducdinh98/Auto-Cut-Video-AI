# -*- coding: utf-8 -*-
import os
import hashlib
import tempfile


def get_autocut_cache_dir(subdir=""):
    """
    Trả về thư mục bộ nhớ đệm tập trung cho Auto Cut Video AI.
    Ưu tiên AUTOCUT_CACHE_DIR -> XDG_CACHE_HOME/autocut -> D:\\cache\\autocut (nếu thư mục D:\\cache đã tồn tại)
    -> %LOCALAPPDATA%\\AutoCutVideoAI\\cache -> tempfile.
    """
    env_cache = os.environ.get("AUTOCUT_CACHE_DIR", "").strip()
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()

    candidates = []
    if env_cache:
        candidates.append(env_cache)
    if xdg_cache:
        candidates.append(os.path.join(xdg_cache, "autocut"))
    if os.path.isdir(r"D:\cache"):
        candidates.append(os.path.join(r"D:\cache", "autocut"))
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "AutoCutVideoAI", "cache"))
    candidates.append(os.path.join(tempfile.gettempdir(), "autocut_cache"))

    for base_dir in candidates:
        target_dir = os.path.join(base_dir, subdir) if subdir else base_dir
        try:
            os.makedirs(target_dir, exist_ok=True)
            return os.path.abspath(target_dir)
        except Exception:
            continue

    fallback = os.path.join(tempfile.gettempdir(), "autocut_cache", subdir) if subdir else os.path.join(tempfile.gettempdir(), "autocut_cache")
    os.makedirs(fallback, exist_ok=True)
    return os.path.abspath(fallback)


def compute_file_fingerprint(file_path, extra=""):
    """Tạo mã định danh SHA-256 rút gọn (16 ký tự) dựa trên đường dẫn tuyệt đối, kích thước và mtime_ns."""
    abs_path = os.path.abspath(file_path)
    stat = os.stat(abs_path)
    mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9))
    raw = f"{abs_path}|{stat.st_size}|{mtime_ns}|{extra}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
