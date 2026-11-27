import os
import re

def hex_to_ass_color(hex_str, alpha='00'):
    """Chuyển đổi màu Hex (#RRGGBB) sang định dạng màu ASS (&HAABBGGRR)."""
    if not hex_str:
        return "&H00FFFFFF"
    clean_hex = hex_str.replace('#', '').strip()
    if len(clean_hex) == 3:
        clean_hex = "".join([c * 2 for c in clean_hex])
    if len(clean_hex) != 6:
        return "&H00FFFFFF"
    r = clean_hex[0:2]
    g = clean_hex[2:4]
    b = clean_hex[4:6]
    return f"&H{alpha.upper()}{b.upper()}{g.upper()}{r.upper()}"

def format_ass_timestamp(seconds):
    """Định dạng thời gian cho ASS: H:MM:SS.cs (cs là centisecond - 1/100s)."""
    if seconds is None or seconds < 0:
        seconds = 0
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    cs = int(round((seconds % 1) * 100))
    if cs >= 100:
        cs = 99
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"

def generate_subtitle_lines(words, keep_segments=None, max_words_per_line=5, pause_threshold=0.4, is_uppercase=False):
    """
    Tính toán danh sách các dòng phụ đề dựa trên từ Whisper và khớp với timeline
    của video sau khi đã cắt ghép.
    """
    if not words:
        return []

    valid_words = []

    if keep_segments:
        accumulated_time = 0.0
        seg_offset_map = []
        for seg in keep_segments:
            seg_offset_map.append({
                "start": seg["start"],
                "end": seg["end"],
                "offset": accumulated_time
            })
            accumulated_time += (seg["end"] - seg["start"])

        for w in words:
            if w.get("keep") is False:
                continue

            w_start = w["start"]
            w_end = w["end"]

            # Tìm seg chứa từ này
            seg = next((s for s in seg_offset_map if s["start"] - 0.05 <= w_start <= s["end"] + 0.05), None)
            if seg:
                spliced_start = seg["offset"] + max(0.0, w_start - seg["start"])
                spliced_end = seg["offset"] + min(seg["end"] - seg["start"], w_end - seg["start"])
                if spliced_end > spliced_start:
                    raw_w = str(w.get("word", "")).strip()
                    if raw_w:
                        valid_words.append({
                            "word": raw_w.upper() if is_uppercase else raw_w,
                            "start": spliced_start,
                            "end": spliced_end
                        })
    else:
        for w in words:
            if w.get("word") and str(w.get("word")).strip():
                raw_w = str(w.get("word", "")).strip()
                if raw_w:
                    valid_words.append({
                        "word": raw_w.upper() if is_uppercase else raw_w,
                        "start": w["start"],
                        "end": w["end"]
                    })

    if not valid_words:
        return []

    lines = []
    current_line_words = []

    for w in valid_words:
        if not current_line_words:
            current_line_words.append(w)
        else:
            prev_w = current_line_words[-1]
            gap = w["start"] - prev_w["end"]
            prev_ends_punc = bool(re.search(r'[.?!;]$', prev_w["word"].strip()))

            if len(current_line_words) >= max_words_per_line or gap > pause_threshold or prev_ends_punc:
                lines.append({
                    "index": len(lines) + 1,
                    "start": current_line_words[0]["start"],
                    "end": current_line_words[-1]["end"],
                    "text": re.sub(r'\s+', ' ', " ".join([str(item["word"]).strip() for item in current_line_words if str(item.get("word", "")).strip()])).strip(),
                    "words": list(current_line_words)
                })
                current_line_words = [w]
            else:
                current_line_words.append(w)

    if current_line_words:
        lines.append({
            "index": len(lines) + 1,
            "start": current_line_words[0]["start"],
            "end": current_line_words[-1]["end"],
            "text": re.sub(r'\s+', ' ', " ".join([str(item["word"]).strip() for item in current_line_words if str(item.get("word", "")).strip()])).strip(),
            "words": list(current_line_words)
        })

    return lines

def create_ass_subtitle_file(words, keep_segments, subtitle_settings, output_ass_path, video_width=1920, video_height=1080):
    """Tạo file kịch bản phụ đề ASS phục vụ chèn trực tiếp bằng FFmpeg."""
    max_words = subtitle_settings.get("max_words_per_line", 5)
    is_uppercase = subtitle_settings.get("uppercase", False)

    lines = generate_subtitle_lines(words, keep_segments, max_words_per_line=max_words, is_uppercase=is_uppercase)

    font_name = subtitle_settings.get("font_family", "Arial")
    font_size = subtitle_settings.get("font_size", 32)
    primary_color = hex_to_ass_color(subtitle_settings.get("text_color", "#FFFFFF"), "00")
    outline_color = hex_to_ass_color(subtitle_settings.get("outline_color", "#000000"), "00")
    shadow_color = hex_to_ass_color(subtitle_settings.get("shadow_color", "#000000"), "80")

    bold_val = 1 if subtitle_settings.get("bold", True) else 0
    italic_val = 1 if subtitle_settings.get("italic", False) else 0
    outline_width = subtitle_settings.get("outline_width", 2)
    shadow_dist = subtitle_settings.get("shadow_distance", 2)

    position = subtitle_settings.get("position", "bottom")
    alignment_val = 2
    if position == "center":
        alignment_val = 5
    elif position == "top":
        alignment_val = 8

    margin_v = subtitle_settings.get("margin_v", 30)

    # Scale parameters based on video height (Preview UI uses 720p as baseline scale K = video_height/720)
    scale_y = video_height / 720.0
    ass_font_size = max(14, int(round(font_size * scale_y)))
    ass_outline = max(0, int(round(outline_width * scale_y)))
    ass_shadow = max(0, int(round(shadow_dist * scale_y)))

    # Precise margin vertical calculation matching preview UI position
    is_vertical = video_height > video_width
    if margin_v == 30:
        v_ratio = 0.20 if is_vertical else 0.09
    else:
        v_ratio = (margin_v / 100.0) if margin_v <= 60 else 0.20
    scaled_margin_v = max(30, int(round(video_height * v_ratio)))

    # Margin horizontal to trigger word-wrap matching the preview's box_width
    box_width = subtitle_settings.get("box_width", 92)
    effective_box_width = max(30, box_width - 2)
    margin_h = int(video_width * (100 - effective_box_width) / 2 / 100)

    # Background card configuration
    show_bg = subtitle_settings.get("show_background", False)
    bg_color_hex = subtitle_settings.get("background_color", "#000000")
    bg_opacity = subtitle_settings.get("background_opacity", 60)
    bg_radius_setting = subtitle_settings.get("background_radius", 12)

    alpha_int = int(round((1.0 - (bg_opacity / 100.0)) * 255))
    alpha_hex = f"{max(0, min(255, alpha_int)):02X}"
    bg_ass_color = hex_to_ass_color(bg_color_hex, alpha=alpha_hex)
    bg_border_color = "&HD8FFFFFF"

    # Karaoke Glow / Highlight configuration
    enable_highlight = subtitle_settings.get("enable_highlight", True)
    hl_color_hex = subtitle_settings.get("highlight_color", "#FCD34D")
    hl_clean = hl_color_hex.replace('#', '').strip()
    if len(hl_clean) == 3:
        hl_clean = "".join([c * 2 for c in hl_clean])
    if len(hl_clean) != 6:
        hl_clean = "FCD34D"
    hl_r, hl_g, hl_b = hl_clean[0:2], hl_clean[2:4], hl_clean[4:6]
    hl_bgr = f"{hl_b.upper()}{hl_g.upper()}{hl_r.upper()}"

    prim_clean = subtitle_settings.get("text_color", "#FFFFFF").replace('#', '').strip()
    if len(prim_clean) == 3:
        prim_clean = "".join([c * 2 for c in prim_clean])
    if len(prim_clean) != 6:
        prim_clean = "FFFFFF"
    prim_r, prim_g, prim_b = prim_clean[0:2], prim_clean[2:4], prim_clean[4:6]
    prim_bgr = f"{prim_b.upper()}{prim_g.upper()}{prim_r.upper()}"

    box_w = int(video_width * box_width / 100.0)
    box_x = int((video_width - box_w) / 2)
    padding_y = int(round(12 * scale_y))
    r = int(round(bg_radius_setting * scale_y))
    k = int(round(r * 0.5523))

    def make_box_vector(n_lines):
        line_h = int(ass_font_size * 1.25)
        total_text_h = line_h * n_lines
        y2 = video_height - scaled_margin_v + int(padding_y * 0.4)
        y1 = video_height - scaled_margin_v - total_text_h - int(padding_y * 0.6)
        x1 = box_x
        x2 = box_x + box_w
        return (
            f"m {x1 + r} {y1} "
            f"l {x2 - r} {y1} "
            f"b {x2 - r + k} {y1} {x2} {y1 + r - k} {x2} {y1 + r} "
            f"l {x2} {y2 - r} "
            f"b {x2} {y2 - r + k} {x2 - r + k} {y2} {x2 - r} {y2} "
            f"l {x1 + r} {y2} "
            f"b {x1 + r - k} {y2} {x1} {y2 - r + k} {x1} {y2 - r} "
            f"l {x1} {y1 + r} "
            f"b {x1} {y1 + r - k} {x1 + r - k} {y1} {x1 + r} {y1}"
        )

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {video_width}
PlayResY: {video_height}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{ass_font_size},{primary_color},&H000000FF,{outline_color},{shadow_color},{bold_val},{italic_val},0,0,100,100,0,0,1,{ass_outline},{ass_shadow},{alignment_val},{margin_h},{margin_h},{scaled_margin_v},1
Style: BgBox,Arial,10,{bg_ass_color},{bg_ass_color},{bg_border_color},&H00000000,0,0,0,0,100,100,0,0,1,1,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    dialogue_lines = []
    for line in lines:
        l_start = line["start"]
        l_end = line["end"]
        line_words = line.get("words", [])
        raw_text = line["text"]
        safe_text = raw_text.replace("{", "").replace("}", "")
        safe_text = safe_text.replace("\r\n", r"\N").replace("\n", r"\N")

        # 1. Background Box
        if show_bg:
            chars_per_line = max(14, int((video_width - 2 * margin_h) / (ass_font_size * 0.46)))
            manual_breaks = safe_text.count(r"\N")
            if manual_breaks > 0:
                n_lines = 1 + manual_breaks
            else:
                words_in_line = safe_text.split()
                lines_count = 1
                cur_len = 0
                for w_item in words_in_line:
                    w_len = len(w_item) + 1
                    if cur_len + w_len > chars_per_line:
                        lines_count += 1
                        cur_len = w_len
                    else:
                        cur_len += w_len
                n_lines = max(1, min(lines_count, 3))

            path_vec = make_box_vector(n_lines)
            s_str = format_ass_timestamp(l_start)
            e_str = format_ass_timestamp(l_end)
            dialogue_lines.append(f"Dialogue: 0,{s_str},{e_str},BgBox,,0,0,0,,{{\\p1}}{path_vec}{{\\p0}}")

        # 2. Text with Karaoke Highlight
        if enable_highlight and line_words:
            n_w = len(line_words)
            if line_words[0]["start"] > l_start + 0.05:
                s_str = format_ass_timestamp(l_start)
                e_str = format_ass_timestamp(line_words[0]["start"])
                dialogue_lines.append(f"Dialogue: 1,{s_str},{e_str},Default,,0,0,0,,{safe_text}")

            for idx, cur_w in enumerate(line_words):
                t_from = cur_w["start"] if idx == 0 else line_words[idx - 1]["end"]
                t_to = line_words[idx + 1]["start"] if idx < n_w - 1 else l_end
                if t_to <= t_from:
                    t_to = t_from + 0.1

                styled_parts = []
                for jdx, ow in enumerate(line_words):
                    w_word = str(ow.get("word", "")).replace("{", "").replace("}", "")
                    if jdx == idx:
                        styled_parts.append(f"{{\\c&H{hl_bgr}&}}{w_word}{{\\c&H{prim_bgr}&}}")
                    else:
                        styled_parts.append(w_word)

                styled_line_text = " ".join(styled_parts)
                s_str = format_ass_timestamp(t_from)
                e_str = format_ass_timestamp(t_to)
                dialogue_lines.append(f"Dialogue: 1,{s_str},{e_str},Default,,0,0,0,,{styled_line_text}")
        else:
            s_str = format_ass_timestamp(l_start)
            e_str = format_ass_timestamp(l_end)
            dialogue_lines.append(f"Dialogue: 1,{s_str},{e_str},Default,,0,0,0,,{safe_text}")

    full_ass_content = header + "\n".join(dialogue_lines) + "\n"

    with open(output_ass_path, "w", encoding="utf-8") as f:
        f.write(full_ass_content)

    return output_ass_path
