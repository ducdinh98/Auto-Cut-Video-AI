# -*- coding: utf-8 -*-
"""
Post-ASR Contextual Proofreader cho Auto Cut Video AI:
Sửa các lỗi nhận diện đồng âm tiếng Anh / thuật ngữ công nghệ khi nói tiếng Việt
mà không làm thay đổi số lượng từ hay mốc thời gian (start/end) của từng token.
"""
import re

HOTWORDS_TECH_VI = (
    "Acer Predator Helios MiniLED OLED AMOLED GeForce RTX Core Ultra "
    "Thunderbolt USB-C USB-A Dual Mode 4K 120Hz 240Hz Full HD DCI-P3 HDR DLSS Wi-Fi 7"
)

_TRAILING_PUNCT_RE = re.compile(r"([.,?!:;…]+)$")


def _norm_tok(w: str) -> str:
    return re.sub(r"[.,/#!$%^&*;:{}=\-_`~()?\"'\[\]…–—]+", "", (w or "").lower().strip())


def _split_punct(word_str: str):
    s = (word_str or "").strip()
    m = _TRAILING_PUNCT_RE.search(s)
    if m:
        return s[:m.start()], m.group(1)
    return s, ""


def _set_token_text(entry: dict, new_core: str):
    _, punct = _split_punct(entry.get("word", ""))
    entry["word"] = f"{new_core}{punct}"


def apply_local_phonetic_fixes(words_list):
    """
    Sửa lỗi chính tả thuật ngữ / tên thương hiệu theo ngữ cảnh cục bộ:
    - Bảo toàn tuyệt đối số lượng phần tử, timestamps (start/end) và dấu câu cuối từ.
    """
    if not words_list:
        return words_list

    fixed = [dict(w) for w in words_list]
    n = len(fixed)
    norms = [_norm_tok(w.get("word", "")) for w in fixed]

    def prev_ctx(idx, radius=3):
        return set(norms[max(0, idx - radius):idx])

    def near_ctx(idx, radius=3):
        return set(norms[max(0, idx - radius):min(n, idx + radius + 1)])

    i = 0
    while i < n:
        tok = norms[i]
        nxt = norms[i + 1] if i + 1 < n else ""
        nxt2 = norms[i + 2] if i + 2 < n else ""
        prv = norms[i - 1] if i > 0 else ""

        # 1. "chơi marketing 2K" -> "chơi max setting 2K" (giữ 1-to-1 để không lệch index word-level)
        if tok == "marketing" and (
            prv in {"chơi", "bật", "chỉnh", "mức", "setting"}
            or nxt in {"2k", "4k", "full", "hd", "ultra", "cao", "fps"}
        ):
            _set_token_text(fixed[i], "max setting")
            i += 1
            continue

        # 2. "Relator" / "Redator" -> "Predator"
        if tok in {"relator", "redator"}:
            _set_token_text(fixed[i], "Predator")
            i += 1
            continue

        # 3. "Millilet" / "mililet" -> "MiniLED", "mini led" -> "Mini LED"
        if tok in {"millilet", "mililet", "minilet"}:
            _set_token_text(fixed[i], "MiniLED")
            i += 1
            continue
        if tok == "mini" and nxt == "led":
            _set_token_text(fixed[i], "Mini")
            _set_token_text(fixed[i + 1], "LED")
            i += 2
            continue

        # 4. "chế độ đùa mod / đùa mode" -> "Dual Mode"
        if tok == "đùa" and nxt in {"mod", "mode"} and ({"chế", "độ", "màn"} & prev_ctx(i, 3)):
            _set_token_text(fixed[i], "Dual")
            _set_token_text(fixed[i + 1], "Mode")
            i += 2
            continue

        # 5. "cổng UBC / UBA" -> "USB-C" / "USB-A"
        if tok in {"ubc", "uba"} and ({"cổng", "cáp", "sạc", "chuẩn", "thunderbolt"} & near_ctx(i, 3)):
            _set_token_text(fixed[i], "USB-C" if tok == "ubc" else "USB-A")
            i += 1
            continue

        # 6. "hông thường" -> "thông thường"
        if tok == "hông" and nxt == "thường":
            _set_token_text(fixed[i], "thông")
            _set_token_text(fixed[i + 1], "thường")
            i += 2
            continue

        # 7. "phở với nhu cầu" -> "phù hợp với" (chỉ khi đứng ngay trước "với")
        if tok == "phở" and nxt == "với" and nxt2 in {"nhu", "anh", "các"}:
            _set_token_text(fixed[i], "phù hợp")
            i += 1
            continue

        # 8. "phím múa tên" -> "mũi tên"
        if tok == "múa" and nxt == "tên" and ({"phím", "wasd", "bàn"} & prev_ctx(i, 4)):
            _set_token_text(fixed[i], "mũi")
            _set_token_text(fixed[i + 1], "tên")
            i += 2
            continue

        # 9. "không có điểm gì để bàn cái" -> "bàn cãi"
        if tok == "bàn" and nxt == "cái" and ({"gì", "để", "tranh", "không"} & prev_ctx(i, 4)):
            _set_token_text(fixed[i], "bàn")
            _set_token_text(fixed[i + 1], "cãi")
            i += 2
            continue

        # 10. "ấm dẫn nhiệt" -> "ống dẫn nhiệt"
        if tok == "ấm" and nxt == "dẫn" and nxt2 == "nhiệt":
            _set_token_text(fixed[i], "ống")
            i += 3
            continue

        # 11. "thiết bị ngoại vị" -> "thiết bị ngoại vi"
        if tok == "ngoại" and nxt == "vị" and ({"thiết", "bị", "kết", "nối"} & prev_ctx(i, 3)):
            _set_token_text(fixed[i + 1], "vi")
            i += 2
            continue

        # 12. "cực kỳ hoàn chính" -> "hoàn chỉnh"
        if tok == "hoàn" and nxt == "chính" and prv in {"kỳ", "rất", "quá", "thật", "sự"}:
            _set_token_text(fixed[i + 1], "chỉnh")
            i += 2
            continue

        # 13. "Helio 18 / Helio 16" -> "Helios"
        if tok == "helio" and nxt in {"18", "16", "14", "neo"}:
            _set_token_text(fixed[i], "Helios")
            i += 1
            continue

        # 14. "...290HX Blood" -> "Plus"
        if tok == "blood" and (prv.endswith("hx") or prv in {"ultra", "pro", "max"}):
            _set_token_text(fixed[i], "Plus")
            i += 1
            continue

        # 15. Chuẩn hóa viết hoa thuật ngữ viết tắt
        ACRONYM_MAP = {
            "rtx": "RTX",
            "dlss": "DLSS",
            "hdr": "HDR",
            "oled": "OLED",
            "amoled": "AMOLED",
            "ips": "IPS",
            "nvenc": "NVENC",
            "fps": "FPS",
            "ssd": "SSD",
            "rgb": "RGB",
        }
        if tok in ACRONYM_MAP:
            core_raw, _ = _split_punct(fixed[i].get("word", ""))
            if core_raw.islower():
                _set_token_text(fixed[i], ACRONYM_MAP[tok])

        i += 1

    return fixed
