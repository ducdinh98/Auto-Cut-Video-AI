# -*- coding: utf-8 -*-
import os
import sys
import json
import glob
import shutil
import subprocess
import warnings
import numpy as np
import av
import torch
import whisper

from cache_utils import get_autocut_cache_dir, compute_file_fingerprint
from hardware_dispatcher import get_optimal_runtime_config
from proofread_processor import HOTWORDS_TECH_VI, apply_local_phonetic_fixes

warnings.filterwarnings("ignore")

_AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".wma", ".opus", ".aiff")


def _find_real_video_stream(container, file_path=""):
    """Tìm video stream thực (bỏ qua file audio và ảnh bìa attached_pic nhúng trong MP3/M4A/FLAC)."""
    if file_path and str(file_path).lower().endswith(_AUDIO_EXTENSIONS):
        return None
    for s in container.streams:
        if getattr(s, "type", None) != "video":
            continue
        disp = getattr(s, "disposition", None)
        if disp is not None:
            disp_val = getattr(disp, "value", disp if isinstance(disp, int) else 0)
            if ("attached_pic" in str(disp).lower()) or (isinstance(disp_val, int) and bool(disp_val & 0x0400)):
                continue
        cname = str(getattr(getattr(s, "codec_context", None), "name", "") or "").lower()
        if cname in ("mjpeg", "png", "bmp", "webp", "gif") and (getattr(s, "frames", 0) or 0) <= 1:
            continue
        return s
    return None

HALLUCINATION_PHRASES = (
    "hãy subscribe",
    "đăng ký kênh",
    "ghiền mì gõ",
    "la la school",
    "để không bỏ lỡ",
    "những video hấp dẫn",
    "cảm ơn các bạn đã xem",
    "cảm ơn các bạn đã theo dõi",
    "hẹn gặp lại các bạn",
    "subtitles by",
    "amara.org",
    "biên tập phụ đề",
    "thuyết minh bởi",
)


def _is_hallucinated_segment(text: str, no_speech_prob: float = 0.0, avg_word_prob: float = 1.0) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return True
    # Chỉ lọc cụm câu ảo giác mẫu của Whisper khi độ tin cậy âm thanh thấp / không có tiếng nói rõ
    for hp in HALLUCINATION_PHRASES:
        if hp in t:
            if no_speech_prob > 0.50 or avg_word_prob < 0.30 or len(t) <= len(hp) + 12:
                return True
    return False


def _clean_word_token(w: str) -> str:
    return (w or "").strip().lower().strip(".,?!:;\"'()-[]{}…–—")


def _ensure_cuda_dll_paths():
    """Đảm bảo Windows tìm thấy DLL CUDA/cuBLAS đi kèm PyTorch cho Faster-Whisper CTranslate2."""
    if os.name != "nt":
        return
    try:
        torch_lib = os.path.join(os.path.dirname(torch.__file__), "lib")
        if os.path.isdir(torch_lib):
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(torch_lib)
            cur_path = os.environ.get("PATH", "")
            if torch_lib not in cur_path:
                os.environ["PATH"] = torch_lib + os.pathsep + cur_path
    except Exception:
        pass


def get_models_dir():
    env_dir = os.environ.get("MODELS_DIR")
    if env_dir and os.path.exists(env_dir):
        return env_dir

    dev_models = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "models")
    if os.path.exists(dev_models):
        return dev_models

    res_models = os.path.join(os.path.dirname(os.path.dirname(__file__)), "models")
    if os.path.exists(res_models):
        return res_models

    exe_models = os.path.join(os.path.dirname(sys.executable), "..", "models")
    if os.path.exists(exe_models):
        return os.path.abspath(exe_models)

    return dev_models


models_dir = get_models_dir()


class AudioProcessor:
    def __init__(self, model_size="turbo", device="auto"):
        """
        AudioProcessor Verbatim Engine v4:
        - Tự động chọn Faster-Whisper CTranslate2 (CUDA Float16 / INT8 hoặc CPU INT8 đa luồng)
          và fallback an toàn sang PyTorch Whisper.
        - Tiền phân tách Silero VAD v6 loại bỏ khoảng lặng ảo giác trước khi Whisper giải mã.
        """
        self.model_size = model_size
        self.device = device
        self.engine_kind = None  # "faster_whisper" hoặc "whisper"
        self.ct2_model = None
        self.model = None
        self.runtime_cfg = None

    def _find_bundled_ct2_snapshot(self, actual_size: str):
        """Tìm snapshot Faster-Whisper (CTranslate2) có sẵn offline trong resources/models hoặc cache."""
        repo_hints = {
            "turbo": ["models--mobiuslabsgmbh--faster-whisper-large-v3-turbo", "models--Systran--faster-whisper-large-v3-turbo"],
            "large-v3": ["models--Systran--faster-whisper-large-v3"],
            "medium": ["models--Systran--faster-whisper-medium"],
            "small": ["models--Systran--faster-whisper-small"],
            "base": ["models--Systran--faster-whisper-base"],
            "tiny": ["models--Systran--faster-whisper-tiny"],
        }.get(actual_size, [])

        search_roots = [
            models_dir,
            get_autocut_cache_dir("whisper_ct2"),
            os.environ.get("HF_HUB_CACHE", ""),
            os.path.join(os.environ.get("HF_HOME", ""), "hub") if os.environ.get("HF_HOME") else "",
        ]
        for root in search_roots:
            if not root or not os.path.isdir(root):
                continue
            for rname in repo_hints:
                snaps = sorted(glob.glob(os.path.join(root, rname, "snapshots", "*")))
                for sp in snaps:
                    if os.path.isfile(os.path.join(sp, "model.bin")):
                        return sp
        return None

    def load_model(self, progress_callback=None):
        """Tải mô hình nhận dạng giọng nói tối ưu nhất cho phần cứng hiện tại."""
        if self.ct2_model is not None or self.model is not None:
            return

        gpu_pref = "cpu" if self.device == "cpu" else "auto"
        rt = get_optimal_runtime_config(model_size=self.model_size, gpu_pref=gpu_pref)
        self.runtime_cfg = rt

        actual_model_size = "large-v3" if self.model_size == "large" else self.model_size
        ct2_size_arg = "large-v3-turbo" if actual_model_size == "turbo" else actual_model_size

        # 1. Thử nạp Faster-Whisper (CTranslate2) trước để đạt tốc độ & word-timestamp chuẩn nhất
        try:
            _ensure_cuda_dll_paths()
            from faster_whisper import WhisperModel

            snap_dir = self._find_bundled_ct2_snapshot(actual_model_size)
            ct2_cache = get_autocut_cache_dir("whisper_ct2")
            ct2_dev = rt["device"]
            ct2_ctype = rt["compute_type"]
            ct2_threads = rt["cpu_threads"]

            # Kiểm tra xem có model PyTorch local (.pt) nhưng chưa có CT2 snapshot và không tải mạng thừa nếu offline
            expected_pt = {
                "turbo": "large-v3-turbo.pt",
                "large-v3": "large-v3.pt",
            }.get(actual_model_size, f"{actual_model_size}.pt")
            pt_exists_locally = os.path.isfile(os.path.join(models_dir, "whisper_models", expected_pt))

            if snap_dir:
                target_model = snap_dir
            elif not pt_exists_locally:
                target_model = ct2_size_arg
            else:
                # Thử cache local CT2 trước, nếu chưa có thử load theo ID
                target_model = ct2_size_arg

            if progress_callback:
                progress_callback(
                    f"Loading Faster-Whisper ({actual_model_size}, {ct2_dev.upper()} / {ct2_ctype})...",
                    progress=10
                )

            try:
                self.ct2_model = WhisperModel(
                    target_model,
                    device=ct2_dev,
                    compute_type=ct2_ctype,
                    cpu_threads=ct2_threads,
                    download_root=ct2_cache,
                    local_files_only=bool(snap_dir)
                )
            except Exception as first_err:
                # Nếu CUDA OOM / không hỗ trợ float16 trên GTX cũ -> thử int8 trên CUDA rồi fallback CPU INT8
                if ct2_dev == "cuda":
                    try:
                        self.ct2_model = WhisperModel(
                            target_model,
                            device="cuda",
                            compute_type="int8",
                            download_root=ct2_cache,
                            local_files_only=bool(snap_dir)
                        )
                    except Exception:
                        self.ct2_model = WhisperModel(
                            target_model,
                            device="cpu",
                            compute_type="int8",
                            cpu_threads=max(2, (os.cpu_count() or 4) - 1),
                            download_root=ct2_cache,
                            local_files_only=bool(snap_dir)
                        )
                else:
                    raise first_err

            self.engine_kind = "faster_whisper"
            self.device = rt["device"]
            return
        except Exception as fw_err:
            print(f"[Info] Faster-Whisper unavailable ({fw_err}), falling back to PyTorch Whisper...", file=sys.stderr)
            self.ct2_model = None

        # 2. Fallback PyTorch Whisper chính thức (vẫn dùng cùng bộ phân đoạn Silero VAD v6)
        torch_dev = "cuda" if (self.device != "cpu" and torch.cuda.is_available()) else "cpu"
        self.device = torch_dev
        if torch_dev == "cuda":
            torch.cuda.empty_cache()

        if progress_callback:
            progress_callback(f"Loading Whisper PyTorch ({actual_model_size}, {torch_dev.upper()})...", progress=10)

        whisper_dir = os.path.join(models_dir, "whisper_models")
        expected_pt = {
            "turbo": "large-v3-turbo.pt",
            "large-v3": "large-v3.pt",
        }.get(actual_model_size, f"{actual_model_size}.pt")

        if not os.path.isfile(os.path.join(whisper_dir, expected_pt)):
            is_writable = False
            try:
                os.makedirs(whisper_dir, exist_ok=True)
                probe_w = os.path.join(whisper_dir, f".wtest_{os.getpid()}")
                with open(probe_w, "wb"):
                    pass
                os.remove(probe_w)
                is_writable = True
            except Exception:
                is_writable = False
            if not is_writable:
                whisper_dir = get_autocut_cache_dir("whisper_models")

        self.model = whisper.load_model(
            actual_model_size,
            device=self.device,
            download_root=whisper_dir
        )
        self.engine_kind = "whisper"

    def _resolve_ffmpeg_exe(self):
        env_bin = os.environ.get("FFMPEG_BIN")
        if env_bin:
            cand = os.path.join(env_bin, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            if os.path.isfile(cand):
                return cand
        found = shutil.which("ffmpeg")
        if found:
            return found
        for rel in (
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "bin", "ffmpeg.exe"),
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "ffmpeg", "ffmpeg.exe"),
        ):
            cand = os.path.abspath(rel)
            if os.path.isfile(cand):
                return cand
        return None

    def extract_audio_as_array(self, video_path, target_sr=16000, normalize_speech=True):
        """
        Trích xuất âm thanh mono 16kHz float32 bằng FFmpeg C-pipe.
        Áp dụng highpass nhẹ + dynaudnorm để cân bằng giọng nói nhỏ khi nhận dạng (không đụng file gốc).
        """
        ffmpeg_exe = self._resolve_ffmpeg_exe()
        no_win = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        if ffmpeg_exe:
            filter_chains = [
                ["-af", "highpass=f=65,dynaudnorm=f=150:g=13:p=0.92:m=6.0"] if normalize_speech else None,
                None
            ]
            for af_args in filter_chains:
                try:
                    cmd = [ffmpeg_exe, "-nostdin", "-v", "error", "-i", video_path, "-vn", "-ac", "1", "-ar", str(target_sr)]
                    if af_args:
                        cmd.extend(af_args)
                    cmd.extend(["-f", "f32le", "-"])
                    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=no_win)
                    if res.returncode == 0 and res.stdout and len(res.stdout) >= 4:
                        arr = np.frombuffer(res.stdout, dtype=np.float32).copy()
                        if len(arr) > 0:
                            return arr
                except Exception:
                    continue

        audio_data = []
        with av.open(video_path) as container:
            audio_stream = next((s for s in container.streams if s.type == "audio"), None)
            if not audio_stream:
                raise ValueError("Không tìm thấy luồng âm thanh trong video này.")

            resampler = av.AudioResampler(format="flt", layout="mono", rate=target_sr)
            for frame in container.decode(audio_stream):
                for rf in resampler.resample(frame):
                    audio_data.append(rf.to_ndarray().flatten())
            try:
                for rf in resampler.resample(None):
                    audio_data.append(rf.to_ndarray().flatten())
            except Exception:
                pass

        if not audio_data:
            return np.array([], dtype=np.float32)
        return np.concatenate(audio_data)

    def _compute_speech_windows(self, audio_arr, sr=16000, max_window_sec=22.0):
        """
        Sử dụng Silero VAD v6 (kèm fallback năng lượng RMS thích ứng) để khoanh vùng chính xác
        các đoạn có tiếng nói, cắt sạch khoảng lặng/tiếng ồn trước khi đưa vào Whisper.
        """
        total_sec = len(audio_arr) / float(sr)
        if total_sec < 0.2:
            return [], []

        raw_islands = []
        try:
            from faster_whisper.vad import get_speech_timestamps, VadOptions
            vad_opts = VadOptions(
                threshold=0.32,
                neg_threshold=0.22,
                min_speech_duration_ms=120,
                max_speech_duration_s=18.0,
                min_silence_duration_ms=320,
                speech_pad_ms=200,
            )
            chunks = get_speech_timestamps(audio_arr, vad_options=vad_opts, sampling_rate=sr)
            for ch in chunks:
                s_sec = max(0.0, ch["start"] / float(sr))
                e_sec = min(total_sec, ch["end"] / float(sr))
                if e_sec - s_sec >= 0.14:
                    raw_islands.append((round(s_sec, 3), round(e_sec, 3)))
        except Exception as vad_err:
            print(f"[Info] Silero VAD fallback to adaptive RMS ({vad_err})", file=sys.stderr)
            raw_islands = []

        # Fallback năng lượng RMS thích ứng nếu VAD gặp lỗi hoặc audio quá đặc biệt
        if not raw_islands:
            frame_ms = 0.01
            frame_len = int(frame_ms * sr)
            num_frames = len(audio_arr) // frame_len
            if num_frames > 0:
                frames = audio_arr[:num_frames * frame_len].reshape(num_frames, frame_len)
                rms_env = np.sqrt(np.mean(frames ** 2, axis=1))
                noise_floor = float(np.percentile(rms_env, 15))
                speech_thresh = max(0.012, noise_floor * 2.2)
                is_speech = rms_env > speech_thresh
                in_sp = False
                sp_s = 0
                sil_cnt = 0
                min_sil_frames = 32  # 320ms
                min_sp_frames = 12   # 120ms
                for i in range(num_frames):
                    if is_speech[i]:
                        if not in_sp:
                            in_sp = True
                            sp_s = i
                        sil_cnt = 0
                    elif in_sp:
                        sil_cnt += 1
                        if sil_cnt >= min_sil_frames:
                            sp_e = i - sil_cnt + 1
                            if sp_e - sp_s >= min_sp_frames:
                                raw_islands.append((
                                    round(max(0.0, sp_s * frame_ms - 0.16), 3),
                                    round(min(total_sec, sp_e * frame_ms + 0.18), 3)
                                ))
                            in_sp = False
                            sil_cnt = 0
                if in_sp and (num_frames - sp_s) >= min_sp_frames:
                    raw_islands.append((
                        round(max(0.0, sp_s * frame_ms - 0.16), 3),
                        round(min(total_sec, num_frames * frame_ms + 0.18), 3)
                    ))

        if not raw_islands:
            return [], []

        # Gộp các đảo chồng chéo nhẹ trong danh sách thô, đồng thời chặn trần max_window_sec (<= 22s) để Batched GPU không bao giờ bị cắt cụt 30s
        merged_islands = [raw_islands[0]]
        for s_t, e_t in raw_islands[1:]:
            prev_s, prev_e = merged_islands[-1]
            if s_t <= prev_e + 0.12 and (e_t - prev_s) <= max_window_sec:
                merged_islands[-1] = (prev_s, max(prev_e, e_t))
            else:
                merged_islands.append((s_t, e_t))

        # Cắt nhỏ nếu có bất kỳ cụm nói đơn lẻ nào dài > 26s
        bounded_islands = []
        for s_t, e_t in merged_islands:
            cur_s = s_t
            while (e_t - cur_s) > 26.0:
                bounded_islands.append((round(cur_s, 3), round(cur_s + max_window_sec, 3)))
                cur_s += max_window_sec
            if e_t - cur_s >= 0.12:
                bounded_islands.append((round(cur_s, 3), round(e_t, 3)))
        merged_islands = bounded_islands

        # Nhóm các đảo lân cận thành cửa sổ tối đa <= max_window_sec để Whisper có đủ ngữ cảnh câu
        windows = []
        win_s, win_e = merged_islands[0]
        for s_t, e_t in merged_islands[1:]:
            gap = s_t - win_e
            if gap <= 1.0 and (e_t - win_s) <= max_window_sec:
                win_e = max(win_e, e_t)
            else:
                windows.append((round(win_s, 3), round(win_e, 3)))
                win_s, win_e = s_t, e_t
        windows.append((round(win_s, 3), round(win_e, 3)))

        return merged_islands, windows

    def _transcribe_window(self, sub_audio, t_offset: float, temperature=(0.0, 0.2)):
        """Giải mã một đoạn audio có tiếng nói sang danh sách word kèm timestamp gốc."""
        out_words = []
        if len(sub_audio) < int(0.12 * 16000):
            return out_words

        if self.engine_kind == "faster_whisper" and self.ct2_model is not None:
            segments_gen, _ = self.ct2_model.transcribe(
                sub_audio,
                language="vi",
                word_timestamps=True,
                condition_on_previous_text=False,
                vad_filter=False,
                beam_size=5,
                temperature=temperature,
                no_speech_threshold=0.65,
                log_prob_threshold=-1.2,
                compression_ratio_threshold=2.6,
                initial_prompt=None,
            )
            for seg in segments_gen:
                seg_words = list(seg.words or [])
                avg_prob = float(np.mean([w.probability for w in seg_words])) if seg_words else 1.0
                if _is_hallucinated_segment(seg.text, getattr(seg, "no_speech_prob", 0.0), avg_prob):
                    continue
                for w in seg_words:
                    cw = (w.word or "").strip()
                    if not cw:
                        continue
                    out_words.append({
                        "word": cw,
                        "start": round(t_offset + float(w.start), 3),
                        "end": round(t_offset + float(w.end), 3),
                        "probability": round(float(getattr(w, "probability", 1.0)), 3),
                    })
        elif self.model is not None:
            use_fp16 = self.device == "cuda"
            res = self.model.transcribe(
                sub_audio,
                word_timestamps=True,
                language="vi",
                condition_on_previous_text=False,
                initial_prompt=None,
                temperature=temperature,
                no_speech_threshold=0.65,
                logprob_threshold=-1.2,
                compression_ratio_threshold=2.6,
                beam_size=5,
                fp16=use_fp16,
                verbose=None,
            )
            for seg in res.get("segments", []):
                seg_words = seg.get("words") or []
                avg_prob = float(np.mean([float(w.get("probability", 1.0)) for w in seg_words])) if seg_words else 1.0
                if _is_hallucinated_segment(seg.get("text", ""), float(seg.get("no_speech_prob", 0.0)), avg_prob):
                    continue
                for w in seg_words:
                    cw = (w.get("word") or "").strip()
                    if not cw:
                        continue
                    out_words.append({
                        "word": cw,
                        "start": round(t_offset + float(w["start"]), 3),
                        "end": round(t_offset + float(w["end"]), 3),
                        "probability": round(float(w.get("probability", 1.0)), 3),
                    })
        return out_words

    def _transcribe_windows_batched_gpu(self, audio_arr, windows, sr=16000, progress_callback=None):
        """Giải mã hàng loạt các cửa sổ VAD trên GPU CUDA bằng BatchedInferencePipeline."""
        if (
            self.engine_kind != "faster_whisper"
            or self.ct2_model is None
            or self.device != "cuda"
            or len(windows) < 2
        ):
            return None

        try:
            from faster_whisper import BatchedInferencePipeline
            vram = float((self.runtime_cfg or {}).get("vram_gb", 6.0) or 6.0)
            batch_size = 10 if vram >= 7.5 else (6 if vram >= 5.5 else 4)
            batched_pipe = BatchedInferencePipeline(model=self.ct2_model)
            clip_ts = [{"start": float(w_s), "end": float(w_e)} for w_s, w_e in windows]

            if progress_callback:
                progress_callback(f"Đang giải mã song song GPU (Batched x{batch_size}) {len(windows)} cụm nói...", progress=36)

            segments_gen, _ = batched_pipe.transcribe(
                audio_arr,
                language="vi",
                word_timestamps=True,
                vad_filter=False,
                clip_timestamps=clip_ts,
                batch_size=batch_size,
                beam_size=5,
                temperature=0.0,
                no_speech_threshold=0.65,
                log_prob_threshold=-1.2,
                compression_ratio_threshold=2.6,
                initial_prompt=None,
            )

            out_words = []
            last_end_seen = 0.0
            total_span = max(1.0, float(windows[-1][1]))
            for seg in segments_gen:
                seg_words = list(seg.words or [])
                avg_prob = float(np.mean([w.probability for w in seg_words])) if seg_words else 1.0
                if _is_hallucinated_segment(seg.text, getattr(seg, "no_speech_prob", 0.0), avg_prob):
                    continue
                for w in seg_words:
                    cw = (w.word or "").strip()
                    if not cw:
                        continue
                    w_s = round(float(w.start), 3)
                    w_e = round(float(w.end), 3)
                    last_end_seen = max(last_end_seen, w_e)
                    out_words.append({
                        "word": cw,
                        "start": w_s,
                        "end": w_e,
                        "probability": round(float(getattr(w, "probability", 1.0)), 3),
                    })
                if progress_callback:
                    pct = min(80, 38 + int((last_end_seen / total_span) * 42))
                    progress_callback(f"Đang giải mã lời thoại GPU ({int(last_end_seen)}s/{int(total_span)}s)...", progress=pct)
            return out_words
        except Exception as batch_err:
            print(f"[Info] Batched GPU fallback to sequential windows ({batch_err})", file=sys.stderr)
            return None

    @staticmethod
    def _filter_ghost_words(words, audio_arr, sr=16000):
        """Loại bỏ từ ảo giác (probability cực thấp tại vùng không có năng lượng tiếng nói)."""
        if not words or len(audio_arr) < 160:
            return words

        frame_len = int(0.01 * sr)
        n_frames = len(audio_arr) // frame_len
        if n_frames <= 0:
            return words
        frames = audio_arr[:n_frames * frame_len].reshape(n_frames, frame_len)
        rms_env = np.sqrt(np.mean(frames ** 2, axis=1))
        noise_floor = float(np.percentile(rms_env, 15))
        speech_floor = max(0.010, noise_floor * 2.0)

        kept = []
        for w in words:
            cw = (w.get("word") or "").strip()
            if not cw or not any(ch.isalnum() for ch in cw):
                continue
            s_t = float(w.get("start", 0.0))
            e_t = float(w.get("end", s_t))
            prob = float(w.get("probability", 1.0))
            if e_t <= s_t and prob < 0.35:
                continue

            s_smp = max(0, int(s_t * sr))
            e_smp = min(len(audio_arr), max(s_smp + 1, int(e_t * sr)))
            word_rms = float(np.sqrt(np.mean(audio_arr[s_smp:e_smp] ** 2))) if e_smp > s_smp else 0.0
            if prob < 0.16 and word_rms < speech_floor:
                continue
            kept.append(w)
        return kept

    @staticmethod
    def _deduplicate_words(words):
        """Khử trùng các từ chồng chéo ranh giới hoặc lặp nhân bản từ nhiều pass."""
        if len(words) <= 1:
            return words
        sorted_w = sorted(words, key=lambda x: (float(x["start"]), -float(x.get("probability", 1.0)), float(x["end"])))
        deduped = []
        for w in sorted_w:
            tok = _clean_word_token(w.get("word", ""))
            if not deduped:
                deduped.append(w)
                continue
            prev = deduped[-1]
            p_tok = _clean_word_token(prev.get("word", ""))
            if tok and tok == p_tok:
                s1, e1 = float(prev["start"]), float(prev["end"])
                s2, e2 = float(w["start"]), float(w["end"])
                inter = max(0.0, min(e1, e2) - max(s1, s2))
                min_dur = max(0.05, min(e1 - s1, e2 - s2))
                iou_overlap = inter / min_dur
                if iou_overlap >= 0.40 or (abs(s1 - s2) <= 0.12 and abs(e1 - e2) <= 0.15):
                    if float(w.get("probability", 1.0)) > float(prev.get("probability", 1.0)):
                        deduped[-1] = w
                    continue
            deduped.append(w)
        return deduped

    def _recover_missing_islands(self, audio_arr, vad_islands, words, sr=16000):
        """Kiểm tra một lượt nếu có đảo VAD nói rõ (>= 0.40s) bị Whisper bỏ sót 0 chữ thì thu hồi lại."""
        if not vad_islands:
            return words

        recovered = []
        total_sec = len(audio_arr) / float(sr)
        for is_s, is_e in vad_islands:
            if is_e - is_s < 0.40:
                continue
            has_word = any((float(w["end"]) >= is_s - 0.10 and float(w["start"]) <= is_e + 0.10) for w in words)
            if has_word:
                continue

            s_smp = max(0, int(is_s * sr))
            e_smp = min(len(audio_arr), int(is_e * sr))
            if e_smp <= s_smp:
                continue
            seg_arr = audio_arr[s_smp:e_smp]
            peak = float(np.max(np.abs(seg_arr)))
            if peak < 0.04:
                continue

            pad_s = max(0.0, is_s - 0.12)
            pad_e = min(total_sec, is_e + 0.12)
            sub = audio_arr[int(pad_s * sr):int(pad_e * sr)]
            got = self._transcribe_window(sub, pad_s, temperature=0.0)
            for gw in got:
                if float(gw["end"]) >= is_s - 0.08 and float(gw["start"]) <= is_e + 0.08:
                    recovered.append(gw)

        if recovered:
            combined = self._filter_ghost_words(words + recovered, audio_arr, sr=sr)
            return self._deduplicate_words(combined)
        return words

    def transcribe(self, video_path, model_size="turbo", device="auto", progress_callback=None):
        """Nhận dạng lời thoại nguyên văn (word-level timestamps) chuẩn xác cao kèm bộ nhớ đệm."""
        self.model_size = model_size
        self.device = device

        cache_file = None
        if os.environ.get("AUTOCUT_FORCE_TRANSCRIBE") != "1":
            try:
                cache_key_v5 = compute_file_fingerprint(video_path, extra=f"whisper_{model_size}_verbatim_v5")
                cache_file = os.path.join(get_autocut_cache_dir("transcripts"), f"{cache_key_v5}.json")
                if os.path.isfile(cache_file):
                    with open(cache_file, "r", encoding="utf-8") as cf:
                        cached = json.load(cf)
                    if isinstance(cached, dict) and cached.get("words") and cached.get("metadata"):
                        if progress_callback:
                            progress_callback("Đã nạp Transcript nguyên văn v5 từ bộ nhớ đệm (siêu tốc).", progress=100)
                        return cached["words"], cached["metadata"]
                cache_key_v4 = compute_file_fingerprint(video_path, extra=f"whisper_{model_size}_verbatim_v4")
                cache_file_v4 = os.path.join(get_autocut_cache_dir("transcripts"), f"{cache_key_v4}.json")
                if os.path.isfile(cache_file_v4):
                    with open(cache_file_v4, "r", encoding="utf-8") as cf4:
                        cached4 = json.load(cf4)
                    if isinstance(cached4, dict) and cached4.get("words") and cached4.get("metadata"):
                        fixed_words = apply_local_phonetic_fixes(cached4["words"])
                        if progress_callback:
                            progress_callback("Đã nạp Transcript & chuẩn hóa thuật ngữ từ bộ nhớ đệm.", progress=100)
                        return fixed_words, cached4["metadata"]
            except Exception:
                pass
        else:
            try:
                cache_key = compute_file_fingerprint(video_path, extra=f"whisper_{model_size}_verbatim_v5")
                cache_file = os.path.join(get_autocut_cache_dir("transcripts"), f"{cache_key}.json")
            except Exception:
                cache_file = None

        self.load_model(progress_callback)

        if progress_callback:
            progress_callback("Đang trích xuất & cân bằng âm thanh lời thoại...", progress=20)

        audio_arr = self.extract_audio_as_array(video_path, target_sr=16000, normalize_speech=True)
        sr = 16000
        total_duration = round(len(audio_arr) / float(sr), 3) if len(audio_arr) > 0 else 0.0

        if progress_callback:
            progress_callback("Đang quét Silero VAD phân tách vùng tiếng nói & khoảng lặng...", progress=32)

        vad_islands, windows = self._compute_speech_windows(audio_arr, sr=sr, max_window_sec=22.0)

        words_list = []
        if windows:
            batched_words = self._transcribe_windows_batched_gpu(
                audio_arr, windows, sr=sr, progress_callback=progress_callback
            )
            if batched_words is not None:
                words_list = batched_words
            else:
                n_win = len(windows)
                for idx, (w_s, w_e) in enumerate(windows):
                    s_smp = max(0, int(w_s * sr))
                    e_smp = min(len(audio_arr), int(w_e * sr))
                    sub = audio_arr[s_smp:e_smp]
                    win_words = self._transcribe_window(sub, w_s, temperature=(0.0, 0.2))
                    words_list.extend(win_words)
                    if progress_callback:
                        pct = 35 + int(((idx + 1) / max(1, n_win)) * 45)
                        progress_callback(f"Đang nhận dạng lời thoại ({idx + 1}/{n_win} cụm nói)...", progress=pct)

        if progress_callback:
            progress_callback("Đang lọc nhiễu ảo giác, đối soát vùng sót & sửa thuật ngữ...", progress=84)

        words_list = self._filter_ghost_words(words_list, audio_arr, sr=sr)
        words_list = self._deduplicate_words(words_list)
        words_list = self._recover_missing_islands(audio_arr, vad_islands, words_list, sr=sr)
        words_list = apply_local_phonetic_fixes(words_list)

        # Gắn ID chuẩn
        for i, w in enumerate(words_list):
            if "id" not in w:
                w["id"] = f"w_{i}"

        with av.open(video_path) as container:
            video_stream = _find_real_video_stream(container, video_path)
            audio_stream = next((s for s in container.streams if s.type == "audio"), None)
            real_dur = container.duration / 1000000.0 if container.duration else total_duration
            metadata = {
                "duration": real_dur or total_duration,
                "width": video_stream.width if video_stream else 0,
                "height": video_stream.height if video_stream else 0,
                "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
                "codec": video_stream.codec_context.name if video_stream else (audio_stream.codec_context.name if audio_stream else "unknown"),
                "has_audio": audio_stream is not None,
                "has_video": video_stream is not None,
                "is_audio_only": (video_stream is None) and (audio_stream is not None),
            }

        if cache_file and words_list:
            try:
                tmp_cache = f"{cache_file}.{os.getpid()}.tmp"
                with open(tmp_cache, "w", encoding="utf-8") as cf:
                    json.dump({"words": words_list, "metadata": metadata}, cf, ensure_ascii=False)
                os.replace(tmp_cache, cache_file)
            except Exception:
                pass

        if progress_callback:
            progress_callback("Transcription completed successfully.", progress=100)

        return words_list, metadata
