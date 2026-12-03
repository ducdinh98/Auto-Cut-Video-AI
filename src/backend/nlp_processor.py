import re
import difflib


# Từ đệm ấp úng thuần túy (luôn cắt nếu bật remove_fillers)
PURE_HESITATION_FILLERS = {
    "ừ", "ờ", "ừm", "ờm", "uh", "um", "ah", "uhm", "ohm", "ơ"
}

# Tiểu từ / từ cảm thán phụ thuộc ngữ cảnh (chỉ cắt khi đứng cô lập giữa khoảng nghỉ hoặc kéo dài)
CONTEXT_DISCOURSE_PARTICLES = {
    "à", "dạ", "vâng", "nhỉ", "nhá", "nè", "yep"
}


def normalize_text(text):
    """Chuẩn hóa text: viết thường, loại bỏ dấu câu, loại bỏ khoảng trắng thừa."""
    if not text:
        return ""
    text = text.lower().strip()
    text = re.sub(r'[.,\/#!$%\^&\*;:{}=\-_`~()?\"\'\[\]…–—]', '', text)
    text = re.sub(r'\s+', ' ', text)
    return text


def has_sentence_punct(word_str):
    """Kiểm tra từ gốc của Whisper có chứa dấu ngắt câu/mệnh đề ở cuối không."""
    if not word_str:
        return False
    return bool(re.search(r'[.,;?!:…]$', word_str.strip()))


# Bộ từ điển Guard Words tiếng Việt:
# Bảo vệ các từ láy toàn bộ và điệp từ tu từ nhấn mạnh, không bị thuật toán khử vấp cắt nhầm.
VIETNAMESE_GUARD_WORDS = {
    # 1. Điệp từ tu từ nhấn mạnh
    "rất rất", "quá quá", "càng ngày càng", "ngày càng", "từng chút một",
    "hơn và hơn", "nhiều nhiều", "nhanh nhanh", "càng càng", "chắc chắn",
    "luôn luôn", "xem xem", "thường thường", "lâu lâu", "đều đều",
    # 2. Từ láy toàn bộ & từ lặp biểu cảm
    "xanh xanh", "trắng trắng", "đo đỏ", "nho nhỏ", "sừng sững",
    "chầm chậm", "dần dần", "xa xa", "người người", "nhà nhà",
    "đêm đêm", "ngày ngày", "từng ngày", "mãi mãi", "đời đời",
    "thẳng thắn", "mênh mông", "sớm sớm", "tối tối", "nhè nhẹ",
    "thoang thoảng", "chút chút", "ít ít", "dài dài", "ngắn ngắn",
    "cao cao", "thấp thấp", "bự bự", "to to", "bé bé", "xinh xinh",
    "lung linh", "lấp lánh", "đùng đùng", "ầm ầm", "vội vã",
    "rõ ràng", "chuẩn chuẩn", "đẹp đẹp", "hay hay", "vui vui",
    "sơ sơ", "hơi hơi", "chơi chơi", "ai ai", "đâu đâu", "tầng tầng", "lớp lớp"
}


def is_guard_phrase(phrase, custom_guard_words=None):
    """Kiểm tra xem cụm từ có thuộc tập Guard Words hay không."""
    if not phrase:
        return False
    norm = normalize_text(phrase)
    if norm in VIETNAMESE_GUARD_WORDS:
        return True
    if custom_guard_words:
        for gw in custom_guard_words:
            if normalize_text(gw) == norm:
                return True
    return False


# Các hư từ / từ nối thông dụng không được tính một mình là "từ khóa nội dung chính",
# NHƯNG khi cắt câu lặp phải được gom trọn vẹn vào đầu/cuối cụm cắt (không được bỏ sót làm từ mồ côi).
COMMON_WORDS = {
    "là", "và", "của", "có", "các", "bên", "trong", "trên", "cho", "với",
    "thì", "mà", "để", "được", "đến", "đó", "này", "khi", "hay", "ra",
    "theo", "vào", "tại", "về", "một", "những", "không", "đã", "sẽ",
    "cũng", "còn", "như", "rất", "hơn", "nên", "vì", "ở", "từ", "do",
    "cái", "con", "chiếc", "nhưng", "hoặc", "nếu", "bởi", "vậy", "thế",
    "đây", "kia", "ấy", "nào", "đâu", "sao", "nhé", "nha", "ạ",
    "cả", "sự", "cơ", "đấy",
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "in",
    "on", "at", "of", "to", "for", "with", "by", "as"
}

# Các từ khung ngữ pháp / đại từ / từ chuyển ý (không được tự mình kích hoạt cắt câu xa nhau nếu phần vị ngữ/danh từ cốt lõi khác nhau)
FRAME_AND_CONNECTOR_WORDS = {
    # Đại từ nhân xưng & chỉ định chung
    "tôi", "mình", "bạn", "anh", "em", "chúng", "ta", "họ", "nó", "ai", "người", "mọi", "tất", "nhau",
    # Động từ tình thái / bổ trợ
    "phải", "cần", "muốn", "thể", "nên", "đang", "vẫn", "cứ", "hãy", "đừng", "chớ", "bị",
    # Từ chuyển ý / liên kết / lượng từ / danh từ khung
    "tức", "nghĩa", "ví", "dụ", "kiểu", "thậm", "chí", "dù", "kể", "đối",
    "việc", "điều", "câu", "chuyện", "thứ", "phần", "mặt", "cách", "lý",
    "quá", "khá", "nhiều", "ít", "lớn", "nhỏ", "cao", "thấp", "nhất",
    "trước", "sau", "nay", "xưa", "giờ", "lúc", "thời", "gian", "sắp", "tới", "đầu", "tiên",
    "ok", "nhỉ", "nhá", "nhé", "nè", "ạ", "vâng"
}

# Các cặp từ đối lập / song hành (Contrastive / Antonym Pairs) — nếu mệnh đề 1 và mệnh đề 2 chứa cặp từ đối lập này thì tuyệt đối không cắt
CONTRASTIVE_WORD_PAIRS = [
    ({"tích"}, {"tiêu"}),                  # tích cực <-> tiêu cực
    ({"khen"}, {"chê"}),                   # khen <-> chê
    ({"thành", "công"}, {"thất", "bại"}),  # thành công <-> thất bại
    ({"ưu"}, {"nhược"}),                   # ưu điểm <-> nhược điểm
    ({"đắt"}, {"rẻ"}),                     # đắt <-> rẻ
    ({"tốt"}, {"xấu", "tệ"}),              # tốt <-> xấu/tệ
    ({"trước"}, {"sau"}),                  # trước <-> sau
    ({"trong"}, {"ngoài"}),                # trong <-> ngoài
    ({"cứng"}, {"mềm"}),                   # phần cứng <-> phần mềm
    ({"thương", "mại"}, {"marketing"}),    # sản phẩm thương mại <-> sản phẩm marketing
    ({"influencer"}, {"kol", "koc"}),      # influencer <-> KOL/KOC
    ({"một"}, {"hai"}),                    # một là <-> hai là
]

# Các từ thường đứng đầu mệnh đề / cụm câu nháp cần được kéo vào điểm bắt đầu cắt
CLAUSE_LEAD_WORDS = {
    "về", "thì", "mà", "và", "nhưng", "với", "cho", "tức", "nên", "vì",
    "khi", "nếu", "còn", "hoặc", "hay", "bởi", "do", "tại", "để", "như",
    "của", "các", "những", "một", "cái", "là", "ở", "từ", "trong", "trên",
    "ngoài", "bên", "đối", "theo", "vào"
}

# Các từ thường bị thừa ở đuôi cụm nháp (ví dụ "thì với phần mềm [này]")
CLAUSE_TAIL_ORPHAN_WORDS = {
    "này", "đó", "ấy", "kia", "đây", "như", "thế", "vậy", "là", "thì",
    "mà", "của", "cho", "các", "những", "một", "cái", "con", "chiếc",
    "với", "và", "hoặc", "hay", "để", "được", "có", "trong", "trên", "về"
}


def get_meaningful_words(word_list):
    """Lọc ra các từ thực (content words) để tính độ phủ nội dung."""
    return [w for w in word_list if w not in COMMON_WORDS and len(w) > 1]


def get_core_content_words(word_list):
    """Lọc ra các từ khóa nội dung cốt lõi (loại bỏ hư từ, đại từ nhân xưng, từ chuyển ý và trạng từ thời gian chung)."""
    return [
        w for w in word_list
        if w not in COMMON_WORDS and w not in FRAME_AND_CONNECTOR_WORDS and len(w) > 1
    ]


def words_fuzzy_match(w_a: str, w_b: str, allow_prefix: bool = False) -> bool:
    """
    Kiểm tra 2 token đã chuẩn hóa có khớp ngữ âm / biến thể Whisper / chữ nói dở hay không.
    - Bảo vệ số khác nhau (4K vs 2K) và cặp đối lập (tốt vs tệ).
    - Hỗ trợ nói vấp giữa từ ("aero" -> "aeroblade", "abs" -> "abyssal") khi allow_prefix=True.
    """
    if not w_a or not w_b:
        return False
    if w_a == w_b:
        return True

    # Bảo vệ con số khác nhau (VD: 120hz vs 240hz, 4k vs 2k)
    da = re.findall(r"\d+", w_a)
    db = re.findall(r"\d+", w_b)
    if (da or db) and da != db:
        return False

    # Bảo vệ các cặp từ đối lập / song hành
    for side_a, side_b in CONTRASTIVE_WORD_PAIRS:
        if (w_a in side_a and w_b in side_b) or (w_b in side_a and w_a in side_b):
            return False

    # Khớp tiền tố chữ nói vấp dở hoặc viết tắt bị Whisper nghe nhầm ("aero"->"aeroblade", "abs"->"abyssal")
    if allow_prefix:
        if len(w_a) >= 4 and len(w_b) >= len(w_a) + 2 and w_b.startswith(w_a):
            return True
        if w_a.isascii() and w_b.isascii() and 2 <= len(w_a) <= 4 and len(w_b) >= 5 and w_b.startswith(w_a[:2]):
            return True

    # Khớp tương đồng ký tự / âm tiết (chủ yếu cho từ tiếng Anh / danh từ riêng >= 4 ký tự)
    if len(w_a) >= 4 and len(w_b) >= 4:
        if w_a.isascii() and w_b.isascii():
            return difflib.SequenceMatcher(None, w_a, w_b).ratio() >= 0.72
        if len(w_a) >= 5 and len(w_b) >= 5:
            return difflib.SequenceMatcher(None, w_a, w_b).ratio() >= 0.82

    return False


def _grams_match_fuzzy(gram_a, gram_b, allow_last_prefix=True):
    """Khớp K-gram cho phép tối đa 1 từ sai khác nhẹ về chính tả ASR hoặc chữ nói dở ở cuối cụm."""
    if gram_a == gram_b:
        return True
    k = len(gram_a)
    if k < 3 or k != len(gram_b):
        return False
    diffs = [idx for idx in range(k) if gram_a[idx] != gram_b[idx]]
    if len(diffs) != 1:
        return False
    d_idx = diffs[0]
    exact_others = [gram_a[idx] for idx in range(k) if idx != d_idx]
    if not get_meaningful_words(exact_others):
        return False
    return words_fuzzy_match(gram_a[d_idx], gram_b[d_idx], allow_prefix=(allow_last_prefix and d_idx >= k - 2))


def _canonicalize_pair_sequences(seq_a, seq_b, allow_last_prefix=True):
    """Chuẩn hóa các từ gần giống (fuzzy/aborted) của seq_a sang dạng tương ứng của seq_b để đối chiếu."""
    out_a = list(seq_a)
    n_a = len(out_a)
    for idx, wa in enumerate(out_a):
        if wa in seq_b or wa in COMMON_WORDS:
            continue
        use_pref = allow_last_prefix and (idx >= n_a - 2)
        for wb in seq_b:
            if wb != wa and words_fuzzy_match(wa, wb, allow_prefix=use_pref):
                out_a[idx] = wb
                break
    return out_a


def is_parallel_or_contrastive(span_words, post_words):
    """
    Kiểm tra xem cụm dự kiến cắt (span_words) và cụm theo sau (post_words) có phải là
    hai nhánh song song / đối lập / liệt kê có chủ đích hay không.
    VD:
      - "Một là khen con iPhone Duo này cao ngất ngưởng, và hai là chê con iPhone Duo này..."
      - "dù nó là tiêu cực hay dù nó là tích cực"
      - "đọc được những cái thông tin tích cực ... kể cả đã đọc được những cái thông tin tiêu cực"
      - "cảm ơn tất cả các bạn đã xem ... cũng như là cảm ơn tất cả các bạn đã đăng ký"
      - "Cho cả những cái influencer, cho cả những cái KOL"
      - "như kiểu là iPhone 18 Pro hoặc là iPhone 18 Pro Max"
    """
    if not span_words or not post_words:
        return False

    post_win = post_words[:max(len(span_words) + 8, 14)]
    span_set = set(span_words)
    post_set = set(post_win)

    # 1. Kiểm tra cặp từ đối lập / song hành (Antonym / Contrastive Pairs)
    for side_a, side_b in CONTRASTIVE_WORD_PAIRS:
        if (side_a.issubset(span_set) and side_b.issubset(post_set)) or (
            side_b.issubset(span_set) and side_a.issubset(post_set)
        ):
            return True

    # 2. Kiểm tra liên từ song hành ở ranh giới giữa 2 mệnh đề
    tail_3 = " ".join(span_words[-3:])
    tail_2 = " ".join(span_words[-2:])
    tail_1 = span_words[-1]
    head_3 = " ".join(post_words[:3])
    head_2 = " ".join(post_words[:2])
    head_1 = post_words[0]

    PARALLEL_CONNECTORS_MULTI = {
        "cũng như là", "cũng như", "kể cả đã", "kể cả là", "kể cả khi", "kể cả",
        "và hai là", "hai là", "thứ hai là", "thứ hai", "mà còn", "chứ không"
    }
    for conn in PARALLEL_CONNECTORS_MULTI:
        if tail_3.endswith(conn) or tail_2.endswith(conn) or head_3.startswith(conn) or head_2.startswith(conn):
            return True

    # 3. Kiểm tra liên từ lựa chọn "hoặc", "hoặc là", "hay", "hay là"
    if tail_1 in {"hoặc", "hay"} or tail_2 in {"hoặc là", "hay là"} or head_1 in {"hoặc", "hay"} or head_2 in {"hoặc là", "hay là"}:
        span_core = set(get_core_content_words(span_words))
        post_near_core = set(get_core_content_words(post_words[:len(span_words) + 3]))
        # Trường hợp liệt kê 2 phiên bản sản phẩm (VD: "iPhone 18 Pro hoặc là iPhone 18 Pro Max")
        MODEL_SUFFIXES = {"max", "plus", "ultra", "mini", "pro", "air", "se", "fe", "fold", "flip"}
        post_model_win = set(post_words[:len(span_words) + 3])
        if any(m in post_model_win and m not in span_set for m in MODEL_SUFFIXES):
            return True
        # Nếu cả 2 nhánh đều mở đầu bằng cùng "hoặc là"/"hay là" (và nhánh 1 không kết thúc bằng "hoặc"/"hay")
        # đồng thời toàn bộ từ cốt lõi của nhánh 1 đều lặp lại ngay đầu nhánh 2 -> đây là lặp câu nháp!
        if (
            tail_1 not in {"hoặc", "hay"}
            and tail_2 not in {"hoặc là", "hay là"}
            and span_words[:2] == post_words[:2]
            and span_core
            and span_core.issubset(post_near_core)
        ):
            return False
        # Nếu nhánh 1 có từ khóa cốt lõi riêng không lặp lại ở nhánh 2 -> đây là cấu trúc lựa chọn "A hoặc B"
        if span_core - post_near_core:
            return True

    return False


def _segment_utterances(words_list, keep_flags, gap_threshold=0.32, max_words=95):
    """Phân chia các từ đang được giữ lại thành các Utterance theo khoảng lặng."""
    utterances = []
    current_utt = []
    n = len(words_list)
    for idx in range(n):
        if not keep_flags[idx]:
            continue
        if not current_utt:
            current_utt.append(idx)
        else:
            prev_idx = current_utt[-1]
            # Nếu ở giữa prev_idx và idx chỉ có đúng 1 từ đệm ngắn ('nha', 'nhé', 'à', 'ờ') vừa bị cắt,
            # tính khoảng lặng thực tế trước/sau từ đệm đó để không cắt đôi câu đang nói liền mạch!
            if idx == prev_idx + 2 and not keep_flags[prev_idx + 1] and words_list[prev_idx + 1].get("reason_cut") == "filler":
                mid_idx = prev_idx + 1
                gap = max(
                    words_list[mid_idx]["start"] - words_list[prev_idx]["end"],
                    words_list[idx]["start"] - words_list[mid_idx]["end"]
                )
            else:
                gap = words_list[idx]["start"] - words_list[prev_idx]["end"]
            punct_prev = has_sentence_punct(words_list[prev_idx]["word"])
            is_break = (
                gap >= gap_threshold
                or (punct_prev and gap >= 0.16)
                or (len(current_utt) >= max_words and (gap >= 0.18 or punct_prev))
            )
            if is_break:
                utterances.append(current_utt)
                current_utt = [idx]
            else:
                current_utt.append(idx)
    if current_utt:
        utterances.append(current_utt)
    return utterances


def _expand_cut_boundaries_in_utt(words_list, utt_indices, start_pos, end_pos, ref_words_norm=None):
    """
    Mở rộng biên cắt [start_pos, end_pos) trong một utterance để KHÔNG BAO GIỜ
    để sót từ nối / giới từ đầu câu (như 'Về' trong 'Về mặt cơ bản', 'thì' trong 'thì với phần mềm này',
    'mà' trong 'mà nhiều khi') hoặc từ chỉ định cuối cụm ('này', 'đó', 'là').
    """
    n_utt = len(utt_indices)
    utt_norm = [normalize_text(words_list[idx]["word"]) for idx in utt_indices]

    # 1. Nếu phần đầu câu trước start_pos chỉ gồm toàn hư từ / từ nối (<= 3 từ, ví dụ ["về"], ["thì", "với"], ["mà"]),
    # thì kéo điểm bắt đầu cắt về tận đầu câu (start_pos = 0).
    if 0 < start_pos <= 3:
        if all(w in CLAUSE_LEAD_WORDS or w in COMMON_WORDS for w in utt_norm[:start_pos]):
            start_pos = 0

    # 1B. Nếu ngay trước start_pos có cụm 2..3 từ lặp nguyên văn với đầu start_pos (VD: "[Hơn nữa] [Hơn nữa kể cả khi...]")
    if start_pos >= 2 and start_pos + 2 <= n_utt and utt_norm[start_pos - 2:start_pos] == utt_norm[start_pos:start_pos + 2]:
        start_pos -= 2
    elif start_pos >= 3 and start_pos + 3 <= n_utt and utt_norm[start_pos - 3:start_pos] == utt_norm[start_pos:start_pos + 3]:
        start_pos -= 3

    # 1C. Nếu ngay trước start_pos có một cụm nháp ngắn (4..8 từ) mở đầu bằng cùng từ với start_pos
    # và trùng >= 3 từ với phần mở đầu tại start_pos, đồng thời không chứa số/danh từ riêng biệt đã hoàn chỉnh (VD: "[Còn những ai mà thích cảm thấy] [Còn đối với những ai thích...]")
    if start_pos >= 4 and start_pos < n_utt:
        head_cur = utt_norm[start_pos:min(n_utt, start_pos + 7)]
        head_cur_core = set(get_core_content_words(head_cur))
        for pre_len in range(min(8, start_pos), 3, -1):
            pre_cand = utt_norm[start_pos - pre_len:start_pos]
            if pre_cand[0] == utt_norm[start_pos] and not any(w.isdigit() for w in pre_cand):
                shared = sum(1 for w in pre_cand if w in head_cur)
                pre_core = set(get_core_content_words(pre_cand))
                if shared >= 3 and len(pre_core - head_cur_core) <= 2 and (not pre_core or (pre_core & head_cur_core)):
                    start_pos = start_pos - pre_len
                    break

    # 2. Nếu start_pos nằm giữa câu: lùi lại nếu từ phía trước là hư từ khớp với câu đối chiếu (ref_words_norm)
    # hoặc là hư từ đầu mệnh đề nằm ngay sau dấu phẩy/chấm hoặc khoảng nghỉ nhỏ (>= 0.12s).
    while start_pos > 0:
        prev_w = utt_norm[start_pos - 1]
        prev_idx = utt_indices[start_pos - 1]
        cur_idx = utt_indices[start_pos]

        # Chỉ lùi lại theo ref_words_norm nếu prev_w là hư từ / từ nối đầu câu (tránh nuốt mất tính từ/động từ cuối mệnh đề trước như "rất [tốt]")
        if ref_words_norm and (prev_w in CLAUSE_LEAD_WORDS or prev_w in COMMON_WORDS) and prev_w in ref_words_norm[:3]:
            start_pos -= 1
            continue

        # Nếu từ trước đó là từ mở đầu mệnh đề ('về', 'thì', 'mà', 'với', 'nhưng', 'và'...)
        if prev_w in CLAUSE_LEAD_WORDS:
            if start_pos - 1 == 0:
                start_pos = 0
                break
            before_prev_idx = utt_indices[start_pos - 2]
            gap_before = words_list[prev_idx]["start"] - words_list[before_prev_idx]["end"]
            punct_before = has_sentence_punct(words_list[before_prev_idx]["word"])
            if gap_before >= 0.12 or punct_before:
                start_pos -= 1
                continue
            # Kiểm tra cụm 2 hư từ liên tiếp đầu mệnh đề (vd: "thì với", "nhưng mà", "cho nên", "vì vậy")
            if start_pos >= 2 and utt_norm[start_pos - 2] in CLAUSE_LEAD_WORDS:
                if start_pos - 2 == 0:
                    start_pos = 0
                    break
                before_2_idx = utt_indices[start_pos - 3]
                gap_before_2 = words_list[utt_indices[start_pos - 2]]["start"] - words_list[before_2_idx]["end"]
                punct_before_2 = has_sentence_punct(words_list[before_2_idx]["word"])
                if gap_before_2 >= 0.12 or punct_before_2:
                    start_pos -= 2
                    continue
        break

    # 3. Mở rộng về phía cuối câu (end_pos) nếu chỉ còn sót lại 1-2 hư từ mồ côi ở cuối utterance
    # (ví dụ: cắt "với phần mềm" nhưng chừa lại chữ "này" hoặc "là" ở cuối câu nháp)
    remaining_tail = n_utt - end_pos
    if 0 < remaining_tail <= 2:
        if all(w in CLAUSE_TAIL_ORPHAN_WORDS or w in COMMON_WORDS for w in utt_norm[end_pos:]):
            end_pos = n_utt
    elif remaining_tail > 2:
        # Nếu ngay sau end_pos là 1 hư từ chỉ định ("này", "đó", "ấy", "là") rồi đến khoảng nghỉ hoặc dấu câu
        next_w = utt_norm[end_pos]
        if next_w in {"này", "đó", "ấy", "kia", "đây", "như", "vậy", "thế"}:
            next_idx = utt_indices[end_pos]
            after_next_idx = utt_indices[end_pos + 1]
            gap_after = words_list[after_next_idx]["start"] - words_list[next_idx]["end"]
            if gap_after >= 0.15 or has_sentence_punct(words_list[next_idx]["word"]):
                end_pos += 1

    return start_pos, end_pos


def _retake_pass(words_list, keep_flags, enable_guard_words=True, custom_guard_words=None):
    """
    Vòng quét 1: Phát hiện câu nháp / lặp lại liên câu (Cross-Utterance & Sub-Clause Retake Detection).
    Bao gồm:
      - LUẬT 1: Bao phủ từ khóa nội dung (Coverage-based) với kiểm tra từ khóa cốt lõi (Core Content Words).
      - LUẬT 2: Khớp tiền tố đầu câu (Prefix matching - bắt cả câu nháp đổi ý giữa chừng).
      - LUẬT 3: Khớp hậu tố câu A với tiền tố câu B (Suffix-to-Prefix matching).
    """
    changed = False
    utterances = _segment_utterances(words_list, keep_flags)
    n_utts = len(utterances)
    cut_utterances = set()

    for i in range(n_utts):
        if i in cut_utterances:
            continue

        utt_a = utterances[i]
        words_a_all = [normalize_text(words_list[idx]["word"]) for idx in utt_a]
        words_a_m = []
        map_a_m_to_pos = []  # Lưu vị trí tương đối (0..len(utt_a)-1) trong utt_a
        for pos, idx in enumerate(utt_a):
            w = words_a_all[pos]
            if w not in COMMON_WORDS and len(w) > 1:
                words_a_m.append(w)
                map_a_m_to_pos.append(pos)

        len_a_m = len(words_a_m)
        if len(words_a_all) < 2:
            continue

        for j in range(i + 1, min(n_utts, i + 4)):
            if j in cut_utterances:
                continue

            utt_b = utterances[j]
            time_gap = words_list[utt_b[0]]["start"] - words_list[utt_a[-1]]["end"]
            if time_gap > 35.0:
                break

            words_b_all = [normalize_text(words_list[idx]["word"]) for idx in utt_b]
            if len(words_b_all) < 2:
                continue

            # Chỉ đối chiếu câu A với phần mở đầu tương ứng của câu B (tránh khớp nhầm từ ngẫu nhiên ở cuối một câu B rất dài!)
            head_b_limit = max(len(words_a_all) + 12, int(len(words_a_all) * 1.8), 18)
            words_b_head_all = words_b_all[:head_b_limit]
            words_a_m_cmp = _canonicalize_pair_sequences(words_a_m, get_meaningful_words(words_b_head_all), allow_last_prefix=True)
            words_b_m = get_meaningful_words(words_b_head_all)
            len_b_m = len(words_b_m)

            # ── KIỂM TRA LUẬT 1 & LUẬT 2 (So sánh toàn bộ câu A với phần đầu câu B) ──
            is_retake = False
            cut_start_pos = 0
            cut_end_pos = len(utt_a)

            if len_a_m >= 1 and len_b_m >= 1:
                matcher = difflib.SequenceMatcher(None, words_a_m_cmp, words_b_m, autojunk=False)
                matching_blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
                meaningful_match = sum(b.size for b in matching_blocks)
                coverage_a_m = meaningful_match / len_a_m if len_a_m > 0 else 0

                matched_m_words = []
                for b in matching_blocks:
                    matched_m_words.extend(words_a_m_cmp[b.a:b.a + b.size])
                matched_core_words = get_core_content_words(matched_m_words)

                # Điểm khớp đầu tiên trong câu B phải nằm ở phần đầu câu B (b.b <= 3)
                starts_near_b_head = bool(matching_blocks and matching_blocks[0].b <= 3)

                # Cho phép câu B dài hơn hoặc tương đương câu A (hoặc câu A là câu nháp dở dang)
                b_longer_or_equal = len(words_b_all) >= len(words_a_all) * 0.65

                # Hỗ trợ trường hợp câu B có thêm 1 liên từ dẫn nhập ở đầu ('thì', 'mà', 'và', 'nhưng', 'còn')
                words_b_cmp = (
                    words_b_all[1:]
                    if (
                        len(words_b_all) > 3
                        and words_b_all[0] in {"thì", "mà", "và", "nhưng", "còn"}
                        and words_a_all[0] != words_b_all[0]
                    )
                    else words_b_all
                )

                # LUẬT 1: Bao phủ nội dung (Coverage-based) — Bắt buộc phải khớp ít nhất 1 từ khóa cốt lõi (Core Content Word)
                # để tránh cắt nhầm 2 câu song song chỉ trùng đại từ/lượng từ (VD: "mọi người nói về nó quá nhiều" vs "mọi người tranh cãi về nó quá nhiều")
                if starts_near_b_head and (len(matched_core_words) >= 1 or words_a_all == words_b_all[:len(words_a_all)]):
                    if len_a_m <= 4:
                        if time_gap <= 22.0 and b_longer_or_equal:
                            all_matcher = difflib.SequenceMatcher(None, words_a_all, words_b_head_all, autojunk=False)
                            all_match = sum(b.size for b in all_matcher.get_matching_blocks())
                            same_head = (
                                (words_a_all[0] == words_b_all[0] and (len(words_a_all) <= 2 or words_a_all[:2] == words_b_all[:2] or coverage_a_m >= 0.75))
                                or (words_a_all[0] == words_b_cmp[0] and (len(words_a_all) <= 2 or words_a_all[:2] == words_b_cmp[:2] or coverage_a_m >= 0.75))
                            )
                            full_short_repeat = (
                                len_a_m >= 3
                                and coverage_a_m >= 0.80
                                and meaningful_match >= 3
                                and len(matched_core_words) >= 2
                                and all_match >= max(3, len(words_a_all) - 1)
                            )
                            if (same_head and coverage_a_m >= 0.50 and all_match >= 2) or full_short_repeat:
                                is_retake = True
                    else:
                        if coverage_a_m >= 0.55 and meaningful_match >= 3 and len(matched_core_words) >= 2 and b_longer_or_equal:
                            is_retake = True

                # LUẬT 2: Khớp tiền tố đầu câu (Prefix matching: "Về mặt cơ bản...", "mà nhiều khi là giá...", "thì với phần mềm này...")
                if not is_retake:
                    for b_cand in (words_b_all, words_b_cmp):
                        if is_retake:
                            break
                        for p_win in (5, 4, 3):
                            if len(words_a_all) >= p_win and len(b_cand) >= p_win:
                                exact_prefix = sum(
                                    1 for a, b in zip(words_a_all[:p_win], b_cand[:p_win]) if a == b
                                )
                                pref_a_m = get_meaningful_words(words_a_all[:p_win])
                                pref_b_m = get_meaningful_words(b_cand[:p_win])
                                mfull_prefix = sum(1 for a in pref_a_m if a in pref_b_m)
                                core_prefix = get_core_content_words(words_a_all[:p_win])

                                # Nếu câu A dài (>= 7 từ) mà phần prefix chỉ là cụm từ chuyển ý/khung câu (0 từ cốt lõi, VD: "tức có nghĩa là", "ví dụ như là"),
                                # bắt buộc phần thân sau prefix của câu A cũng phải chia sẻ từ khóa cốt lõi với câu B (hoặc câu A kết thúc lửng lơ bằng hư từ)!
                                body_ok = True
                                if len(words_a_all) >= 7 and len(core_prefix) == 0:
                                    rem_a_core = set(get_core_content_words(words_a_all[p_win:]))
                                    rem_b_core = set(get_core_content_words(b_cand[p_win:len(words_a_all) + 8]))
                                    dangling_end = words_a_all[-1] in COMMON_WORDS or words_a_all[-1] in CLAUSE_LEAD_WORDS
                                    exact_ext = sum(1 for a, b in zip(words_a_all[:8], b_cand[:8]) if a == b)
                                    if not (rem_a_core & rem_b_core) and not dangling_end and exact_ext < 6:
                                        body_ok = False

                                if not body_ok:
                                    continue

                                if p_win >= 4 and exact_prefix >= 3 and mfull_prefix >= 1 and time_gap < 30.0:
                                    if len(words_b_all) >= len(words_a_all) * 0.75:
                                        is_retake = True
                                        break
                                elif p_win == 3 and exact_prefix == 3 and len(core_prefix) >= 1 and time_gap < 25.0:
                                    if len(words_b_all) >= len(words_a_all):
                                        is_retake = True
                                        break

                # LUẬT 2B: Bắt pha nói vấp giữa từ hoặc bỏ lửng cụm danh từ (VD: "2 quạt kim loại Aero" -> "Thì Acer họ đã sử dụng 2 quạt kim loại AeroBlade 3D")
                is_aborted_retake = False
                if not is_retake and 2 <= len(words_a_all) <= 9 and time_gap <= 12.0 and len(words_b_all) >= len(words_a_all):
                    canon_a_tail = _canonicalize_pair_sequences(words_a_all, words_b_head_all, allow_last_prefix=True)
                    tail_overlap = 0
                    tail_core = []
                    for wa in canon_a_tail:
                        if wa in words_b_head_all:
                            tail_overlap += 1
                            if wa not in COMMON_WORDS and wa not in FRAME_AND_CONNECTOR_WORDS and len(wa) > 1:
                                tail_core.append(wa)
                    last_matched_fuzzy = (
                        len(words_a_all[-1]) >= 2
                        and any(words_fuzzy_match(words_a_all[-1], wb, allow_prefix=True) for wb in words_b_head_all)
                    )
                    if (
                        last_matched_fuzzy
                        and len(tail_core) >= 2
                        and tail_overlap >= max(2, len(words_a_all) - 1)
                    ):
                        is_retake = True
                        is_aborted_retake = True
                        matched_m_words = get_meaningful_words(canon_a_tail)

                if is_retake:
                    # Kiểm tra Guard Words & Cấu trúc song song / đối lập
                    if is_parallel_or_contrastive(words_a_all, words_b_all):
                        is_retake = False
                    elif enable_guard_words:
                        if is_guard_phrase(" ".join(matched_m_words), custom_guard_words):
                            is_retake = False

                if is_retake:
                    # Tìm điểm bắt đầu cắt trong utt_a
                    first_match_pos = None
                    if is_aborted_retake:
                        first_match_pos = 0
                    elif (
                        words_a_all[0] == words_b_all[0]
                        or words_a_all[0] == words_b_cmp[0]
                        or (
                            len(words_a_all) > 1
                            and (
                                words_a_all[1] == words_b_all[1]
                                or (len(words_b_cmp) > 1 and words_a_all[1] == words_b_cmp[1])
                            )
                        )
                    ):
                        first_match_pos = 0
                    else:
                        for b in matching_blocks:
                            if b.b <= 3 and (b.size >= 2 or (b.size >= 1 and len_a_m <= 4)):
                                first_match_pos = map_a_m_to_pos[b.a]
                                break
                        if first_match_pos is None and matching_blocks and matching_blocks[0].b <= 3:
                            first_match_pos = map_a_m_to_pos[matching_blocks[0].a]
                        if first_match_pos is None:
                            first_match_pos = 999

                    # Nếu phần đứng trước first_match_pos chỉ toàn hư từ / từ nối (<= 4 từ, VD: "là một cái [video]", "Đây sẽ không [phải]"),
                    # tức điểm khớp bắt đầu ngay từ từ thực đầu tiên của câu A -> kéo điểm bắt đầu cắt về 0!
                    if first_match_pos is not None and 0 < first_match_pos <= 4:
                        if all(w in COMMON_WORDS or w in CLAUSE_LEAD_WORDS for w in words_a_all[:first_match_pos]):
                            first_match_pos = 0

                    # Chống cắt cụt đuôi câu hoàn chỉnh (Anti-Tail-Chop Guard):
                    if first_match_pos > 2:
                        is_retake = False
                    else:
                        cut_start_pos, cut_end_pos = _expand_cut_boundaries_in_utt(
                            words_list, utt_a, first_match_pos, len(utt_a), ref_words_norm=words_b_cmp
                        )

            # ── KIỂM TRA LUẬT 3: Khớp Hậu tố câu A (Sub-Clause Suffix) với Tiền tố câu B ──
            # Bắt chính xác trường hợp người nói đọc liền mạch từ câu 1 sang mệnh đề nháp 2 (không nghỉ >= 0.32s),
            # sau đó dừng lại (Lặng <= 12s) và nói lại mệnh đề 2 từ đầu ở ngay câu kế tiếp (j - i <= 2).
            if not is_retake and (j - i <= 2) and len(words_a_all) >= 6 and len(words_b_all) >= 4 and time_gap < 15.0:
                TIGHT_PREFIX_BINDERS = {
                    "dự", "những", "dòng", "chiếc", "cái", "một", "đang", "đã", "sẽ", "được", "bị"
                }
                for sub_start in range(2, len(words_a_all) - 3):
                    suffix_a = words_a_all[sub_start:]
                    len_suf = len(suffix_a)
                    if len_suf < 4 or len(words_b_all) < len_suf * 0.70:
                        continue

                    # Không cắt nếu sub_start tách đôi một cụm từ gắn kết chặt (gap < 0.15s) như "dự | tính", "những dòng | điện thoại"
                    prev_w_a = words_a_all[sub_start - 1]
                    gap_before_sub = words_list[utt_a[sub_start]]["start"] - words_list[utt_a[sub_start - 1]]["end"]
                    punct_before_sub = has_sentence_punct(words_list[utt_a[sub_start - 1]]["word"])
                    if prev_w_a in TIGHT_PREFIX_BINDERS and gap_before_sub < 0.15 and not punct_before_sub:
                        continue

                    # So khớp 3..4 từ đầu của hậu tố A với đầu câu B
                    cmp_k = min(4, len_suf, len(words_b_all))
                    exact_head = sum(1 for a, b in zip(suffix_a[:cmp_k], words_b_all[:cmp_k]) if a == b)
                    head_m = get_meaningful_words(suffix_a[:cmp_k])
                    head_core = get_core_content_words(suffix_a[:cmp_k])

                    # Điều kiện 1: Khớp >= 3/4 từ đầu (và khớp từ đầu tiên) và có ít nhất 1 từ thực
                    head_matched = (
                        suffix_a[0] == words_b_all[0]
                        and (
                            (cmp_k >= 4 and exact_head >= 3 and len(head_m) >= 1)
                            or (cmp_k == 3 and exact_head == 3 and len(head_core) >= 1)
                        )
                    )

                    # Điều kiện 2: Hoặc độ bao phủ toàn bộ hậu tố A trong phần mở đầu câu B rất cao (>= 68% hoặc >= 75% tập từ thực) và khớp 2 từ đầu
                    suf_m = get_meaningful_words(suffix_a)
                    suf_core = get_core_content_words(suffix_a)
                    cov_matched = False
                    if len(suf_m) >= 3 and len(suf_core) >= 1 and suffix_a[:2] == words_b_all[:2]:
                        b_suf_win_m = get_meaningful_words(words_b_all[:max(len_suf + 8, 16)])
                        sm = difflib.SequenceMatcher(None, suf_m, b_suf_win_m, autojunk=False)
                        m_cnt = sum(b.size for b in sm.get_matching_blocks())
                        set_cov = len(set(suf_m) & set(b_suf_win_m)) / len(set(suf_m)) if suf_m else 0
                        if (m_cnt / len(suf_m) >= 0.68 and m_cnt >= 3) or (set_cov >= 0.78 and len(set(suf_core) & set(b_suf_win_m)) >= 2):
                            cov_matched = True

                    # Bảo vệ chống cắt nhầm mệnh đề dài (>= 7 từ) chỉ vì trùng từ nối mở đầu ("Tức có nghĩa là...", "Ví dụ như là...", "Là một cái số của 8 tech đi"):
                    # Nếu hậu tố A dài >= 7 từ và không đạt cov_matched (>= 70%), bắt buộc phần thân sau cmp_k phải có từ khóa cốt lõi trùng với câu B
                    # (hoặc khớp chính xác >= 6 từ liên tiếp ở đầu, hoặc kết thúc lửng lơ bằng hư từ).
                    if head_matched and not cov_matched:
                        if len_suf >= 6:
                            rem_suf_core = set(get_core_content_words(suffix_a[cmp_k:]))
                            rem_b_core = set(get_core_content_words(words_b_all[cmp_k:len_suf + 10]))
                            ext_k = min(8, len_suf, len(words_b_all))
                            exact_ext = sum(1 for a, b in zip(suffix_a[:ext_k], words_b_all[:ext_k]) if a == b)
                            dangling_end = suffix_a[-1] in COMMON_WORDS or suffix_a[-1] in CLAUSE_LEAD_WORDS
                            if not (rem_suf_core & rem_b_core) and exact_ext < 6 and not dangling_end:
                                head_matched = False
                        elif len(head_core) == 0:
                            # Hậu tố ngắn 4-5 từ nhưng chỉ toàn từ nối/đại từ -> kiểm tra từ khóa cốt lõi của cả hậu tố
                            if not (set(suf_core) & set(get_core_content_words(words_b_all[:len_suf + 4]))):
                                head_matched = False

                    if head_matched or cov_matched:
                        # Nếu bên trong suffix_a còn một vị trí sau đó (offset k >= 4) cũng mở đầu giống hệt câu B (VD: "[là một cái số của 8 tech đi] [Là một cái số video mà chúng ta...]")
                        # và phần đầu suffix_a[:k] có từ khóa cốt lõi riêng ("8", "tech") không có trong câu B -> bỏ qua sub_start hiện tại để cắt đúng mệnh đề nháp thứ 2 tại sub_start + k!
                        has_later_better_suffix = False
                        if len_suf >= 10 and len(words_b_all) >= 3:
                            for k_off in range(4, len_suf - 3):
                                if suffix_a[k_off:k_off + 3] == words_b_all[:3]:
                                    first_part_core = set(get_core_content_words(suffix_a[3:k_off]))
                                    b_open_core = set(get_core_content_words(words_b_all[:k_off + 6]))
                                    if first_part_core - b_open_core:
                                        has_later_better_suffix = True
                                        break
                        if has_later_better_suffix:
                            continue

                        if is_parallel_or_contrastive(suffix_a, words_b_all):
                            continue
                        if enable_guard_words and is_guard_phrase(" ".join(suffix_a), custom_guard_words):
                            continue
                        is_retake = True
                        cut_start_pos, cut_end_pos = _expand_cut_boundaries_in_utt(
                            words_list, utt_a, sub_start, len(utt_a), ref_words_norm=words_b_all
                        )
                        break

            if is_retake:
                cut_utterances.add(i)
                for idx in utt_a[cut_start_pos:cut_end_pos]:
                    keep_flags[idx] = False
                    words_list[idx]["reason_cut"] = "phrase_repetition"
                changed = True
                break

    return changed


def _intra_pass(words_list, keep_flags, enable_guard_words=True, custom_guard_words=None):
    """
    Vòng quét 2: Phát hiện lặp cụm từ / lặp cả câu liền kề bên trong cùng một Utterance (Intra-Utterance Repeat).
    Đã nâng cấp:
      1. Quét K-gram trên toàn bộ từ (All-Words K-gram từ K=22 xuống 2) kèm kiểm tra Từ Khóa Cốt Lõi (Core Content Words).
      2. Bảo vệ danh từ riêng / tên sản phẩm ("con iPhone Duo này", "là một sản phẩm") và cụm từ chuyển ý ("tức có nghĩa là",
         "chúng ta phải", "thậm chí là", "trong thời gian sắp tới") không bị cắt nhầm khi xuất hiện ở 2 mệnh đề song song.
      3. Bảo vệ tuyệt đối các cấu trúc đối lập / liệt kê song hành ("một là khen ... hai là chê", "tiêu cực hay tích cực",
         "cảm ơn ... cũng như là cảm ơn ...", "iPhone 18 Pro hoặc là iPhone 18 Pro Max").
    """
    changed = False
    utterances = _segment_utterances(words_list, keep_flags)

    for utt in utterances:
        valid_indices = [idx for idx in utt if keep_flags[idx]]
        n_valid = len(valid_indices)
        if n_valid < 4:
            continue

        utt_words_all = [normalize_text(words_list[idx]["word"]) for idx in valid_indices]
        found_cut = False

        # ── PHẦN A: Quét lặp cụm từ chính xác (All-Words K-gram, K từ 22 xuống 2) ──
        max_k_all = min(22, n_valid // 2)
        for K in range(max_k_all, 1, -1):
            if found_cut:
                break
            for start_a in range(n_valid - 2 * K + 1):
                gram_a = tuple(utt_words_all[start_a:start_a + K])
                gram_m = get_meaningful_words(gram_a)
                # Nếu không chứa từ thực: chỉ cho phép K >= 3 khi lặp nguyên văn sát liền nhau (inter_len == 0, VD: "và đó là | và đó là")
                if not gram_m and K < 3:
                    continue

                gram_core = get_core_content_words(gram_a)

                # Giới hạn khoảng cách tìm kiếm dựa trên độ dài K VÀ số lượng từ khóa cốt lõi (gram_core):
                if not gram_m:
                    allowed_gap_words = 0
                    max_time_span = 2.5
                elif K == 2:
                    allowed_gap_words = 1 if len(gram_core) >= 1 else 0
                    max_time_span = 2.5
                elif len(gram_core) == 0:
                    # Cụm chỉ gồm đại từ / từ chuyển ý ("chúng ta phải", "thậm chí là", "tức có nghĩa là", "người ta cũng sẽ", "trong thời gian sắp tới"):
                    # Chỉ cho phép khoảng cách > 0 nếu K >= 6 hoặc câu nháp bị đứt lửng bằng hư từ!
                    allowed_gap_words = 5 if K <= 5 else 8
                    max_time_span = 6.0 if K <= 5 else 10.0
                elif len(gram_core) <= 2 and len(gram_m) <= 2:
                    # Cụm danh từ đơn / tên sản phẩm ("con iPhone Duo này", "là một cái số", "là một sản phẩm"):
                    # Chỉ cắt nếu lặp lại sát nhau (<= 2 từ), trừ khi phần ở giữa cũng lặp lại nội dung cốt lõi phía sau!
                    allowed_gap_words = 2 if K <= 4 else 6
                    max_time_span = 4.0 if K <= 4 else 10.0
                elif K == 3:
                    allowed_gap_words = 3
                    max_time_span = 6.0
                elif K <= 5:
                    allowed_gap_words = 8
                    max_time_span = 14.0
                else:
                    allowed_gap_words = 26
                    max_time_span = 20.0

                max_start_b = min(start_a + K + allowed_gap_words + 1, n_valid - K + 1)
                for start_b in range(start_a + K, max_start_b):
                    gram_b = tuple(utt_words_all[start_b:start_b + K])
                    if not _grams_match_fuzzy(gram_a, gram_b, allow_last_prefix=(K >= 3)):
                        continue

                    # Nếu (start_a, start_b) chỉ là phần đuôi của một cụm K+1 lớn hơn (utt_words_all[start_a - 1] == utt_words_all[start_b - 1])
                    # đã được xét ở vòng K+1 trước đó -> bỏ qua để không tạo ranh giới giả!
                    if start_a > 0 and start_b > start_a + K and utt_words_all[start_a - 1] == utt_words_all[start_b - 1]:
                        continue

                    # Nếu K=2 và từ cuối của gram_a có dấu ngắt câu (.?!) -> đây là cuối câu trước, không phải vấp
                    if K == 2 and has_sentence_punct(words_list[valid_indices[start_a + K - 1]]["word"]):
                        continue

                    t_a = words_list[valid_indices[start_a]]["start"]
                    t_b = words_list[valid_indices[start_b]]["start"]
                    if t_b - t_a > max_time_span:
                        continue

                    inter_len = start_b - (start_a + K)
                    inter_words = utt_words_all[start_a + K:start_b]
                    INCOMPLETE_DETERMINERS = {"các", "những", "một", "cái", "con", "chiếc", "của", "giữa"}

                    # Kiểm tra an toàn khi có các từ nằm giữa 2 lần lặp (inter_len >= 1):
                    if inter_len >= 1:
                        # 1) Nếu gram_a không có từ khóa cốt lõi (len(gram_core) == 0, VD: "chúng ta phải", "thậm chí là", "trong thời gian sắp tới"):
                        #    Chỉ coi là nói vấp nếu từ ngay trước start_b là lượng từ/giới từ bị bỏ lửng (VD: "chuyển qua lại giữa [các] | Ví dụ như là...")
                        #    hoặc K >= 6, hoặc phần inter_words trùng từ khóa cốt lõi với phần ngay sau gram_b!
                        if len(gram_core) == 0 and K <= 5:
                            last_inter_w = utt_words_all[start_b - 1]
                            is_dangling = (
                                last_inter_w in INCOMPLETE_DETERMINERS
                                and not has_sentence_punct(words_list[valid_indices[start_b - 1]]["word"])
                            )
                            inter_core = set(get_core_content_words(inter_words))
                            after_b_core = set(get_core_content_words(utt_words_all[start_b + K:start_b + K + inter_len + 6]))
                            if not is_dangling and not (inter_core & after_b_core):
                                continue

                        # 2) Nếu gram_a chỉ có <= 2 từ cốt lõi (VD: "con iPhone Duo này", "cảm ơn tất cả các bạn đã") và inter_len > 2:
                        #    Nếu phần ở giữa (inter_words) có động từ/tính từ cốt lõi riêng không lặp lại sau gram_b -> đây là 2 mệnh đề khác nhau!
                        if len(gram_core) <= 2 and inter_len > 2:
                            inter_core = set(get_core_content_words(inter_words))
                            after_b_core = set(get_core_content_words(utt_words_all[start_b + K:start_b + K + inter_len + 6]))
                            last_inter_w = utt_words_all[start_b - 1]
                            is_dangling = last_inter_w in INCOMPLETE_DETERMINERS
                            if inter_core and not (inter_core & after_b_core) and not is_dangling:
                                continue

                    target_start = start_a
                    target_end = start_b
                    ref_norm = utt_words_all[start_b:]
                    extra_pre_cut_indices = []

                    # 1. Kiểm tra trường hợp câu nháp 2 chèn thêm từ nối ngắn (<= 6 từ) vào giữa chủ ngữ và vị ngữ
                    if 2 <= inter_len <= 6 and start_a >= 2:
                        for pre_s in range(max(0, start_a - inter_len - 2), start_a):
                            pre_words = utt_words_all[pre_s:start_a]
                            if pre_words and pre_words[0] == inter_words[0]:
                                overlap_cnt = sum(1 for w in pre_words if w in inter_words)
                                if overlap_cnt >= min(2, len(pre_words)):
                                    target_start = pre_s
                                    target_end = start_a + K
                                    ref_norm = inter_words + utt_words_all[start_b:]
                                    break

                    # 2. Kiểm tra trường hợp trước start_a có một cụm mở đầu câu nháp 1 khớp với cụm mở đầu câu chuẩn 2 nằm trong inter_words
                    # (VD: "[Và có một sự thật đấy chính là mặc dù là] [điện thoại gập đã xuất hiện] ở trên thị trường
                    #       [Và có một sự thật đấy chứ là mặc dù] [điện thoại gập đã xuất hiện] trên thị trường")
                    if target_end == start_b and K >= 4:
                        idx_a_abs = valid_indices[start_a]
                        back_steps = 0
                        while (
                            start_b - 1 - back_steps >= start_a + K
                            and idx_a_abs - 1 - back_steps >= 0
                            and keep_flags[idx_a_abs - 1 - back_steps]
                            and utt_words_all[start_b - 1 - back_steps] == normalize_text(words_list[idx_a_abs - 1 - back_steps]["word"])
                        ):
                            back_steps += 1
                        if back_steps > 0:
                            target_end = start_b - back_steps
                            extra_pre_cut_indices = list(range(idx_a_abs - back_steps, idx_a_abs))
                        elif inter_len >= 6 and start_a >= 5:
                            # Tìm vị trí đầu câu chuẩn 2 bên trong inter_words khớp >= 4 từ mở đầu với phần trước start_a
                            for b_head in range(start_a + K, start_b - 3):
                                b_open = utt_words_all[b_head:b_head + 4]
                                found_a_head = None
                                for a_head in range(max(0, start_a - (start_b - b_head) - 3), start_a - 3):
                                    if utt_words_all[a_head:a_head + 4] == b_open:
                                        found_a_head = a_head
                                        break
                                if found_a_head is not None:
                                    target_start = found_a_head
                                    target_end = b_head
                                    break
                        if target_end > start_a + K and utt_words_all[target_end - 1] in {"thì", "mà", "và", "nhưng", "còn"}:
                            target_end -= 1
                        ref_norm = utt_words_all[target_end:]

                    cut_start_vi, cut_end_vi = _expand_cut_boundaries_in_utt(
                        words_list, valid_indices, target_start, target_end, ref_words_norm=ref_norm
                    )
                    cut_end_vi = min(cut_end_vi, target_end)

                    span_words_cand = utt_words_all[cut_start_vi:cut_end_vi]
                    post_words_cand = utt_words_all[cut_end_vi:]
                    if is_parallel_or_contrastive(span_words_cand, post_words_cand):
                        continue

                    if enable_guard_words:
                        gram_text = " ".join(gram_a)
                        span_text = " ".join(span_words_cand)
                        if is_guard_phrase(gram_text, custom_guard_words) or is_guard_phrase(span_text, custom_guard_words):
                            continue

                    for abs_idx in extra_pre_cut_indices:
                        keep_flags[abs_idx] = False
                        words_list[abs_idx]["reason_cut"] = "phrase_repetition"
                    for k in range(cut_start_vi, cut_end_vi):
                        keep_flags[valid_indices[k]] = False
                        words_list[valid_indices[k]]["reason_cut"] = "phrase_repetition"
                    found_cut = True
                    changed = True
                    break
            if found_cut:
                break

        if found_cut:
            continue

        # ── PHẦN B: Quét lặp cụm từ theo Từ Thực (Meaningful K-gram, K từ 14 xuống 2) ──
        utt_meaningful = []
        map_m_to_vi = []
        for vi, wi in enumerate(utt_words_all):
            if wi not in COMMON_WORDS and len(wi) > 1:
                utt_meaningful.append(wi)
                map_m_to_vi.append(vi)

        n_meaningful = len(utt_meaningful)
        if n_meaningful < 4:
            continue

        max_k_m = min(14, n_meaningful // 2)
        for K in range(max_k_m, 1, -1):
            if found_cut:
                break
            for start_a in range(n_meaningful - 2 * K + 1):
                gram_a = tuple(utt_meaningful[start_a:start_a + K])
                gram_core = get_core_content_words(gram_a)
                if not gram_core:
                    continue

                max_m_gap = 1 if K == 2 else (2 if K == 3 else (3 if K == 4 else 10))
                for start_b in range(start_a + K, min(start_a + K + max_m_gap, n_meaningful - K + 1)):
                    gram_b = tuple(utt_meaningful[start_b:start_b + K])
                    if gram_a != gram_b:
                        continue

                    real_idx_a = map_m_to_vi[start_a]
                    end_idx_a = map_m_to_vi[start_a + K - 1] + 1
                    real_idx_b = map_m_to_vi[start_b]

                    if K == 2:
                        if real_idx_b - end_idx_a > 1:
                            continue
                        if has_sentence_punct(words_list[valid_indices[end_idx_a - 1]]["word"]):
                            continue
                    elif K == 3:
                        if real_idx_b - end_idx_a > 3:
                            continue
                    elif K == 4 and len(gram_core) <= 2:
                        if real_idx_b - end_idx_a > 2:
                            continue

                    # Mở rộng lùi đồng thời cả real_idx_a và real_idx_b nếu các hư từ ngay trước chúng giống nhau
                    while real_idx_a > 0 and real_idx_b > real_idx_a:
                        if utt_words_all[real_idx_a - 1] == utt_words_all[real_idx_b - 1]:
                            real_idx_a -= 1
                            real_idx_b -= 1
                        else:
                            break

                    t_a = words_list[valid_indices[real_idx_a]]["start"]
                    t_b = words_list[valid_indices[real_idx_b]]["start"]
                    max_span_b = 2.5 if K == 2 else (6.0 if K == 3 else (10.0 if K == 4 else 18.0))
                    if t_b - t_a > max_span_b:
                        continue

                    inter_len = real_idx_b - end_idx_a
                    inter_words = utt_words_all[end_idx_a:real_idx_b]
                    if inter_len > 2 and len(gram_core) <= 2:
                        inter_core = set(get_core_content_words(inter_words))
                        after_b_core = set(get_core_content_words(utt_words_all[real_idx_b:real_idx_b + K + inter_len + 6]))
                        if inter_core and not (inter_core & after_b_core):
                            continue

                    target_start = real_idx_a
                    target_end = real_idx_b
                    ref_norm = utt_words_all[real_idx_b:]
                    extra_pre_cut_b = []

                    # Kiểm tra trường hợp câu nháp 2 chèn thêm từ nối vào chủ ngữ (tương tự Phần A)
                    if 2 <= inter_len <= 6 and real_idx_a >= 2:
                        for pre_s in range(max(0, real_idx_a - inter_len - 2), real_idx_a):
                            pre_words = utt_words_all[pre_s:real_idx_a]
                            if pre_words and pre_words[0] == inter_words[0]:
                                overlap_cnt = sum(1 for w in pre_words if w in inter_words)
                                if overlap_cnt >= min(2, len(pre_words)):
                                    target_start = pre_s
                                    target_end = end_idx_a
                                    ref_norm = inter_words + utt_words_all[real_idx_b:]
                                    break

                    if target_end == real_idx_b and K >= 4:
                        idx_a_abs = valid_indices[real_idx_a]
                        back_steps = 0
                        while (
                            real_idx_b - 1 - back_steps >= end_idx_a
                            and idx_a_abs - 1 - back_steps >= 0
                            and keep_flags[idx_a_abs - 1 - back_steps]
                            and utt_words_all[real_idx_b - 1 - back_steps] == normalize_text(words_list[idx_a_abs - 1 - back_steps]["word"])
                        ):
                            back_steps += 1
                        if back_steps > 0:
                            target_end = real_idx_b - back_steps
                            extra_pre_cut_b = list(range(idx_a_abs - back_steps, idx_a_abs))
                        if target_end > end_idx_a and utt_words_all[target_end - 1] in {"thì", "mà", "và", "nhưng", "còn"}:
                            target_end -= 1
                        ref_norm = utt_words_all[target_end:]

                    # Tìm ranh giới trước target_start nếu có khoảng nghỉ >= 0.20s
                    cut_start_vi = target_start
                    for k in range(target_start - 1, max(-1, target_start - 6), -1):
                        if k == 0 and all(w in CLAUSE_LEAD_WORDS or w in COMMON_WORDS for w in utt_words_all[:target_start]):
                            cut_start_vi = 0
                            break
                        gap = words_list[valid_indices[k + 1]]["start"] - words_list[valid_indices[k]]["end"]
                        if gap >= 0.20 or has_sentence_punct(words_list[valid_indices[k]]["word"]):
                            if all(w in CLAUSE_LEAD_WORDS or w in COMMON_WORDS for w in utt_words_all[k + 1:target_start]):
                                cut_start_vi = k + 1
                            break

                    cut_start_vi, cut_end_vi = _expand_cut_boundaries_in_utt(
                        words_list, valid_indices, cut_start_vi, target_end, ref_words_norm=ref_norm
                    )
                    cut_end_vi = min(cut_end_vi, target_end)

                    span_words_cand = utt_words_all[cut_start_vi:cut_end_vi]
                    post_words_cand = utt_words_all[cut_end_vi:]
                    if is_parallel_or_contrastive(span_words_cand, post_words_cand):
                        continue

                    if enable_guard_words:
                        gram_text = " ".join(gram_a)
                        span_text = " ".join(span_words_cand)
                        if is_guard_phrase(gram_text, custom_guard_words) or is_guard_phrase(span_text, custom_guard_words):
                            continue

                    for abs_idx in extra_pre_cut_b:
                        keep_flags[abs_idx] = False
                        words_list[abs_idx]["reason_cut"] = "phrase_repetition"
                    for k in range(cut_start_vi, cut_end_vi):
                        keep_flags[valid_indices[k]] = False
                        words_list[valid_indices[k]]["reason_cut"] = "phrase_repetition"
                    found_cut = True
                    changed = True
                    break
            if found_cut:
                break

    return changed


def sweep_orphan_words(words_list, keep_flags):
    """
    Hậu kiểm thông minh (dùng cho cả AI Local và sau khi nhận kết quả từ AI Cloud):
    Quét và dọn sạch các hư từ mồ côi (1-2 chữ như 'Về', 'thì', 'mà', 'này', 'với', 'là')
    bị kẹt lại ngay trước hoặc ngay sau một cụm từ bị cắt (phrase_repetition).
    """
    n = len(words_list)
    if n == 0:
        return

    norm_words = [normalize_text(w["word"]) for w in words_list]

    # 1. Nếu ngay trước một vùng bị cắt (keep=False) có 1-2 hư từ mở đầu mệnh đề ('về', 'thì', 'mà', 'với', 'cho', 'các'...)
    # mà phía trước hư từ đó là khoảng lặng (>= 0.25s), dấu ngắt câu, hoặc đầu video, hoặc vùng đã cắt -> cắt luôn hư từ mồ côi đó!
    for _ in range(2):
        i = 0
        while i < n:
            if not keep_flags[i]:
                # Tìm biên trái của vùng cắt hiện tại
                cut_left = i
                # Kiểm tra 1..2 từ được giữ lại ngay bên trái cut_left
                for span in (1, 2):
                    cand_start = cut_left - span
                    if cand_start < 0:
                        continue
                    if not all(keep_flags[k] for k in range(cand_start, cut_left)):
                        continue
                    cand_norms = norm_words[cand_start:cut_left]
                    # Kiểm tra xem có phải toàn hư từ đầu câu / từ nối không
                    if all(w in CLAUSE_LEAD_WORDS or w in COMMON_WORDS for w in cand_norms):
                        # Kiểm tra ranh giới bên trái của cand_start
                        is_left_boundary = False
                        if cand_start == 0:
                            is_left_boundary = True
                        elif not keep_flags[cand_start - 1]:
                            is_left_boundary = True
                        else:
                            gap_left = words_list[cand_start]["start"] - words_list[cand_start - 1]["end"]
                            if gap_left >= 0.22 or has_sentence_punct(words_list[cand_start - 1]["word"]):
                                is_left_boundary = True

                        # Hoặc nếu từ cand_norms khớp chính xác với từ ngay sau vùng cắt (bản chuẩn giữ lại)
                        cut_right = cut_left
                        while cut_right < n and not keep_flags[cut_right]:
                            cut_right += 1
                        if cut_right + span <= n and norm_words[cut_right:cut_right + span] == cand_norms:
                            is_left_boundary = True

                        if is_left_boundary:
                            for k in range(cand_start, cut_left):
                                keep_flags[k] = False
                                words_list[k]["reason_cut"] = "phrase_repetition"
                # Nhảy qua vùng cắt hiện tại
                while i < n and not keep_flags[i]:
                    i += 1
            else:
                i += 1

        # 2. Kiểm tra biên phải của vùng cắt: nếu ngay sau vùng cắt là 1 hư từ đuôi ('này', 'đó', 'là', 'thì', 'mà')
        # rồi đến khoảng lặng (>= 0.25s) hoặc vùng cắt khác -> cắt luôn từ mồ côi đó!
        i = 0
        while i < n:
            if not keep_flags[i]:
                while i < n and not keep_flags[i]:
                    i += 1
                # i đang là từ đầu tiên được giữ lại ngay sau vùng cắt
                if i < n and keep_flags[i]:
                    w_norm = norm_words[i]
                    if w_norm in CLAUSE_TAIL_ORPHAN_WORDS:
                        is_right_boundary = False
                        if i == n - 1:
                            is_right_boundary = True
                        elif not keep_flags[i + 1]:
                            is_right_boundary = True
                        else:
                            gap_right = words_list[i + 1]["start"] - words_list[i]["end"]
                            if gap_right >= 0.25 or has_sentence_punct(words_list[i]["word"]):
                                # Đảm bảo từ i gắn liền với cụm vừa bị cắt bên trái (gap < 0.20s)
                                gap_to_cut = words_list[i]["start"] - words_list[i - 1]["end"]
                                if gap_to_cut < 0.20:
                                    is_right_boundary = True
                        if is_right_boundary:
                            keep_flags[i] = False
                            words_list[i]["reason_cut"] = "phrase_repetition"
            else:
                i += 1


def build_keep_segments(words_list, keep_flags, video_duration, padding=0.25, silence_threshold=1.0):
    """
    Tính toán danh sách keep_segments chuẩn xác từ keep_flags,
    CÓ CHẶN BIÊN (limit_start, limit_end) để padding không bao giờ tràn vào các từ đã bị cắt!
    """
    groups = []
    current_group = []

    for i, w in enumerate(words_list):
        if not keep_flags[i]:
            if current_group:
                groups.append(current_group)
                current_group = []
        else:
            if not current_group:
                current_group.append(i)
            else:
                prev_w = words_list[current_group[-1]]
                gap = w["start"] - prev_w["end"]
                if gap > silence_threshold:
                    groups.append(current_group)
                    current_group = [i]
                else:
                    current_group.append(i)

    if current_group:
        groups.append(current_group)

    keep_segments = []
    for g_idx, g in enumerate(groups):
        first_w = words_list[g[0]]
        last_w = words_list[g[-1]]

        limit_start = keep_segments[-1]["end"] if keep_segments else 0.0
        first_idx = g[0]
        has_preceding_cut = False
        if first_idx > 0:
            for idx in range(first_idx - 1, -1, -1):
                if not keep_flags[idx]:
                    has_preceding_cut = True
                    prev_cut_w = words_list[idx]
                    gap_before = first_w["start"] - prev_cut_w["end"]
                    first_dur = max(0.0, first_w["end"] - first_w["start"])
                    if gap_before >= 0.10:
                        # Đã có khoảng lặng giữa từ bị cắt và từ giữ lại: tránh đuôi âm của từ bị cắt
                        cut_tail_guard = min(0.10, max(0.04, gap_before * 0.35))
                        limit_start = max(limit_start, prev_cut_w["end"] + cut_tail_guard)
                    elif first_dur >= 0.30:
                        # Whisper gộp đuôi âm của từ bị cắt phía trước + khoảng nghỉ vào đầu từ giữ lại (first_dur >= 0.30s)
                        skip_leaked_tail = min(0.14, (first_dur - 0.18) * 0.55)
                        limit_start = max(limit_start, first_w["start"] + skip_leaked_tail)
                    else:
                        # Nói liền mạch: bắt đầu ngay tại ranh giới first_w["start"], không lùi vào từ đã bị cắt
                        limit_start = max(limit_start, first_w["start"])
                    break

        if has_preceding_cut:
            head_pad = min(padding, 0.12)
            seg_start = max(limit_start, first_w["start"] - head_pad)
        else:
            seg_start = max(limit_start, first_w["start"] - padding)
            if seg_start > first_w["start"]:
                seg_start = first_w["start"]

        limit_end = video_duration
        last_idx = g[-1]
        has_following_cut = False
        if last_idx < len(words_list) - 1:
            for idx in range(last_idx + 1, len(words_list)):
                if not keep_flags[idx]:
                    has_following_cut = True
                    cut_w = words_list[idx]
                    gap_after = cut_w["start"] - last_w["end"]
                    cut_dur = max(0.0, cut_w["end"] - cut_w["start"])
                    if gap_after < 0.08:
                        # Whisper thường đặt last_w["end"] sớm 60-120ms và gộp đuôi âm của last_w + khoảng nghỉ vào đầu cut_w
                        # Giữ thêm khoảng đệm ngắn (tail_grace) để chữ cuối trước vết cắt được phát âm trọn vẹn
                        if cut_dur >= 0.28:
                            slack = cut_dur - 0.18
                            tail_grace = min(0.20, max(0.09, slack * 0.65))
                        else:
                            tail_grace = min(0.075, max(0.045, cut_dur * 0.35))
                        safe_cut_start = min(cut_w["end"] - 0.08, cut_w["start"] + tail_grace)
                        limit_end = min(limit_end, max(last_w["end"] + 0.045, safe_cut_start))
                    else:
                        # Đã có khoảng trống giữa last_w và cut_w: giữ khoảng đệm tự nhiên trước cut_w (chừa 0.015s an toàn)
                        limit_end = min(limit_end, max(last_w["end"] + 0.045, cut_w["start"] - 0.015))
                    break

        if g_idx < len(groups) - 1:
            next_first_w = words_list[groups[g_idx + 1][0]]
            limit_end = min(limit_end, next_first_w["start"])

        tail_pad = max(padding, 0.18) if has_following_cut else padding
        seg_end = min(limit_end, last_w["end"] + tail_pad)
        if seg_end < last_w["end"]:
            seg_end = last_w["end"]

        if seg_end > seg_start:
            keep_segments.append({
                "start": round(seg_start, 3),
                "end": round(seg_end, 3)
            })

    return keep_segments


class NLPProcessor:
    def __init__(self, filler_words=None):
        self.custom_fillers = set()
        if filler_words:
            if isinstance(filler_words, str):
                parsed = [normalize_text(x) for x in re.split(r"[,;]+", filler_words) if normalize_text(x)]
            else:
                parsed = [normalize_text(str(x)) for x in filler_words if normalize_text(str(x))]
            self.custom_fillers = set(parsed)
        self.filler_words = PURE_HESITATION_FILLERS | CONTEXT_DISCOURSE_PARTICLES | self.custom_fillers

    def process_transcript(self, words_list, video_duration, settings):
        silence_threshold = settings.get("silence_threshold", 1.0)
        padding = settings.get("padding", 0.25)
        remove_fillers = settings.get("remove_fillers", True)
        remove_word_repetitions = settings.get("remove_word_repetitions", True)
        remove_phrase_repetitions = settings.get("remove_phrase_repetitions", True)
        enable_guard_words = settings.get("enable_guard_words", True)
        custom_guard_words = set(settings.get("custom_guard_words", []))

        if not words_list:
            return [], []

        n_words = len(words_list)
        keep_flags = [True] * n_words

        # ── BƯỚC 1: Từ đệm (fillers) có phân biệt ngữ cảnh âm học ──────────────
        if remove_fillers:
            for i, w in enumerate(words_list):
                norm = normalize_text(w["word"])
                if not norm:
                    continue
                if norm in PURE_HESITATION_FILLERS or norm in self.custom_fillers:
                    keep_flags[i] = False
                    w["reason_cut"] = "filler"
                elif norm in CONTEXT_DISCOURSE_PARTICLES:
                    gap_before = (w["start"] - words_list[i - 1]["end"]) if i > 0 else 9.9
                    gap_after = (words_list[i + 1]["start"] - w["end"]) if i < n_words - 1 else 9.9
                    w_dur = max(0.0, float(w.get("end", 0.0)) - float(w.get("start", 0.0)))

                    # Bảo vệ tiểu từ kết thúc câu nói trôi chảy ("đáng tiền nhỉ?", "thử xem nhá.")
                    if norm in {"nhỉ", "nhá", "nè", "dạ", "vâng"} and i > 0 and gap_before < 0.14 and (
                        gap_after >= 0.20 or has_sentence_punct(w["word"])
                    ):
                        continue

                    # Chỉ cắt tiểu từ nếu đứng cô lập giữa hai khoảng nghỉ hoặc bị kéo dài ấp úng
                    is_isolated = gap_before >= 0.16 and gap_after >= 0.16
                    is_stretched_stall = gap_before >= 0.18 and w_dur >= 0.34 and gap_after >= 0.08
                    if is_isolated or is_stretched_stall:
                        keep_flags[i] = False
                        w["reason_cut"] = "filler"

        # ── BƯỚC 2: Lặp từ đơn liền kề ("mình mình") ─────────────────────────
        if remove_word_repetitions:
            i = 0
            while i < n_words - 1:
                if not keep_flags[i]:
                    i += 1
                    continue
                j = i + 1
                while j < n_words:
                    if not keep_flags[j]:
                        j += 1
                        continue
                    gap = words_list[j]["start"] - words_list[i]["end"]
                    if gap > 0.8:
                        break
                    w_i_norm = normalize_text(words_list[i]["word"])
                    w_j_norm = normalize_text(words_list[j]["word"])
                    if w_i_norm == w_j_norm and w_i_norm:
                        pair = f"{w_i_norm} {w_j_norm}"
                        # Bảo vệ trường hợp đại từ kết thúc mệnh đề trước (có dấu câu hoặc đi sau giới từ/sở hữu như "với tôi, tôi...", "cá nhân tôi. Tôi...")
                        is_boundary_pronoun = (
                            has_sentence_punct(words_list[i]["word"])
                            or (
                                w_i_norm in {"tôi", "mình", "bạn", "nó", "họ", "ta", "em", "anh"}
                                and i > 0
                                and normalize_text(words_list[i - 1]["word"]) in {"của", "với", "cho", "về", "nhân", "thân", "chúng", "bọn"}
                            )
                        )
                        if (enable_guard_words and is_guard_phrase(pair, custom_guard_words)) or is_boundary_pronoun:
                            pass
                        else:
                            keep_flags[i] = False
                            words_list[i]["reason_cut"] = "word_repetition"
                    break
                i += 1

        # ── BƯỚC 3: Phát hiện câu lặp — Vòng lặp đa vòng quét (Multi-Pass) ──
        if remove_phrase_repetitions:
            MAX_PASSES = 6
            for _ in range(MAX_PASSES):
                changed_intra = _intra_pass(
                    words_list, keep_flags,
                    enable_guard_words=enable_guard_words,
                    custom_guard_words=custom_guard_words
                )
                changed_retake = _retake_pass(
                    words_list, keep_flags,
                    enable_guard_words=enable_guard_words,
                    custom_guard_words=custom_guard_words
                )
                if not changed_retake and not changed_intra:
                    break

            # ── BƯỚC 3.5: Quét dọn các từ nối mồ côi ('Về', 'thì', 'mà', 'này'...) ──
            sweep_orphan_words(words_list, keep_flags)

        # Cập nhật trạng thái keep
        for i, w in enumerate(words_list):
            w["keep"] = keep_flags[i]

        # ── BƯỚC 4: Gom nhóm → Keep Segments (chặn biên chống tràn padding) ──
        keep_segments = build_keep_segments(
            words_list, keep_flags, video_duration,
            padding=padding, silence_threshold=silence_threshold
        )

        return words_list, keep_segments
