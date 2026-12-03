import os
import sys
import json
import glob
import urllib.request
import urllib.error
import re
import difflib

from nlp_processor import (
    NLPProcessor,
    normalize_text,
    get_meaningful_words,
    get_core_content_words,
    words_fuzzy_match,
    is_parallel_or_contrastive,
    is_guard_phrase,
    sweep_orphan_words,
    build_keep_segments,
    CLAUSE_LEAD_WORDS,
    CLAUSE_TAIL_ORPHAN_WORDS,
    COMMON_WORDS,
    has_sentence_punct
)


def discover_saved_gemini_keys():
    """
    Tự động tìm kiếm Gemini API Key đã lưu trong Local Storage của ứng dụng Electron
    (phòng trường hợp người dùng đã nhập Key ở tab B-Roll hoặc quên chuyển chế độ ở tab Auto Cut).
    """
    found_keys = []
    try:
        appdata = os.environ.get("APPDATA", "")
        if not appdata:
            return []
        leveldb_dir = os.path.join(appdata, "auto-cut-video", "Local Storage", "leveldb")
        if not os.path.isdir(leveldb_dir):
            return []

        for fpath in sorted(glob.glob(os.path.join(leveldb_dir, "*")), key=os.path.getmtime, reverse=True):
            if not os.path.isfile(fpath) or fpath.endswith("LOCK"):
                continue
            try:
                with open(fpath, "rb") as f:
                    raw = f.read().decode("latin1", errors="ignore")
                matches = re.findall(r"AIzaSy[0-9A-Za-z\-_]{33}", raw)
                for k in reversed(matches):
                    if k not in found_keys:
                        found_keys.append(k)
            except Exception:
                continue
    except Exception:
        pass
    return found_keys


def detect_ollama_llm_model(preferred_model=""):
    """Kiểm tra xem trên máy có Ollama Local LLM (vd: gemma4, qwen2.5, llama3) đang chạy không."""
    try:
        req = urllib.request.Request("http://localhost:11434/api/tags")
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
            text_models = [m for m in models if "vl" not in m.lower() and "embed" not in m.lower()]
            pref_clean = (preferred_model or "").strip().lower()
            if pref_clean and pref_clean != "auto":
                for m in text_models:
                    if m.lower() == pref_clean or pref_clean in m.lower():
                        return m
            # Ưu tiên các model text/reasoning mạnh như gemma4, qwen2.5, llama3
            for pref in ("gemma4", "qwen2.5", "qwen3", "llama3", "deepseek", "mistral"):
                for m in text_models:
                    if pref in m.lower():
                        return m
            return text_models[0] if text_models else None
    except Exception:
        return None


def _snap_llm_cut_boundaries(words_list, keep_flags, enable_guard_words=True, custom_guard_words=None):
    """
    Đồng bộ biên cắt giữa AI Cloud (LLM) và cấu trúc ngữ pháp Tiếng Việt (AI Local):
    1. Nếu LLM cắt thiếu 1-2 từ đầu câu nháp (VD: cắt 'mặt cơ bản...' nhưng để lại chữ 'Về',
       hoặc cắt 'với phần mềm...' nhưng để lại chữ 'thì'), tự động mở rộng biên cắt lùi về đầu mệnh đề.
    2. Bảo vệ các từ láy / điệp từ tu từ trong Guard Words.
    3. Quét sạch các từ nối mồ côi kẹt giữa hai khoảng lặng hoặc hai vùng cắt.
    """
    n = len(words_list)
    if n == 0:
        return

    norm_words = [normalize_text(w["word"]) for w in words_list]

    # Bước 1: Mở rộng biên trái/phải của mọi chuỗi từ bị đánh dấu keep=False liên tiếp
    i = 0
    while i < n:
        if not keep_flags[i]:
            start_cut = i
            while i < n and not keep_flags[i]:
                i += 1
            end_cut = i  # [start_cut, end_cut) đang bị cắt

            # Nhìn sang câu chuẩn ngay sau end_cut (nếu có) để đối chiếu từ đầu
            ref_head = norm_words[end_cut:min(n, end_cut + 6)]
            ref_head_alt = (
                ref_head[1:]
                if (len(ref_head) > 2 and ref_head[0] in {"thì", "mà", "và", "nhưng", "còn"})
                else ref_head
            )

            # Kiểm tra nếu ngay trước start_cut là một cụm mở đầu 1..5 từ khớp nguyên văn với đầu câu chuẩn phía sau
            # (VD: "[Đây sẽ không phải] | là một cái video..." khớp với "thì [đây sẽ không phải] là một cái video...")
            for span in (5, 4, 3, 2, 1):
                if start_cut >= span and all(keep_flags[start_cut - span:start_cut]):
                    pre_span = norm_words[start_cut - span:start_cut]
                    if (
                        (len(ref_head) >= span and pre_span == ref_head[:span])
                        or (len(ref_head_alt) >= span and pre_span == ref_head_alt[:span])
                    ):
                        for k in range(start_cut - span, start_cut):
                            keep_flags[k] = False
                            words_list[k]["reason_cut"] = "phrase_repetition"
                        start_cut -= span
                        break

            # Mở rộng lùi sang trái nếu từ ngay trước start_cut:
            # (a) Khớp với từ đầu của cụm chuẩn ngay sau vùng cắt (ref_head), HOẶC
            # (b) Là hư từ mở đầu mệnh đề ('về', 'thì', 'mà', 'với', 'cho', 'các', 'và', 'nhưng'...)
            #     nằm ngay sau khoảng nghỉ >= 0.15s hoặc dấu câu.
            while start_cut > 0 and keep_flags[start_cut - 1]:
                prev_w = norm_words[start_cut - 1]
                prev_idx = start_cut - 1

                # Kiểm tra nếu prev_w khớp với từ mở đầu của câu chuẩn phía sau
                if (ref_head and prev_w == ref_head[0]) or (ref_head_alt and prev_w == ref_head_alt[0]):
                    keep_flags[prev_idx] = False
                    words_list[prev_idx]["reason_cut"] = "phrase_repetition"
                    start_cut -= 1
                    continue

                if prev_w in CLAUSE_LEAD_WORDS or prev_w in COMMON_WORDS:
                    if prev_idx == 0:
                        keep_flags[prev_idx] = False
                        words_list[prev_idx]["reason_cut"] = "phrase_repetition"
                        start_cut -= 1
                        continue
                    gap_before = words_list[prev_idx]["start"] - words_list[prev_idx - 1]["end"]
                    punct_before = has_sentence_punct(words_list[prev_idx - 1]["word"])
                    if gap_before >= 0.15 or punct_before or not keep_flags[prev_idx - 1]:
                        keep_flags[prev_idx] = False
                        words_list[prev_idx]["reason_cut"] = "phrase_repetition"
                        start_cut -= 1
                        continue
                break
        else:
            i += 1

    # Bước 2: Chạy bộ quét từ mồ côi chuẩn hóa
    sweep_orphan_words(words_list, keep_flags)

    # Bước 3: Khôi phục Guard Words nếu bị LLM cắt nhầm từ láy 2 từ đơn lẻ
    if enable_guard_words:
        i = 0
        while i < n - 1:
            if not keep_flags[i] and keep_flags[i + 1]:
                pair = f"{norm_words[i]} {norm_words[i + 1]}"
                if norm_words[i] == norm_words[i + 1] and is_guard_phrase(pair, custom_guard_words):
                    keep_flags[i] = True
                    words_list[i].pop("reason_cut", None)
            i += 1


class LLMProcessor:
    """
    Bộ xử lý Hybrid AI (Kết hợp AI Local NLP + AI Cloud Gemini/OpenAI + Fallback Ollama Local LLM).
    """

    def __init__(self, api_key="", engine="gemini", model="gemini-2.5-flash", custom_prompt=""):
        self.raw_api_key = (api_key or "").strip()
        self.engine = (engine or "gemini").lower().strip()
        if self.engine == "local":
            self.model = (model or "").strip()
            self.api_keys = []
            self.api_key = ""
        else:
            self.model = model.strip() if model else ("gemini-2.5-flash" if self.engine == "gemini" else "gpt-4o-mini")
            raw_keys = [re.sub(r'["\'\s]', '', k) for k in re.split(r'[,;\n\r]+', self.raw_api_key) if re.sub(r'["\'\s]', '', k)]
            if self.engine == "gemini":
                if not raw_keys:
                    raw_keys = discover_saved_gemini_keys()
                else:
                    for saved_k in discover_saved_gemini_keys():
                        if saved_k not in raw_keys:
                            raw_keys.append(saved_k)
            self.api_keys = list(dict.fromkeys(raw_keys))
            self.api_key = self.api_keys[0] if self.api_keys else ""
        self.custom_prompt = (custom_prompt or "").strip()

    def process_with_llm(self, words_list, video_duration, settings, progress_callback=None):
        """
        Thực thi quy trình HYBRID AI (AI Local + AI Cloud):
        1. Chạy AI Local (NLPProcessor nâng cấp) để bắt nhanh 100% từ đệm, lặp từ đơn, lặp nguyên câu
           và các mẫu câu nháp rõ ràng về mặt cấu trúc.
        2. Gửi văn bản kèm đánh dấu khoảng lặng [LẶNG Xs] và gợi ý của AI Local lên AI Cloud (Gemini / OpenAI)
           (hoặc Ollama Local LLM nếu không có mạng/API Key) để phân tích ngữ nghĩa sâu: bắt các đoạn nói vấp
           đổi cách diễn đạt nhiều lần (semantic retakes).
        3. Hợp nhất kết quả (Hybrid Fusion) và chạy thuật toán Snap biên mệnh đề để không bao giờ để sót
           từ đầu câu ('Về', 'thì', 'mà'...) hay tràn padding.
        """
        if not words_list:
            return words_list, []

        # ── GIAI ĐOẠN 1: AI LOCAL PRE-ANALYSIS (NLPProcessor Nâng Cấp) ──
        if progress_callback:
            progress_callback("Giai đoạn 1/3 [AI Local]: Phân tích cấu trúc câu, khoảng lặng & lặp từ...", progress=58)

        filler_words = settings.get("custom_filler_words", None)
        nlp = NLPProcessor(filler_words=filler_words)
        local_words, local_keep_segments = nlp.process_transcript(
            words_list=[dict(w) for w in words_list],
            video_duration=video_duration,
            settings=settings
        )

        # Lưu kết quả AI Local làm nền tảng (Baseline)
        keep_flags = [w.get("keep", True) for w in local_words]
        reasons = {idx: w.get("reason_cut", "phrase_repetition") for idx, w in enumerate(local_words) if not w.get("keep", True)}

        # Kiểm tra nguồn AI ngữ nghĩa sâu (tôn trọng tuyệt đối chế độ Local Offline)
        if self.engine == "local":
            has_cloud_key = False
            ollama_model = detect_ollama_llm_model(self.model)
            if not ollama_model:
                if progress_callback:
                    progress_callback("Hoàn tất phân tích 100% Offline bằng AI Local nâng cấp (không gửi dữ liệu lên Cloud).", progress=90)
                return local_words, local_keep_segments
        else:
            has_cloud_key = bool(self.api_keys) if self.engine == "gemini" else bool(self.api_key)
            ollama_model = None
            if not has_cloud_key:
                ollama_model = detect_ollama_llm_model(self.model)
                if not ollama_model:
                    if progress_callback:
                        progress_callback("Hoàn tất phân tích bằng AI Local nâng cấp (không tìm thấy Cloud API Key).", progress=90)
                    return local_words, local_keep_segments

        # ── GIAI ĐOẠN 2: AI CLOUD / LLM SEMANTIC DISFLUENCY ANALYSIS ──
        if progress_callback:
            if has_cloud_key:
                engine_label = f"Google Gemini Cloud ({self.model})" if self.engine == "gemini" else f"OpenAI Cloud ({self.model})"
            else:
                engine_label = f"Ollama Local LLM ({ollama_model})"
            progress_callback(f"Giai đoạn 2/3 [AI Hybrid]: Đang phân tích ngữ cảnh câu nháp với {engine_label}...", progress=68)

        try:
            # Chia nhỏ transcript thành các đoạn (chunks) tối đa 550 từ (gối đầu 60 từ)
            # để LLM luôn đọc kỹ từng câu và không bao giờ bị tràn token đầu ra.
            CHUNK_SIZE = 550
            OVERLAP = 60
            n_words = len(words_list)
            llm_cut_map = {}
            all_cut_spans = []
            all_restore_ids = set()
            all_word_fixes = {}

            chunk_starts = list(range(0, n_words, CHUNK_SIZE - OVERLAP))
            for c_idx, start_idx in enumerate(chunk_starts):
                end_idx = min(n_words, start_idx + CHUNK_SIZE)
                chunk_res = self._analyze_chunk_with_llm(
                    words_list=words_list,
                    local_keep_flags=keep_flags,
                    start_idx=start_idx,
                    end_idx=end_idx,
                    has_cloud_key=has_cloud_key,
                    ollama_model=ollama_model
                )
                if isinstance(chunk_res, dict) and "cut_map" in chunk_res:
                    llm_cut_map.update(chunk_res.get("cut_map", {}))
                    all_cut_spans.extend(chunk_res.get("cut_spans", []))
                    all_restore_ids.update(chunk_res.get("restore_ids", set()))
                    all_word_fixes.update(chunk_res.get("word_fixes", {}))
                elif isinstance(chunk_res, dict):
                    llm_cut_map.update(chunk_res)
                if end_idx >= n_words:
                    break

            # ── GIAI ĐOẠN 3: HỢP NHẤT HYBRID (AI LOCAL + AI CLOUD) & SNAP BIÊN MỆNH ĐỀ ──
            if progress_callback:
                progress_callback("Giai đoạn 3/3 [Hybrid Fusion]: Đồng bộ biên cắt AI Cloud + AI Local & khử từ mồ côi...", progress=88)

            # 3.0. Hỗ trợ 2 chiều:
            # - Khôi phục những đoạn AI Local lỡ cắt oan nếu LLM chỉ định qua restore_ranges
            # - Chuẩn hóa từ bị Whisper nghe sai tên thương hiệu/thuật ngữ qua word_fixes (giữ nguyên dấu câu & timestamp)
            for r_idx in all_restore_ids:
                if 0 <= r_idx < n_words and not keep_flags[r_idx] and reasons.get(r_idx) == "phrase_repetition":
                    keep_flags[r_idx] = True
                    reasons.pop(r_idx, None)

            for f_idx, fixed_w in all_word_fixes.items():
                if 0 <= f_idx < n_words and isinstance(fixed_w, str):
                    fw = fixed_w.strip()
                    if 1 <= len(fw) <= 32 and len(fw.split()) <= 3:
                        orig_w = str(words_list[f_idx].get("word", ""))
                        m_punct = re.search(r"([.,?!:;…]+)$", orig_w.strip())
                        if m_punct and not re.search(r"[.,?!:;…]$", fw):
                            fw = fw + m_punct.group(1)
                        words_list[f_idx]["word"] = fw

            # Bảo vệ chống cắt lố (Anti-Overcut Guard):
            local_kept_flags = list(keep_flags)

            for idx, reason in llm_cut_map.items():
                if 0 <= idx < n_words and idx not in all_restore_ids:
                    keep_flags[idx] = False
                    reasons[idx] = reason

            norm_all = [normalize_text(w["word"]) for w in words_list]
            valid_fillers = nlp.filler_words

            # 3A. Bảo vệ các liên từ ngữ pháp thông thường ('thì', 'mà', 'và', 'là'...) không bị LLM đánh dấu nhầm là 'filler' đơn lẻ giữa câu
            for idx_f in range(1, n_words - 1):
                if local_kept_flags[idx_f] and not keep_flags[idx_f] and reasons.get(idx_f) == "filler":
                    if keep_flags[idx_f - 1] and keep_flags[idx_f + 1] and norm_all[idx_f] not in valid_fillers:
                        keep_flags[idx_f] = True
                        reasons.pop(idx_f, None)

            # 3B. Chống nuốt cả câu nháp lần 1 lẫn câu chốt lần 2 trong cùng 1 vùng cắt (Double-Take Swallow Guard):
            # Nếu một vùng bị đánh dấu keep=False liên tiếp [seg_s, seg_e) chứa cả 2 lần lặp của cùng một mệnh đề (K >= 4)
            # và mệnh đề đó KHÔNG còn xuất hiện ở phần văn bản được giữ lại phía sau seg_e,
            # tự động tách vùng cắt: chỉ cắt Lần 1 (kể cả cụm mở đầu trước seg_s) và KHÔI PHỤC hoàn toàn Lần 2!
            idx_scan = 0
            while idx_scan < n_words:
                if not keep_flags[idx_scan]:
                    seg_s = idx_scan
                    while idx_scan < n_words and not keep_flags[idx_scan]:
                        idx_scan += 1
                    seg_e = idx_scan
                    seg_len = seg_e - seg_s
                    if seg_len >= 10:
                        split_done = False
                        max_k_dup = min(18, seg_len // 2)
                        for K in range(max_k_dup, 3, -1):
                            if split_done:
                                break
                            for p1 in range(seg_s, seg_e - 2 * K + 1):
                                gram = norm_all[p1:p1 + K]
                                if len(get_meaningful_words(gram)) < 2:
                                    continue
                                for p2 in range(p1 + K, seg_e - K + 1):
                                    if norm_all[p2:p2 + K] == gram:
                                        # Kiểm tra xem gram có còn xuất hiện trong phần được giữ lại phía sau seg_e không
                                        appears_after = False
                                        for pa in range(seg_e, min(n_words - K + 1, seg_e + 55)):
                                            if norm_all[pa:pa + K] == gram and keep_flags[pa]:
                                                appears_after = True
                                                break
                                        if not appears_after:
                                            back = 0
                                            while (
                                                p2 - 1 - back >= p1 + K
                                                and p1 - 1 - back >= 0
                                                and norm_all[p2 - 1 - back] == norm_all[p1 - 1 - back]
                                            ):
                                                back += 1
                                            take1_start = p1 - back
                                            take2_start = p2 - back
                                            if take2_start > p1 + K and norm_all[take2_start - 1] in {"thì", "mà", "và", "nhưng", "còn"}:
                                                take2_start -= 1
                                            for k in range(take1_start, take2_start):
                                                keep_flags[k] = False
                                                reasons[k] = "phrase_repetition"
                                            for k in range(take2_start, seg_e):
                                                keep_flags[k] = True
                                                reasons.pop(k, None)
                                            split_done = True
                                            break
                                if split_done:
                                    break
                else:
                    idx_scan += 1

            # 3C. Kiểm tra các đoạn mà AI Local GIỮ LẠI (local_kept_flags=True) nhưng LLM lại CẮT (keep_flags=False):
            # Nếu đoạn đó dài >= 4 từ và ngay trước nó AI Local đã cắt các câu nháp có cùng tiền tố (kể cả khi lệch 1-2 liên từ đầu câu như 'thì'),
            # và KHÔNG còn xuất hiện ở phía sau -> khôi phục lại câu chuẩn đó!
            idx_scan = 0
            while idx_scan < n_words:
                if local_kept_flags[idx_scan] and not keep_flags[idx_scan]:
                    seg_s = idx_scan
                    while idx_scan < n_words and local_kept_flags[idx_scan] and not keep_flags[idx_scan]:
                        idx_scan += 1
                    seg_e = idx_scan  # [seg_s, seg_e) được AI Local giữ nhưng LLM cắt
                    seg_len = seg_e - seg_s
                    if seg_len >= 4:
                        restored = False
                        for offset in (0, 1, 2):
                            if seg_s + offset + 3 > seg_e:
                                continue
                            head_3 = norm_all[seg_s + offset:seg_s + offset + 3]
                            appeared_before_in_cuts = False
                            for p in range(max(0, seg_s - 50), seg_s - 2):
                                if norm_all[p:p + 3] == head_3 and (not local_kept_flags[p] or not keep_flags[p]):
                                    appeared_before_in_cuts = True
                                    break
                            appears_after_in_kept = False
                            for p in range(seg_e, min(n_words - 2, seg_e + 50)):
                                if norm_all[p:p + 3] == head_3 and keep_flags[p]:
                                    appears_after_in_kept = True
                                    break
                            if appeared_before_in_cuts and not appears_after_in_kept:
                                for k in range(seg_s, seg_e):
                                    keep_flags[k] = True
                                    reasons.pop(k, None)
                                restored = True
                                break

                        # 3D. Hậu kiểm câu nháp ngữ nghĩa (Semantic Retake Verification):
                        # Hỗ trợ cả câu nháp lặp từ vựng lẫn câu nháp ĐỔI CÁCH DIỄN ĐẠT (paraphrase retake)
                        # miễn là LLM chỉ định rõ replaced_by_id tin cậy (>= 0.80) ngay phía sau và KHÔNG phải câu đối lập.
                        if not restored and seg_len >= 4:
                            seg_words = norm_all[seg_s:seg_e]
                            seg_core = get_core_content_words(seg_words)
                            near_limit = max(16, int(seg_len * 1.4))
                            kept_after = []
                            k_ptr = seg_e
                            while k_ptr < n_words and len(kept_after) < near_limit:
                                if keep_flags[k_ptr]:
                                    kept_after.append(norm_all[k_ptr])
                                k_ptr += 1

                            # Tìm thông tin replaced_by_id & confidence do LLM trả về cho khoảng [seg_s, seg_e)
                            matched_span_meta = None
                            for sp in all_cut_spans:
                                if not (sp["end_id"] < seg_s or sp["start_id"] >= seg_e):
                                    matched_span_meta = sp
                                    break
                            rep_id = matched_span_meta.get("replaced_by_id") if matched_span_meta else None
                            rep_conf = float(matched_span_meta.get("confidence", 0.0) or 0.0) if matched_span_meta else 0.0
                            has_verified_replacement = (
                                rep_id is not None
                                and seg_e <= rep_id < min(n_words, seg_e + 45)
                                and keep_flags[rep_id]
                                and rep_conf >= 0.80
                            )

                            # Nếu là cấu trúc song song / đối lập -> khôi phục ngay lập tức!
                            if is_parallel_or_contrastive(seg_words, kept_after):
                                for k in range(seg_s, seg_e):
                                    keep_flags[k] = True
                                    reasons.pop(k, None)
                            elif len(seg_core) >= 2 or has_verified_replacement:
                                after_core = get_core_content_words(kept_after)
                                canon_seg_core = []
                                for sc in seg_core:
                                    rep_sc = next((ac for ac in after_core if words_fuzzy_match(sc, ac, allow_prefix=True)), sc)
                                    canon_seg_core.append(rep_sc)
                                sm_core = difflib.SequenceMatcher(None, canon_seg_core, after_core, autojunk=False)
                                seq_core_match = sum(b.size for b in sm_core.get_matching_blocks())
                                seq_ratio = seq_core_match / len(seg_core) if seg_core else 0.0
                                set_core_overlap = len(set(canon_seg_core) & set(after_core))

                                head_matches_after = (
                                    len(kept_after) >= 2
                                    and (
                                        seg_words[:2] == kept_after[:2]
                                        or (len(seg_words) >= 3 and seg_words[1:3] == kept_after[:2])
                                        or (len(kept_after) >= 3 and seg_words[:2] == kept_after[1:3])
                                    )
                                )
                                gap_at_end = (words_list[seg_e]["start"] - words_list[seg_e - 1]["end"]) if seg_e < n_words else 0.0
                                ends_with_full_stop = words_list[seg_e - 1]["word"].strip().endswith((".", "!", "?"))

                                semantic_paraphrase_ok = (
                                    has_verified_replacement
                                    and seg_len <= 28
                                    and (gap_at_end >= 0.15 or not ends_with_full_stop or set_core_overlap >= 1)
                                )

                                if seg_len > 28:
                                    is_valid_llm_retake = (head_matches_after and seq_ratio >= 0.45) or (has_verified_replacement and seq_ratio >= 0.35)
                                else:
                                    is_valid_llm_retake = (
                                        (head_matches_after and set_core_overlap >= 1 and (seg_len <= 10 or seq_ratio >= 0.30))
                                        or (seq_ratio >= 0.38 and seq_core_match >= 2)
                                        or semantic_paraphrase_ok
                                    )

                                if not is_valid_llm_retake:
                                    for k in range(seg_s, seg_e):
                                        keep_flags[k] = True
                                        reasons.pop(k, None)
                else:
                    idx_scan += 1

            enable_guard_words = settings.get("enable_guard_words", True)
            custom_guard_words = set(settings.get("custom_guard_words", []))

            # Cập nhật vào mảng từ và chạy bộ Snap biên mệnh đề + dọn từ mồ côi ('Về', 'thì', 'mà', 'này'...)
            processed_words = []
            for idx, w in enumerate(words_list):
                entry = dict(w)
                entry["keep"] = keep_flags[idx]
                if not keep_flags[idx]:
                    entry["reason_cut"] = reasons.get(idx, "phrase_repetition")
                processed_words.append(entry)

            _snap_llm_cut_boundaries(
                processed_words,
                keep_flags,
                enable_guard_words=enable_guard_words,
                custom_guard_words=custom_guard_words
            )

            # Chạy thêm 1 vòng quét Local NLP (_intra_pass + _retake_pass + sweep_orphan_words)
            # trên phần văn bản còn lại sau khi AI Cloud đã cắt các câu nháp lớn,
            # giúp bắt triệt để 100% các cụm lặp mới lộ ra sau khi cắt!
            from nlp_processor import _intra_pass, _retake_pass
            for _ in range(3):
                c1 = _intra_pass(processed_words, keep_flags, enable_guard_words=enable_guard_words, custom_guard_words=custom_guard_words)
                c2 = _retake_pass(processed_words, keep_flags, enable_guard_words=enable_guard_words, custom_guard_words=custom_guard_words)
                if not c1 and not c2:
                    break
            sweep_orphan_words(processed_words, keep_flags)

            for idx, entry in enumerate(processed_words):
                entry["keep"] = keep_flags[idx]
                if not keep_flags[idx] and not entry.get("reason_cut"):
                    entry["reason_cut"] = reasons.get(idx, "phrase_repetition")

            silence_threshold = settings.get("silence_threshold", 1.0)
            padding = settings.get("padding", 0.25)

            keep_segments = build_keep_segments(
                processed_words,
                keep_flags,
                video_duration,
                padding=padding,
                silence_threshold=silence_threshold
            )
            return processed_words, keep_segments

        except Exception as e:
            if progress_callback:
                progress_callback(f"Cảnh báo AI Cloud ({str(e)[:80]}). Sử dụng kết quả AI Local nâng cấp...", progress=85)
            print(f"Hybrid LLM Warning (fallback to upgraded Local NLP): {e}", file=sys.stderr)
            return local_words, local_keep_segments

    def _format_transcript_for_llm(self, words_list, local_keep_flags, start_idx, end_idx):
        """
        Định dạng văn bản thông minh cho LLM:
        Gom các từ thành từng câu/mệnh đề ngăn cách bởi khoảng lặng [LẶNG Xs],
        mỗi từ được gắn nhãn [ID:Từ] (ví dụ: [24:Về] [25:mặt] [26:cơ] [27:bản]...).
        Định dạng này giúp AI đọc hiểu mạch câu Tiếng Việt tự nhiên gấp 10 lần JSON rời rạc
        và nhìn thấy rõ ràng vị trí chữ đầu tiên của mỗi lần nói nháp!
        """
        lines = []
        current_line = []
        for idx in range(start_idx, end_idx):
            w = words_list[idx]
            if idx > start_idx:
                gap = w["start"] - words_list[idx - 1]["end"]
                if gap >= 0.32:
                    if current_line:
                        lines.append(" ".join(current_line) + f"  --> [LẶNG {gap:.1f}s]")
                        current_line = []
            current_line.append(f"[{idx}:{w['word']}]")
        if current_line:
            lines.append(" ".join(current_line))
        return "\n".join(lines)

    def _analyze_chunk_with_llm(self, words_list, local_keep_flags, start_idx, end_idx, has_cloud_key=True, ollama_model=None):
        formatted_transcript = self._format_transcript_for_llm(words_list, local_keep_flags, start_idx, end_idx)

        # Liệt kê các khoảng ID mà AI Local đã phát hiện sơ bộ để AI Cloud kiểm tra và bổ sung
        local_cut_ranges = []
        i = start_idx
        while i < end_idx:
            if not local_keep_flags[i]:
                s_id = i
                while i < end_idx and not local_keep_flags[i]:
                    i += 1
                e_id = i - 1
                phrase_preview = " ".join(words_list[k]["word"] for k in range(s_id, e_id + 1))
                local_cut_ranges.append(f"{s_id}-{e_id} (\"{phrase_preview}\")")
            else:
                i += 1

        local_hint_str = ", ".join(local_cut_ranges) if local_cut_ranges else "Chưa có"

        system_instruction = (
            "Bạn là Chuyên gia Biên tập Video (Video Editor) hàng đầu cho các kênh công nghệ/review Việt Nam.\n"
            "Nhiệm vụ của bạn là đọc bản ghi lời thoại có đánh số `[ID:Từ]` và các mốc nghỉ `[LẶNG Xs]` dưới đây, "
            "phát hiện TẤT CẢ các đoạn nói nháp (retakes), nói vấp, lặp câu, lặp cụm từ, từ đệm thừa để CẮT BỎ.\n\n"
            "QUY TẮC BẮT BUỘC TUYỆT ĐỐI:\n"
            "1. CẮT TRỌN VẸN CẢ CÂU NHÁP (KHÔNG ĐỂ SÓT TỪ ĐẦU/CUỐI): Khi người nói lặp lại một câu hoặc một mệnh đề nhiều lần "
            "(ví dụ: 'Về mặt cơ bản thì...', 'giúp cho các bạn...', 'thì với phần mềm này...', 'mà nhiều khi là giá...', "
            "'Anh em hoàn toàn có thể tự định giá...'), bạn PHẢI cắt bỏ TOÀN BỘ các lần nói nháp phía trước tính từ CHỮ ĐẦU TIÊN "
            "của cụm đó (bao gồm cả các chữ mở đầu như 'Về', 'thì', 'mà', 'giúp', 'với', 'Anh', 'và', 'nhưng') cho tới hết câu nháp! "
            "TUYỆT ĐỐI KHÔNG bao giờ cắt 'mặt cơ bản...' mà bỏ sót lại chữ 'Về' ở đầu câu!\n"
            "2. NHẬN DIỆN CÂU NHÁP ĐỔI CÁCH DIỄN ĐẠT (SEMANTIC RETAKES): Người quay video thường nói nháp 2-4 lần cho cùng một ý "
            "nhưng thay đổi vài chữ ở giữa hoặc cuối câu. Ví dụ:\n"
            "   - Lần 1 (nháp): 'giúp cho các bạn có thể định giá được tất cả các thể loại máy cũ' -> [LẶNG 0.6s]\n"
            "   - Lần 2 (chuẩn, đầy đủ hơn): 'Giúp cho các bạn biết được là cái điện thoại của các bạn đang nằm ở mức giá như thế nào...'\n"
            "   => Phải CẮT BỎ TOÀN BỘ Lần 1 (từ chữ 'giúp' đến chữ 'cũ'), chỉ giữ lại Lần 2!\n"
            "   - Hoặc khi người nói lặp lại nhiều lần 'thì với phần mềm này, anh em hoàn toàn...' rồi sau đó nói lại 'thì với phần mềm này, các bạn hoàn toàn...' "
            "=> Cắt bỏ hoàn toàn các lần nháp trước, chỉ giữ lại lần nói cuối cùng trôi chảy và đầy đủ nhất.\n"
            "   - Hoặc khi người nói nháp 3-4 lần cụm 'mà nhiều khi là giá của họ đưa ra...' (lần thì 'chưa sát', lần thì nói dở, lần cuối mới chốt 'nó còn hơi bị chát') "
            "=> Cắt sạch tất cả các lần nháp trước (bắt đầu từ chữ 'mà'), chỉ giữ lại duy nhất lần chốt cuối cùng!\n"
            "3. CÂU LẶP LIỀN KỀ KHÔNG NGHỈ: Nếu một câu được lặp lại 2 lần liên tiếp (ví dụ: 'Anh em hoàn toàn có thể tự định giá điện thoại của các bạn' lặp lại 2 lần), "
            "phải cắt bỏ trọn vẹn lần thứ nhất (từ chữ 'Anh' đến chữ 'bạn').\n"
            "4. BẢO TOÀN MỆNH ĐỀ MỞ ĐẦU KHI CHỈ NHÁP NỬA CÂU SAU (PARTIAL RETAKE): Nếu người nói lặp lại mệnh đề mở đầu A "
            "(ví dụ: 'Về mặt cơ bản thì đây là một cái phần mềm') ở các lần 1, 2, 3, rồi ở lần 3 nói tiếp nửa câu sau B1 bị vấp "
            "('giúp cho các bạn có thể định giá được tất cả các thể loại máy cũ'), sau đó nghỉ [LẶNG 0.6s] và ở lần 4 CHỈ nói lại nửa câu sau B2 "
            "('Giúp cho các bạn biết được là...') mà KHÔNG nói lại mệnh đề A nữa -> Bạn PHẢI CẮT BỎ lần 1, lần 2 và phần đuôi B1 của lần 3, "
            "NHƯNG PHẢI GIỮ LẠI mệnh đề mở đầu A của lần 3 ('Về mặt cơ bản thì đây là một cái phần mềm') để nối mượt mà vào B2 ('Giúp cho các bạn biết được là...')!\n"
            "5. TUYỆT ĐỐI KHÔNG CẮT CỤT ĐUÔI CÂU HOẶC CHỦ NGỮ CỦA CÂU CHUẨN: "
            "Không bao giờ cắt phần vị ngữ/danh từ kết thúc của một câu đang được giữ lại (ví dụ: '...phần mềm này dự tính là bao nhiêu', '...lên đời những dòng điện thoại khác'). "
            "Khi người nói lặp câu có chèn thêm từ nối (ví dụ: Lần 1 'Tất cả những gì các bạn cần làm...', Lần 2 'Tất cả những gì mà các bạn cần làm...'), "
            "CHỈ cắt Lần 1, TUYỆT ĐỐI KHÔNG cắt cụm mở đầu 'Tất cả những gì mà' của Lần 2! "
            "Không cắt nhầm từ ghép 2 âm tiết (như 'định giá', 'điện thoại') khi chúng thuộc 2 câu/mệnh đề khác nhau (ví dụ: '...Viettablet Chiến Thần Định Giá. Thế là xong, anh em thử định giá xem...').\n"
            "6. BẢO VỆ CẤU TRÚC LIỆT KÊ SONG SONG, ĐỐI LẬP & GIẢI THÍCH THUẬT NGỮ: "
            "TUYỆT ĐỐI KHÔNG cắt các vế câu đối lập hoặc song hành có chủ đích (ví dụ: 'Một là khen ... và hai là chê ...', "
            "'dù nó là tiêu cực hay dù nó là tích cực', 'thông tin tích cực ... kể cả đã đọc được thông tin tiêu cực', "
            "'cảm ơn các bạn đã xem ... cũng như là cảm ơn các bạn đã đăng ký', 'cho cả những cái influencer, cho cả những cái KOL', "
            "'sản phẩm thương mại ... sản phẩm marketing'). Không cắt các câu giải thích ví dụ/thuật ngữ nối tiếp nhau bằng 'Ví dụ như là...', 'Tức có nghĩa là...' khi nội dung giải thích bên trong khác nhau.\n"
        )

        if self.custom_prompt:
            system_instruction += f"\nHướng dẫn bổ sung từ người dùng: {self.custom_prompt}\n"

        system_instruction += (
            "\nĐỊNH DẠNG ĐẦU RA BẮT BUỘC: Trả về DUY NHẤT một JSON hợp lệ gồm:\n"
            "- `cut_ranges`: danh sách khoảng ID cần cắt (`start_id`..`end_id`, kèm `replaced_by_id` là ID chữ đầu của câu chuẩn thay thế nếu là retake, và `confidence` 0.0-1.0).\n"
            "- `restore_ranges`: (tùy chọn) khôi phục đoạn bị AI Local cắt nhầm nếu đó là vế đối lập/song hành có chủ đích.\n"
            "- `word_fixes`: (tùy chọn) sửa 1-1 các từ bị Whisper nghe sai tên thương hiệu/thuật ngữ tiếng Anh (VD: 'Relator' -> 'Predator', 'Millilet' -> 'MiniLED', 'UBC' -> 'USB-C').\n"
            "{\n"
            '  "cut_ranges": [\n'
            '    {"start_id": 10, "end_id": 22, "replaced_by_id": 23, "confidence": 0.95, "reason": "phrase_repetition"},\n'
            '    {"start_id": 45, "end_id": 45, "confidence": 0.99, "reason": "filler"}\n'
            "  ],\n"
            '  "restore_ranges": [],\n'
            '  "word_fixes": []\n'
            "}"
        )

        user_content = (
            f"Gợi ý các vùng lặp đã phát hiện bởi AI Local (hãy kiểm tra, mở rộng nếu thiếu từ đầu/cuối, khôi phục vào `restore_ranges` nếu AI Local cắt nhầm câu đối lập, và bổ sung tất cả các câu nháp ngữ nghĩa còn sót):\n"
            f"{local_hint_str}\n\n"
            f"BẢN GHI LỜI THOẠI (từ ID {start_idx} đến {end_idx - 1}):\n"
            f"{formatted_transcript}"
        )

        raw_response = ""
        if has_cloud_key:
            if self.engine == "gemini":
                raw_response = self._call_gemini_api(system_instruction, user_content)
            else:
                raw_response = self._call_openai_api(system_instruction, user_content)
        elif ollama_model:
            raw_response = self._call_ollama_api(ollama_model, system_instruction, user_content)

        cleaned_json = raw_response.strip()
        if cleaned_json.startswith("```"):
            cleaned_json = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned_json)
            cleaned_json = re.sub(r"\n?```$", "", cleaned_json).strip()
        # Trích xuất JSON object nếu có text thừa xung quanh
        json_match = re.search(r"\{[\s\S]*\}", cleaned_json)
        if json_match:
            cleaned_json = json_match.group(0)

        llm_result = json.loads(cleaned_json)
        cut_map = {}
        cut_spans = []
        restore_ids = set()
        word_fixes = {}

        # Hỗ trợ cả định dạng cut_ranges (ưu tiên, chính xác theo cụm) và cut_items (từng ID lẻ)
        for rng in llm_result.get("cut_ranges", []):
            if isinstance(rng, dict) and "start_id" in rng and "end_id" in rng:
                s_id = int(rng["start_id"])
                e_id = int(rng["end_id"])
                raw_r = rng.get("reason", "phrase_repetition")
                reason = raw_r if raw_r in ("filler", "word_repetition", "phrase_repetition") else "phrase_repetition"
                rep_id_raw = rng.get("replaced_by_id")
                try:
                    rep_id = int(rep_id_raw) if rep_id_raw is not None else None
                except Exception:
                    rep_id = None
                try:
                    conf = float(rng.get("confidence", 0.90))
                except Exception:
                    conf = 0.90
                if s_id <= e_id and (e_id - s_id) < 120:
                    cs = max(start_idx, s_id)
                    ce = min(end_idx - 1, e_id)
                    if cs <= ce:
                        for k in range(cs, ce + 1):
                            cut_map[k] = reason
                        cut_spans.append({
                            "start_id": cs,
                            "end_id": ce,
                            "replaced_by_id": rep_id,
                            "confidence": conf,
                            "reason": reason
                        })

        for item in llm_result.get("cut_items", []):
            if isinstance(item, dict) and "id" in item:
                raw_ir = item.get("reason", "phrase_repetition")
                cut_map[int(item["id"])] = raw_ir if raw_ir in ("filler", "word_repetition", "phrase_repetition") else "phrase_repetition"
            elif isinstance(item, int):
                cut_map[int(item)] = "phrase_repetition"

        for r_rng in llm_result.get("restore_ranges", []):
            if isinstance(r_rng, dict) and "start_id" in r_rng and "end_id" in r_rng:
                s_id = int(r_rng["start_id"])
                e_id = int(r_rng["end_id"])
                if s_id <= e_id and (e_id - s_id) < 80:
                    for k in range(max(start_idx, s_id), min(end_idx, e_id + 1)):
                        restore_ids.add(k)

        for wf in llm_result.get("word_fixes", []):
            if isinstance(wf, dict) and "id" in wf and wf.get("fixed_word"):
                wid = int(wf["id"])
                if start_idx <= wid < end_idx:
                    word_fixes[wid] = str(wf["fixed_word"]).strip()

        return {
            "cut_map": cut_map,
            "cut_spans": cut_spans,
            "restore_ids": restore_ids,
            "word_fixes": word_fixes
        }

    def _call_gemini_api(self, system_instruction, user_content):
        raw_keys = self.api_keys if self.api_keys else [self.api_key.strip()]

        clean_model = self.model.replace("models/", "").strip() if self.model else "gemini-2.5-flash"
        if clean_model in ["gemini-1.0-pro"]:
            clean_model = "gemini-2.5-flash"

        GEMINI_CASCADE_ORDER = [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-2.0-flash",
            "gemini-2.0-flash-lite",
            "gemini-2.5-pro",
            "gemini-flash-latest"
        ]
        candidate_models = []
        if clean_model and clean_model != "auto":
            candidate_models.append(clean_model)
        for m in GEMINI_CASCADE_ORDER:
            if m not in candidate_models:
                candidate_models.append(m)

        prompt_text = system_instruction + "\n\n" + user_content
        errors = []

        for key_idx, cleaned_key in enumerate(raw_keys):
            if not cleaned_key:
                continue
            key_invalid = False
            for m in candidate_models:
                if key_invalid:
                    break
                configs = [
                    {"responseMimeType": "application/json", "temperature": 0.1},
                    {"temperature": 0.1}
                ]
                model_unavailable = False
                for cfg_idx, cfg in enumerate(configs):
                    if key_invalid or model_unavailable:
                        break
                    retry_without_json_mode = False
                    for api_ver in ["v1beta", "v1"]:
                        url = f"https://generativelanguage.googleapis.com/{api_ver}/models/{m}:generateContent?key={cleaned_key}"
                        payload = {
                            "contents": [{"parts": [{"text": prompt_text}]}],
                            "generationConfig": cfg
                        }

                        try:
                            req = urllib.request.Request(
                                url,
                                data=json.dumps(payload).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                method="POST"
                            )
                            with urllib.request.urlopen(req, timeout=45) as response:
                                res_data = response.read().decode("utf-8")
                                res_json = json.loads(res_data)
                                candidates = res_json.get("candidates", [])
                                if candidates and "content" in candidates[0]:
                                    parts = candidates[0]["content"].get("parts", [])
                                    for p in reversed(parts):
                                        if not p.get("thought") and p.get("text", "").strip():
                                            return p.get("text", "").strip()
                        except urllib.error.HTTPError as he:
                            err_body = ""
                            try:
                                err_body = he.read().decode("utf-8")
                            except Exception:
                                pass
                            err_msg = f"Model '{m}' ({api_ver}) HTTP {he.code}: {err_body[:150] or he.reason}"
                            errors.append(err_msg)

                            if he.code in [400, 403] and (
                                "API_KEY_INVALID" in err_body
                                or "API key not valid" in err_body
                                or "PERMISSION_DENIED" in err_body
                            ):
                                key_invalid = True
                                break
                            if he.code == 400:
                                err_lower = err_body.lower()
                                if cfg_idx == 0 and ("responsemimetype" in err_lower or "generationconfig" in err_lower or "json" in err_lower):
                                    retry_without_json_mode = True
                                    break
                                model_unavailable = True
                                break
                            if he.code in (404, 429):
                                # Model không tồn tại hoặc đã hết quota -> chuyển ngay sang model/key tiếp theo
                                model_unavailable = True
                                break
                            continue
                        except Exception as ex:
                            errors.append(str(ex))
                            continue
                    if not retry_without_json_mode and not key_invalid and not model_unavailable:
                        # Không gặp lỗi JSON config trên cfg đầu tiên -> chuyển model tiếp theo
                        break

        # Nếu tất cả Gemini Cloud API Key đều hết hạn ngạch (429), thử fallback sang Ollama Local LLM nếu có!
        ollama_model = detect_ollama_llm_model()
        if ollama_model:
            return self._call_ollama_api(ollama_model, system_instruction, user_content)

        primary_err = errors[0] if errors else "Không xác định"
        raise ValueError(f"Không thể kết nối Gemini API. Chi tiết: {primary_err}")

    def _call_openai_api(self, system_instruction, user_content):
        model_name = self.model if self.model else "gpt-4o-mini"
        url = "https://api.openai.com/v1/chat/completions"

        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content}
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}"
            },
            method="POST"
        )

        try:
            with urllib.request.urlopen(req, timeout=90) as response:
                res_data = response.read().decode("utf-8")
                res_json = json.loads(res_data)
                choices = res_json.get("choices", [])
                if choices and "message" in choices[0]:
                    return choices[0]["message"].get("content", "")
                raise ValueError("OpenAI API trả về kết quả rỗng.")
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8")
            except Exception:
                pass
            raise ValueError(f"OpenAI HTTP {he.code}: {err_body or he.reason}")

    def _call_ollama_api(self, model_name, system_instruction, user_content):
        """Gọi mô hình LLM cục bộ qua Ollama (vd: gemma4:latest) khi không có Cloud API Key."""
        url = "http://localhost:11434/api/chat"
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content}
            ],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1}
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=90) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            return res_data.get("message", {}).get("content", "{}")
