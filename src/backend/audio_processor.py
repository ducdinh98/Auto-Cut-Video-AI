import os
import sys
import numpy as np
import av
import whisper
import torch
import warnings

# Suppress harmless Triton / PyTorch timing warnings from flooding stdout logs
warnings.filterwarnings("ignore")

HALLUCINATION_PHRASES = (
    "hãy subscribe",
    "đăng ký kênh",
    "ghiền mì gõ",
    "la la school",
    "để không bỏ lỡ",
    "những video hấp dẫn",
    "cảm ơn các bạn đã xem",
    "subtitles by",
    "amara.org",
)


def _is_hallucinated_text(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return True
    for hp in HALLUCINATION_PHRASES:
        if hp in t:
            return True
    return False


def _clean_word_token(w: str) -> str:
    return (w or "").strip().lower().strip(".,?!:;\"'()-[]{}…")


# Xác định thư mục lưu trữ bộ nhớ đệm AI (hỗ trợ cả môi trường dev và bản cài đặt packaged)
def get_models_dir():
    env_dir = os.environ.get("MODELS_DIR")
    if env_dir and os.path.exists(env_dir):
        return env_dir

    # 1. Dev root (3 cấp lên: src/backend -> src -> root)
    dev_models = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "models")
    if os.path.exists(dev_models):
        return dev_models

    # 2. Packaged resources root (khi resources/src/backend -> resources/models)
    res_models = os.path.join(os.path.dirname(os.path.dirname(__file__)), "models")
    if os.path.exists(res_models):
        return res_models

    # 3. Kề bên python.exe: resources/python_runtime/.. -> resources/models
    exe_models = os.path.join(os.path.dirname(sys.executable), "..", "models")
    if os.path.exists(exe_models):
        return os.path.abspath(exe_models)

    return dev_models


models_dir = get_models_dir()


class AudioProcessor:
    def __init__(self, model_size="turbo", device="cuda"):
        """
        Khởi tạo AudioProcessor với model Whisper (bản chính thức PyTorch).
        device: 'cuda' hoặc 'cpu'
        """
        self.model_size = model_size
        self.device = device
        self.model = None

    def load_model(self, progress_callback=None):
        """Tải model Whisper vào bộ nhớ."""
        if self.model is not None:
            return

        if progress_callback:
            progress_callback("Loading Whisper model (PyTorch official)...")

        # Tự động chuyển về CPU nếu CUDA không khả dụng
        if self.device == "cuda":
            if not torch.cuda.is_available():
                self.device = "cpu"
            else:
                # Giải phóng bộ nhớ VRAM thừa trước khi nạp model
                torch.cuda.empty_cache()

        # Tải mô hình chính thức, lưu trên ổ D
        actual_model_size = "large-v3" if self.model_size == "large" else self.model_size
        if self.model_size == "turbo":
            actual_model_size = "turbo"  # bản gốc PyTorch là "turbo"

        self.model = whisper.load_model(
            actual_model_size,
            device=self.device,
            download_root=os.path.join(models_dir, "whisper_models")
        )

    def extract_audio_as_array(self, video_path, target_sr=16000):
        """Trích xuất và resample âm thanh từ video sang NumPy array (float32, 16000Hz, mono)."""
        container = av.open(video_path)
        audio_stream = next((s for s in container.streams if s.type == 'audio'), None)
        if not audio_stream:
            raise ValueError("Không tìm thấy luồng âm thanh trong video này.")

        resampler = av.AudioResampler(
            format='flt',      # float32
            layout='mono',     # mono
            rate=target_sr     # 16000Hz
        )

        audio_data = []
        for frame in container.decode(audio_stream):
            resampled = resampler.resample(frame)
            for rf in resampled:
                arr = rf.to_ndarray()
                audio_data.append(arr.flatten())

        # Flush bộ nhớ đệm resampler để trích xuất sạch 100% âm thanh cuối file, chống bị mất từ cuối
        try:
            resampled_flush = resampler.resample(None)
            for rf in resampled_flush:
                arr = rf.to_ndarray()
                audio_data.append(arr.flatten())
        except Exception:
            pass

        if not audio_data:
            return np.array([], dtype=np.float32)

        return np.concatenate(audio_data)

    def _recover_verbatim_words(self, audio_arr, words_list, use_fp16=True):
        """
        Khôi phục 100% các câu nói vấp / nói lặp bị Whisper gộp chữ (Stretched-Word Retake Collapse)
        hoặc bỏ sót trong các khoảng lặng có tiếng nói (Acoustic Speech-Gap Recovery).
        """
        sr = 16000
        total_sec = len(audio_arr) / float(sr)
        if total_sec < 0.5:
            return words_list

        frame_ms = 0.01
        frame_len = int(frame_ms * sr)
        num_frames = len(audio_arr) // frame_len
        if num_frames <= 0:
            return words_list

        frames = audio_arr[:num_frames * frame_len].reshape(num_frames, frame_len)
        rms_env = np.sqrt(np.mean(frames ** 2, axis=1))
        noise_floor = float(np.percentile(rms_env, 15))
        speech_thresh = max(0.016, noise_floor * 2.5)
        is_speech = rms_env > speech_thresh

        def has_active_speech(t_start: float, t_end: float, min_voiced_sec: float = 0.26) -> bool:
            s_idx = max(0, int((t_start + 0.05) / frame_ms))
            e_idx = min(len(rms_env), int((t_end - 0.05) / frame_ms))
            if e_idx - s_idx < int(min_voiced_sec / frame_ms):
                return False
            sub_rms = rms_env[s_idx:e_idx]
            voiced_frames = int(np.sum(sub_rms > speech_thresh))
            s_smp = max(0, int(t_start * sr))
            e_smp = min(len(audio_arr), int(t_end * sr))
            peak = float(np.max(np.abs(audio_arr[s_smp:e_smp]))) if e_smp > s_smp else 0.0
            return (voiced_frames * frame_ms >= min_voiced_sec) and (peak >= 0.10)

        def split_into_speech_islands(t_start: float, t_end: float, min_sil_sec: float = 0.24):
            s_f = max(0, int(t_start / frame_ms))
            e_f = min(len(is_speech), int(t_end / frame_ms))
            min_sil_frames = int(min_sil_sec / frame_ms)
            min_sp_frames = int(0.14 / frame_ms)
            islands = []
            in_sp = False
            sp_s = s_f
            sil_cnt = 0
            for i in range(s_f, e_f):
                if is_speech[i]:
                    if not in_sp:
                        in_sp = True
                        sp_s = i
                    sil_cnt = 0
                else:
                    if in_sp:
                        sil_cnt += 1
                        if sil_cnt >= min_sil_frames:
                            sp_e = i - sil_cnt + 1
                            if sp_e - sp_s >= min_sp_frames:
                                islands.append((
                                    max(t_start, sp_s * frame_ms - 0.10),
                                    min(t_end, sp_e * frame_ms + 0.10)
                                ))
                            in_sp = False
                            sil_cnt = 0
            if in_sp and (e_f - sp_s) >= min_sp_frames:
                islands.append((
                    max(t_start, sp_s * frame_ms - 0.10),
                    min(t_end, e_f * frame_ms + 0.10)
                ))
            return islands

        def transcribe_slice(t_start: float, t_end: float):
            s_sample = max(0, int(t_start * sr))
            e_sample = min(len(audio_arr), int(t_end * sr))
            if e_sample - s_sample < int(0.18 * sr):
                return []
            sub_audio = audio_arr[s_sample:e_sample]
            for prompt_try in (None, "Đây là bản ghi âm nói tiếng Việt."):
                res = self.model.transcribe(
                    sub_audio,
                    word_timestamps=True,
                    language="vi",
                    condition_on_previous_text=False,
                    initial_prompt=prompt_try,
                    temperature=0.0,
                    no_speech_threshold=None,
                    logprob_threshold=None,
                    compression_ratio_threshold=2.8,
                    beam_size=5,
                    fp16=use_fp16,
                    verbose=None
                )
                out_words = []
                for seg in res.get("segments", []):
                    if _is_hallucinated_text(seg.get("text", "")):
                        continue
                    for w in seg.get("words", []):
                        cw = (w.get("word") or "").strip()
                        if cw:
                            out_words.append({
                                "word": cw,
                                "start": round(t_start + float(w["start"]), 3),
                                "end": round(t_start + float(w["end"]), 3),
                                "probability": round(float(w.get("probability", 1.0)), 3)
                            })
                if out_words:
                    return out_words
            return []

        def expand_stretched_words(words):
            i = 0
            while i < len(words):
                w = words[i]
                w_dur = w["end"] - w["start"]
                if w_dur >= 0.85 and has_active_speech(w["start"], w["end"], min_voiced_sec=0.45):
                    j = i
                    while (
                        j + 1 < len(words)
                        and (words[j + 1]["start"] - words[j]["end"] < 0.35)
                        and (words[j + 1]["end"] - w["start"] <= 4.5)
                    ):
                        j += 1
                    prev_end = words[i - 1]["end"] if i > 0 else 0.0
                    next_start = words[j + 1]["start"] if j + 1 < len(words) else total_sec
                    slice_s = max(prev_end, w["start"] - 0.04)
                    slice_e = min(next_start, words[j]["end"] + 0.06)
                    orig_count = j - i + 1
                    recovered = transcribe_slice(slice_s, slice_e)
                    if recovered and i > 0:
                        if (
                            _clean_word_token(recovered[0]["word"]) == _clean_word_token(words[i - 1]["word"])
                            and recovered[0]["start"] - words[i - 1]["end"] < 0.14
                        ):
                            recovered = recovered[1:]
                    if recovered and j + 1 < len(words):
                        if (
                            _clean_word_token(recovered[-1]["word"]) == _clean_word_token(words[j + 1]["word"])
                            and words[j + 1]["start"] - recovered[-1]["end"] < 0.14
                        ):
                            recovered = recovered[:-1]
                    if len(recovered) > orig_count:
                        words[i : j + 1] = recovered
                        i += len(recovered)
                        continue
                i += 1
            return words

        def recover_speech_gaps(words):
            boundaries = []
            prev_t = 0.0
            for idx, w in enumerate(words):
                if w["start"] - prev_t >= 0.48:
                    boundaries.append((prev_t, w["start"], idx - 1, idx))
                prev_t = max(prev_t, w["end"])
            if total_sec - prev_t >= 0.48:
                boundaries.append((prev_t, total_sec, len(words) - 1, len(words)))

            recovered_all = []
            for g_s, g_e, prev_idx, next_idx in boundaries:
                if has_active_speech(g_s, g_e, min_voiced_sec=0.25):
                    islands = split_into_speech_islands(g_s, g_e, min_sil_sec=0.24)
                    if not islands:
                        islands = [(max(0.0, g_s - 0.04), min(total_sec, g_e + 0.04))]
                    grouped = []
                    for is_s, is_e in islands:
                        if (
                            grouped
                            and (grouped[-1][1] - grouped[-1][0] < 1.2 or is_e - is_s < 1.2)
                            and (is_s - grouped[-1][1] < 0.45)
                        ):
                            grouped[-1] = (grouped[-1][0], is_e)
                        else:
                            grouped.append((is_s, is_e))
                    gap_words = []
                    for c_s, c_e in grouped:
                        rec = transcribe_slice(c_s, c_e)
                        rec = [rw for rw in rec if rw["start"] >= g_s - 0.10 and rw["end"] <= g_e + 0.10]
                        gap_words.extend(rec)
                    if gap_words and 0 <= prev_idx < len(words):
                        if (
                            _clean_word_token(gap_words[0]["word"]) == _clean_word_token(words[prev_idx]["word"])
                            and gap_words[0]["start"] - words[prev_idx]["end"] < 0.14
                        ):
                            gap_words = gap_words[1:]
                    if gap_words and 0 <= next_idx < len(words):
                        if (
                            _clean_word_token(gap_words[-1]["word"]) == _clean_word_token(words[next_idx]["word"])
                            and words[next_idx]["start"] - gap_words[-1]["end"] < 0.14
                        ):
                            gap_words = gap_words[:-1]
                    recovered_all.extend(gap_words)

            if recovered_all:
                merged = words + recovered_all
                merged.sort(key=lambda x: (x["start"], x["end"]))
                return merged
            return words

        words_list = expand_stretched_words(words_list)
        words_list = recover_speech_gaps(words_list)
        words_list = expand_stretched_words(words_list)
        words_list = recover_speech_gaps(words_list)
        return words_list

    def transcribe(self, video_path, model_size="turbo", device="cuda", progress_callback=None):
        """Thực hiện nhận dạng giọng nói mức độ từ (word-level timestamps)."""
        self.model_size = model_size
        self.device = device
        self.load_model(progress_callback)

        if progress_callback:
            progress_callback("Extracting audio from video...", progress=20)

        audio_arr = self.extract_audio_as_array(video_path)

        if progress_callback:
            progress_callback("Running speech recognition (this may take a moment)...", progress=50)

        use_fp16 = True if self.device == "cuda" else False

        result = self.model.transcribe(
            audio_arr,
            word_timestamps=True,
            language="vi",
            condition_on_previous_text=False,
            initial_prompt="Đây là bản ghi âm nói tiếng Việt chuẩn, đầy đủ từng từ, từ đệm, nói vấp.",
            temperature=(0.0, 0.2),
            no_speech_threshold=0.75,
            logprob_threshold=-1.0,
            compression_ratio_threshold=2.8,
            beam_size=5,
            fp16=use_fp16
        )

        words_list = []
        total_duration = result.get("duration", len(audio_arr) / 16000.0)

        for segment in result.get("segments", []):
            if _is_hallucinated_text(segment.get("text", "")):
                continue
            if "words" in segment:
                for word in segment["words"]:
                    clean_w = (word.get("word") or "").strip()
                    if clean_w:
                        words_list.append({
                            "word": clean_w,
                            "start": round(word["start"], 3),
                            "end": round(word["end"], 3),
                            "probability": round(word.get("probability", 1.0), 3)
                        })

        if progress_callback:
            progress_callback("Verifying acoustic gaps & unpacking verbatim retakes...", progress=80)

        try:
            words_list = self._recover_verbatim_words(audio_arr, words_list, use_fp16=use_fp16)
        except Exception:
            pass

        if progress_callback:
            progress_callback("Transcription completed successfully.", progress=100)

        # Lấy thông tin video metadata cơ bản
        container = av.open(video_path)
        video_stream = next((s for s in container.streams if s.type == 'video'), None)

        metadata = {
            "duration": total_duration,
            "width": video_stream.width if video_stream else 0,
            "height": video_stream.height if video_stream else 0,
            "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
            "codec": video_stream.codec_context.name if video_stream else "unknown"
        }

        return words_list, metadata
