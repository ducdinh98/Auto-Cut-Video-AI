import os
import sys
import subprocess
import shutil
import winreg
import re
import uuid

from cache_utils import get_autocut_cache_dir, compute_file_fingerprint
from hardware_dispatcher import probe_working_gpu_encoders, get_optimal_runtime_config

def resolve_ffmpeg():
    """Tự động tìm kiếm và cấu hình đường dẫn FFmpeg trong PATH."""
    # 0. Ưu tiên kiểm tra thư mục bin đi kèm app (trong dự án hoặc trong package resources)
    possible_bin_dirs = [
        os.environ.get("FFMPEG_BIN"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "bin"),
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "bin"),
        os.path.join(os.path.dirname(sys.executable), "..", "bin")
    ]
    for bdir in possible_bin_dirs:
        if bdir and os.path.isdir(bdir):
            if os.path.exists(os.path.join(bdir, "ffmpeg.exe")) and os.path.exists(os.path.join(bdir, "ffprobe.exe")):
                os.environ["PATH"] = os.path.abspath(bdir) + os.pathsep + os.environ.get("PATH", "")
                return True

    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
        
    # Thử lấy từ PATH cập nhật trong Registry
    for hive, subkey in [
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")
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
            
    # Thử tìm trong thư mục cài đặt mặc định của Winget
    user_profile = os.environ.get("USERPROFILE", "")
    winget_packages = os.path.join(user_profile, "AppData", "Local", "Microsoft", "WinGet", "Packages")
    if os.path.isdir(winget_packages):
        for root, dirs, files in os.walk(winget_packages):
            if "ffmpeg.exe" in files and "ffprobe.exe" in files:
                bin_dir = root
                os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
                return True
                
    return False

# Chạy giải quyết FFmpeg tại thời điểm load module
resolve_ffmpeg()

class VideoProcessor:
    def __init__(self):
        self.ffmpeg_path = shutil.which("ffmpeg")
        self.ffprobe_path = shutil.which("ffprobe")

    def _map_time_to_final(self, t_orig, keep_segments):
        if not keep_segments:
            return t_orig
        t_final = 0.0
        for seg in keep_segments:
            s, e = float(seg["start"]), float(seg["end"])
            if t_orig < s:
                return t_final
            elif s <= t_orig <= e:
                return t_final + (t_orig - s)
            else:
                t_final += (e - s)
        return t_final

    def check_ffmpeg(self):
        return self.ffmpeg_path is not None

    def detect_gpu_encoders(self):
        """Kiểm tra thực tế bộ mã hóa GPU nào hoạt động trên máy hiện tại (NVENC / QSV / AMF)."""
        if not self.check_ffmpeg():
            return []

        try:
            probe_res = probe_working_gpu_encoders(ffmpeg_path=self.ffmpeg_path)
            if isinstance(probe_res, dict) and "gpus" in probe_res:
                return probe_res["gpus"]
        except Exception:
            pass

        try:
            result = subprocess.run(
                [self.ffmpeg_path, "-encoders"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            output = result.stdout
            gpus = []
            if "h264_nvenc" in output:
                gpus.append("nvidia")
            if "h264_qsv" in output:
                gpus.append("intel")
            if "h264_amf" in output:
                gpus.append("amd")
            return gpus
        except Exception:
            return []

    def generate_video_proxy(self, video_path, cache_dir=None, height=540, progress_callback=None):
        """
        Sinh file Video Proxy siêu nhẹ (H.264 / AAC, 540p/720p, bitrate thấp)
        Tự động tận dụng phần cứng GPU (NVIDIA NVENC, Intel QSV, AMD AMF) hoặc fallback sang CPU.
        Đảm bảo phát mượt mà trên UI Electron không bị giật lag với video 4K/60fps.
        """
        if not self.check_ffmpeg():
            raise FileNotFoundError("Không tìm thấy FFmpeg để tạo video proxy.")

        video_path = os.path.abspath(video_path)
        vhash = compute_file_fingerprint(video_path, extra=f"8bit_v3_{height}")[:12]

        if not cache_dir:
            cache_dir = get_autocut_cache_dir("proxies")
        else:
            os.makedirs(cache_dir, exist_ok=True)

        stem = os.path.splitext(os.path.basename(video_path))[0]
        proxy_filename = f"{stem}_{vhash}_proxy.mp4"
        proxy_path = os.path.join(cache_dir, proxy_filename)

        # Dọn dẹp các file proxy cũ (ví dụ bản 10-bit cũ) của cùng video này
        try:
            for fname in os.listdir(cache_dir):
                if fname.startswith(f"{stem}_") and fname.endswith("_proxy.mp4") and fname != proxy_filename:
                    try:
                        os.remove(os.path.join(cache_dir, fname))
                    except Exception:
                        pass
        except Exception:
            pass

        # Kiểm tra nếu proxy đã tồn tại và hợp lệ (> 10KB)
        if os.path.exists(proxy_path) and os.path.getsize(proxy_path) > 10240:
            if progress_callback:
                progress_callback("Video proxy đã có sẵn trong bộ nhớ đệm.", progress=100)
            return proxy_path

        if progress_callback:
            progress_callback("Đang tạo video proxy siêu nhẹ cho timeline...", progress=15)

        gpu_encoders = self.detect_gpu_encoders()
        # Bắt buộc ép về 8-bit yuv420p để trình phát HTML5 <video> của Chromium/Electron giải mã mượt 100%
        scale_vf = f"scale=-2:{height},format=yuv420p"

        gpu_attempts = []
        if "nvidia" in gpu_encoders:
            gpu_attempts.append((
                "NVIDIA NVENC",
                ["-hwaccel", "auto"],
                ["-c:v", "h264_nvenc", "-profile:v", "main", "-preset", "p1", "-cq", "28"]
            ))
        if "intel" in gpu_encoders:
            gpu_attempts.append((
                "Intel QSV",
                ["-hwaccel", "auto"],
                ["-c:v", "h264_qsv", "-profile:v", "main", "-global_quality", "28"]
            ))
        if "amd" in gpu_encoders:
            gpu_attempts.append((
                "AMD AMF",
                ["-hwaccel", "auto"],
                ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "28", "-qp_p", "28"]
            ))

        for label, hw_args, enc_args in gpu_attempts:
            try:
                cmd_gpu = [
                    self.ffmpeg_path, "-y",
                    *hw_args,
                    "-i", video_path,
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-vf", scale_vf,
                    "-pix_fmt", "yuv420p",
                    *enc_args,
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    proxy_path
                ]
                res = subprocess.run(
                    cmd_gpu,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
                )
                if res.returncode == 0 and os.path.exists(proxy_path) and os.path.getsize(proxy_path) > 1024:
                    if progress_callback:
                        progress_callback(f"Tạo video proxy thành công bằng {label}.", progress=100)
                    return proxy_path
            except Exception:
                pass

        # Fallback CPU (libx264 ultrafast, crf 28)
        cmd_cpu = [
            self.ffmpeg_path, "-y",
            "-i", video_path,
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", scale_vf,
            "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-profile:v", "main", "-preset", "ultrafast", "-crf", "28",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            proxy_path
        ]
        res = subprocess.run(
            cmd_cpu,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )
        if res.returncode != 0:
            raise RuntimeError(f"Lỗi khi tạo video proxy qua CPU: {res.stderr.decode('utf-8', errors='ignore')[:300]}")

        if progress_callback:
            progress_callback("Tạo video proxy thành công qua CPU.", progress=100)
        return proxy_path

    def generate_filmstrip(self, video_path, cache_dir=None, interval_sec=1.0, thumb_width=160, thumb_height=90, progress_callback=None):
        """
        Trích xuất filmstrip thumbnails định kỳ (mỗi 1s hoặc 2s một frame)
        để hiển thị dải hình ảnh preview liên tục trên timeline giống CapCut / Premiere Pro.
        """
        import json
        if not self.check_ffmpeg():
            raise FileNotFoundError("Không tìm thấy FFmpeg để tạo filmstrip.")

        video_path = os.path.abspath(video_path)
        vhash = compute_file_fingerprint(video_path, extra=f"fs_{interval_sec}_{thumb_width}x{thumb_height}")[:12]

        if not cache_dir:
            cache_dir = os.path.join(get_autocut_cache_dir("filmstrips"), vhash)
        os.makedirs(cache_dir, exist_ok=True)

        meta_file = os.path.join(cache_dir, "filmstrip_meta.json")
        if os.path.exists(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                    if meta.get("count", 0) > 0:
                        return meta
            except Exception:
                pass

        if progress_callback:
            progress_callback("Đang tạo filmstrip preview cho timeline...", progress=30)

        thumb_pattern = os.path.join(cache_dir, "thumb_%04d.jpg")
        vf_str = f"fps=1/{interval_sec},scale={thumb_width}:{thumb_height}:force_original_aspect_ratio=decrease,pad={thumb_width}:{thumb_height}:(ow-iw)/2:(oh-ih)/2"
        cmd_hw = [
            self.ffmpeg_path, "-y",
            "-hwaccel", "auto",
            "-i", video_path,
            "-vf", vf_str,
            "-q:v", "4",
            thumb_pattern
        ]
        res = subprocess.run(
            cmd_hw,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )
        if res.returncode != 0:
            cmd_sw = [
                self.ffmpeg_path, "-y",
                "-i", video_path,
                "-vf", vf_str,
                "-q:v", "4",
                thumb_pattern
            ]
            res = subprocess.run(
                cmd_sw,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            if res.returncode != 0:
                raise RuntimeError(f"Lỗi khi trích xuất filmstrip: {res.stderr.decode('utf-8', errors='ignore')[:300]}")

        thumbs = sorted([f for f in os.listdir(cache_dir) if f.startswith("thumb_") and f.endswith(".jpg")])
        meta = {
            "video_path": video_path,
            "cache_dir": cache_dir,
            "interval_sec": interval_sec,
            "thumb_width": thumb_width,
            "thumb_height": thumb_height,
            "count": len(thumbs),
            "thumbs": thumbs
        }
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        if progress_callback:
            progress_callback(f"Đã tạo filmstrip {len(thumbs)} khung hình.", progress=100)
        return meta


    def cut_lossless(self, video_path, keep_segments, output_path, progress_callback=None):
        """
        Cắt ghép video không mã hóa lại (Lossless Copy) dùng FFmpeg Concat Demuxer.
        Nhanh, không làm giảm chất lượng, tuy nhiên có thể lệch ở các keyframe.
        """
        if not self.check_ffmpeg():
            raise FileNotFoundError("Không tìm thấy FFmpeg trên máy tính.")

        if not keep_segments:
            raise ValueError("Không có đoạn video nào được chọn để giữ lại.")

        temp_dir = get_autocut_cache_dir("temp")
        concat_file_path = os.path.join(temp_dir, f"concat_list_{uuid.uuid4().hex[:8]}.txt")

        # Ghi danh sách file concat
        # Dùng format:
        # file 'path_to_video'
        # inpoint 10.0
        # outpoint 20.0
        with open(concat_file_path, "w", encoding="utf-8") as f:
            for seg in keep_segments:
                # FFmpeg concat demuxer cần đường dẫn tuyệt đối dạng forward slash hoặc escaped
                abs_path = os.path.abspath(video_path).replace("\\", "/")
                f.write(f"file '{abs_path}'\n")
                f.write(f"inpoint {seg['start']:.3f}\n")
                f.write(f"outpoint {seg['end']:.3f}\n")

        # Chạy FFmpeg concat command
        # ffmpeg -y -f concat -safe 0 -i concat_list.txt -c copy output.mp4
        cmd = [
            self.ffmpeg_path,
            "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", concat_file_path,
            "-c", "copy",
            output_path
        ]

        if progress_callback:
            progress_callback("Running lossless export...", progress=10)

        try:
            # Concat demuxer chạy rất nhanh nên ta dùng subprocess.run
            process = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )

            if progress_callback:
                progress_callback("Clean up temp files...", progress=90)

            # Xóa file tạm
            if os.path.exists(concat_file_path):
                os.remove(concat_file_path)

            if process.returncode != 0:
                raise RuntimeError(f"FFmpeg error: {process.stderr}")

            if progress_callback:
                progress_callback("Lossless export completed!", progress=100)

            return True
        except Exception as e:
            if os.path.exists(concat_file_path):
                os.remove(concat_file_path)
            raise e

    def _run_ffmpeg(self, cmd, total_output_duration, filter_file_path, progress_callback=None):
        """Chạy tiến trình FFmpeg, theo dõi tiến trình và bắt lỗi stderr chi tiết."""
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )

        time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")
        stderr_lines = []
        
        while True:
            line = process.stderr.readline()
            if not line:
                break
            stderr_lines.append(line)
            
            # Phân tích tiến trình
            match = time_pattern.search(line)
            if match and total_output_duration > 0:
                hours, minutes, seconds = match.groups()
                current_time = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                progress_percent = min(98, int((current_time / total_output_duration) * 100))
                if progress_callback:
                    progress_callback(f"Processing video: {progress_percent}% completed", progress=progress_percent)

        process.wait()

        # Dọn dẹp script filter
        if os.path.exists(filter_file_path):
            try:
                os.remove(filter_file_path)
            except Exception:
                pass

        if process.returncode != 0:
            stderr_output = "".join(stderr_lines)
            raise RuntimeError(f"FFmpeg error code {process.returncode}. Errors:\n{stderr_output}")

        return True

    def _resolve_rnnoise_filter(self) -> str:
        """Tìm model mạng nơ-ron RNNoise (bd.rnnn), ưu tiên bản cache đường dẫn sạch cho FFmpeg arnndn."""
        cache_dir = get_autocut_cache_dir("models/rnnoise")
        cache_model = os.path.join(cache_dir, "bd.rnnn")
        if not os.path.isfile(cache_model):
            candidates = [
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "rnnoise", "bd.rnnn"),
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "models", "rnnoise", "bd.rnnn"),
                os.path.join(os.path.dirname(sys.executable), "..", "models", "rnnoise", "bd.rnnn"),
            ]
            env_models = os.environ.get("MODELS_DIR", "").strip()
            if env_models:
                candidates.insert(0, os.path.join(env_models, "rnnoise", "bd.rnnn"))
            for cand in candidates:
                cand_abs = os.path.abspath(cand)
                if os.path.isfile(cand_abs):
                    try:
                        os.makedirs(cache_dir, exist_ok=True)
                        shutil.copy2(cand_abs, cache_model)
                    except Exception:
                        cache_model = cand_abs
                    break

        if os.path.isfile(cache_model):
            m_clean = cache_model.replace("\\", "/").replace(":", "\\:")
            return f"highpass=f=65,arnndn=m='{m_clean}':mix=0.85"
        return "highpass=f=65,afftdn=nf=-22"

    def cut_accurate(self, video_path, keep_segments, output_path, export_settings, progress_callback=None):
        """
        Cắt ghép video chính xác ở cấp độ frame (Re-encode).
        Áp dụng audio crossfade 0.05s ở mỗi vết cắt để không bị bụp âm thanh.
        Tự động fallback về CPU nếu GPU bị lỗi.
        """
        if not self.check_ffmpeg():
            raise FileNotFoundError("Không tìm thấy FFmpeg trên máy tính.")

        if not keep_segments:
            raise ValueError("Không có đoạn video nào được chọn để giữ lại.")

        temp_dir = get_autocut_cache_dir("temp")
        run_uid = uuid.uuid4().hex[:8]
        filter_file_path = os.path.join(temp_dir, f"ffmpeg_filters_{run_uid}.txt")
        ass_file_path = None

        audio_extensions = ('.mp3', '.wav', '.m4a', '.flac', '.aac', '.ogg', '.wma')
        is_audio_output = output_path.lower().endswith(audio_extensions) or export_settings.get("is_audio_only", False)

        # 1. Tạo chuỗi filter complex
        filter_lines = []
        n_segs = len(keep_segments)

        is_burn_only = export_settings.get("burn_only", False)
        thumbnail_path = export_settings.get("thumbnail_path")
        has_thumb = bool(thumbnail_path and os.path.exists(thumbnail_path) and not is_audio_output)
        thumb_dur = float(export_settings.get("thumbnail_duration", 0.08))

        # Always parse dimensions
        meta = export_settings.get("metadata", {})
        width = meta.get("width")
        height = meta.get("height")
        fps = meta.get("fps", 30.0)
        if not width or not height:
            try:
                import av
                with av.open(video_path) as c:
                    vs = next((s for s in c.streams if s.type == 'video'), None)
                    if vs:
                        width = vs.width
                        height = vs.height
                        fps = float(vs.average_rate) if vs.average_rate else 30.0
            except Exception:
                width = 1080
                height = 1920

        if has_thumb:
            filter_lines.append(f"[1:v]scale={width}:{height},setsar=1,fps={fps}[vthumb];")
            filter_lines.append(f"aevalsrc=0:d={thumb_dur:.3f}:s=44100[athumb];")

        enable_denoise = export_settings.get("enable_denoise", False)
        enable_loudnorm = export_settings.get("enable_loudnorm", False)
        audio_filters = []
        if enable_denoise:
            audio_filters.append(self._resolve_rnnoise_filter())
        if enable_loudnorm:
            audio_filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        af_chain = ",".join(audio_filters)

        # Xử lý các đoạn B-Roll nếu có
        broll_segments = export_settings.get("broll_segments", [])
        active_brolls = []
        if broll_segments and not is_audio_output:
            for b in broll_segments:
                b_path = b.get("path")
                if not b_path or not os.path.isfile(b_path):
                    continue
                orig_s = float(b.get("start", 0))
                orig_e = float(b.get("end", orig_s + 3.0))
                base_b_start = float(b.get("broll_start", 0.0) or 0.0)
                if orig_e <= orig_s:
                    continue

                if is_burn_only or not keep_segments:
                    active_brolls.append({
                        "path": b_path,
                        "start": orig_s,
                        "end": orig_e,
                        "src_start": base_b_start
                    })
                else:
                    for seg in keep_segments:
                        s, e = float(seg["start"]), float(seg["end"])
                        ov_s = max(orig_s, s)
                        ov_e = min(orig_e, e)
                        if ov_e - ov_s > 0.1:
                            fin_s = self._map_time_to_final(ov_s, keep_segments)
                            fin_e = self._map_time_to_final(ov_e, keep_segments)
                            active_brolls.append({
                                "path": b_path,
                                "start": fin_s,
                                "end": fin_e,
                                "src_start": base_b_start + max(0.0, ov_s - orig_s)
                            })

        if active_brolls:
            # Khi có B-Roll cần overlay, luôn dùng nhánh multi-input chuẩn để không bị bỏ qua B-Roll
            is_burn_only = False

        if is_burn_only and not is_audio_output:
            sub_settings = export_settings.get("subtitle_settings", {})
            words = export_settings.get("words", [])
            burn_subtitles = sub_settings.get("burn_subtitles", False) and len(words) > 0
            
            if burn_subtitles:
                ass_file_path = os.path.join(temp_dir, f"autocut_subtitles_{run_uid}.ass")
                try:
                    from subtitle_processor import create_ass_subtitle_file
                    create_ass_subtitle_file(words, None, sub_settings, ass_file_path, video_width=width, video_height=height)
                    ass_path_clean = ass_file_path.replace("\\", "/").replace(":", "\\:")
                    
                    font_dirs = []
                    user_font_dir = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts").replace("\\", "/").replace(":", "\\:")
                    if os.path.isdir(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts")):
                        font_dirs.append(user_font_dir)
                        
                    font_file_path = sub_settings.get("font_file_path")
                    if font_file_path and os.path.isfile(font_file_path):
                        f_dir = os.path.dirname(font_file_path).replace("\\", "/").replace(":", "\\:")
                        if f_dir not in font_dirs:
                            font_dirs.append(f_dir)
                            
                    font_dir_arg = ""
                    if font_dirs:
                        font_dir_arg = f":fontsdir='{';'.join(font_dirs)}'"
                        
                    filter_lines.append(f"[0:v]subtitles='{ass_path_clean}'{font_dir_arg}[subv];")
                except Exception as sub_err:
                    print(f"[Warning] Failed to generate subtitles in burn_only: {sub_err}", file=sys.stderr)
                    filter_lines.append(f"[0:v]null[subv];")
                    ass_file_path = None
            else:
                filter_lines.append(f"[0:v]null[subv];")

            if has_thumb:
                if af_chain:
                    filter_lines.append(f"[vthumb][athumb][subv][0:a]concat=n=2:v=1:a=1[outv][raw_outa];")
                    filter_lines.append(f"[raw_outa]{af_chain}[outa]")
                else:
                    filter_lines.append(f"[vthumb][athumb][subv][0:a]concat=n=2:v=1:a=1[outv][outa]")
            else:
                filter_lines.append(f"[subv]copy[outv];")
                if af_chain:
                    filter_lines.append(f"[0:a]{af_chain}[outa]")
                else:
                    filter_lines.append(f"[0:a]anull[outa]")
        elif is_audio_output:
            for i, seg in enumerate(keep_segments):
                start = seg["start"]
                end = seg["end"]
                dur = end - start
                
                # Audio trim & micro-fade (0.018s để chống bụp âm thanh mà không làm cụt chữ cuối)
                if dur > 0.06:
                    fade_in = f"afade=t=in:st=0:d=0.018"
                    fade_out = f"afade=t=out:st={dur-0.018:.3f}:d=0.018"
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,{fade_in},{fade_out}[a{i}];")
                else:
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{i}];")

            concat_inputs = "".join([f"[a{i}]" for i in range(n_segs)])
            if af_chain:
                filter_lines.append(f"{concat_inputs}concat=n={n_segs}:v=0:a=1[raw_outa];")
                filter_lines.append(f"[raw_outa]{af_chain}[outa]")
            else:
                filter_lines.append(f"{concat_inputs}concat=n={n_segs}:v=0:a=1[outa]")
        else:
            for i, seg in enumerate(keep_segments):
                start = seg["start"]
                end = seg["end"]
                dur = end - start
                
                # Video trim
                filter_lines.append(f"[0:v]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v{i}];")
                
                # Audio trim & micro-fade (0.018s để chống bụp âm thanh mà không làm cụt chữ cuối)
                if dur > 0.06:
                    fade_in = f"afade=t=in:st=0:d=0.018"
                    fade_out = f"afade=t=out:st={dur-0.018:.3f}:d=0.018"
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,{fade_in},{fade_out}[a{i}];")
                else:
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{i}];")

            if has_thumb:
                concat_inputs = "[vthumb][athumb]" + "".join([f"[v{i}][a{i}]" for i in range(n_segs)])
                n_concat = n_segs + 1
            else:
                concat_inputs = "".join([f"[v{i}][a{i}]" for i in range(n_segs)])
                n_concat = n_segs
            
            sub_settings = export_settings.get("subtitle_settings", {})
            words = export_settings.get("words", [])
            burn_subtitles = sub_settings.get("burn_subtitles", False) and len(words) > 0

            ass_file_path = None
            if burn_subtitles:
                try:
                    from subtitle_processor import create_ass_subtitle_file
                    ass_file_path = os.path.join(temp_dir, f"autocut_subtitles_{run_uid}.ass")
                    create_ass_subtitle_file(words, keep_segments, sub_settings, ass_file_path, video_width=width, video_height=height)
                    
                    ass_path_clean = ass_file_path.replace("\\", "/").replace(":", "\\:")
                    
                    font_dirs = []
                    user_font_dir = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts").replace("\\", "/").replace(":", "\\:")
                    if os.path.isdir(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts")):
                        font_dirs.append(user_font_dir)
                        
                    font_file_path = sub_settings.get("font_file_path")
                    if font_file_path and os.path.isfile(font_file_path):
                        f_dir = os.path.dirname(font_file_path).replace("\\", "/").replace(":", "\\:")
                        if f_dir not in font_dirs:
                            font_dirs.append(f_dir)
                            
                    font_dir_arg = ""
                    if font_dirs:
                        font_dir_arg = f":fontsdir='{';'.join(font_dirs)}'"
                        
                except Exception as sub_err:
                    print(f"[Warning] Failed to generate subtitles: {sub_err}", file=sys.stderr)
                    ass_file_path = None

            audio_dest = "[raw_outa]" if af_chain else "[outa]"
            filter_lines.append(f"{concat_inputs}concat=n={n_concat}:v=1:a=1[concatv]{audio_dest};")

            # 1. Overlay B-roll lên trên video đã concat
            broll_base_in = 1 + (1 if has_thumb else 0)
            cur_v = "[concatv]"
            for idx, b_item in enumerate(active_brolls):
                b_in = broll_base_in + idx
                b_dur = b_item["end"] - b_item["start"]
                b_start = b_item["start"]
                b_end = b_item["end"]
                b_src_start = b_item.get("src_start", 0)
                filter_lines.append(
                    f"[{b_in}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                    f"trim=start={b_src_start:.3f}:duration={b_dur:.3f},"
                    f"setpts=PTS-STARTPTS+{b_start:.3f}/TB[bv{idx}];"
                )
                next_v = f"[bov{idx}]"
                filter_lines.append(
                    f"{cur_v}[bv{idx}]overlay=x=0:y=0:enable='between(t,{b_start:.3f},{b_end:.3f})':eof_action=pass{next_v};"
                )
                cur_v = next_v

            # 2. Burn phụ đề lên trên cùng
            if ass_file_path:
                filter_lines.append(f"{cur_v}subtitles='{ass_path_clean}'{font_dir_arg}[outv];")
            else:
                filter_lines.append(f"{cur_v}copy[outv];")
            if af_chain:
                filter_lines.append(f"[raw_outa]{af_chain}[outa]")

        # Ghi các dòng lọc vào file script
        with open(filter_file_path, "w", encoding="utf-8") as f:
            f.write("\n".join(filter_lines))

        # 2. Định dạng xuất
        if is_audio_output:
            ext = os.path.splitext(output_path)[1].lower()
            if ext == ".mp3":
                a_encoder_args = ["-c:a", "libmp3lame", "-b:a", "192k"]
            elif ext == ".wav":
                a_encoder_args = ["-c:a", "pcm_s16le"]
            elif ext in [".m4a", ".aac"]:
                a_encoder_args = ["-c:a", "aac", "-b:a", "192k"]
            elif ext == ".flac":
                a_encoder_args = ["-c:a", "flac"]
            elif ext == ".ogg":
                a_encoder_args = ["-c:a", "libvorbis", "-q:a", "5"]
            else:
                a_encoder_args = ["-c:a", "aac", "-b:a", "192k"]

            cmd = [
                self.ffmpeg_path,
                "-y",
                "-i", video_path,
                "-filter_complex_script", filter_file_path,
                "-map", "[outa]",
                *a_encoder_args,
                output_path
            ]
        else:
            raw_gpu = (export_settings.get("gpu", "auto") or "auto").lower().strip()
            format_ext = export_settings.get("format", "mp4").lower()
            codec = export_settings.get("codec", "h264").lower()

            rt_cfg = get_optimal_runtime_config(gpu_pref=raw_gpu, ffmpeg_path=self.ffmpeg_path)
            gpus_supported = rt_cfg["working_encoders"]
            av1_supported = rt_cfg["av1_encoders"]
            cpu_preset = rt_cfg["cpu_preset"]
            gpu = rt_cfg["best_gpu"]

            v_encoder = "libx264"
            a_encoder = "aac"
            encoder_args = []

            # Tự động lấy bitrate từ video gốc để bảo toàn bitrate cao nhất cho video xuất ra
            orig_bitrate = None
            try:
                import av
                with av.open(video_path) as _c:
                    _vs = next((s for s in _c.streams if s.type == 'video'), None)
                    if _vs and _vs.bit_rate and _vs.bit_rate > 0:
                        orig_bitrate = int(_vs.bit_rate)
                    elif _c.bit_rate and _c.bit_rate > 0:
                        orig_bitrate = int(_c.bit_rate * 0.95)
            except Exception:
                pass

            if not orig_bitrate and self.ffprobe_path:
                try:
                    probe_cmd = [
                        self.ffprobe_path, "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=bit_rate",
                        "-of", "default=noprint_wrappers=1:nokey=1",
                        video_path
                    ]
                    res = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                    val = res.stdout.strip()
                    if val.isdigit() and int(val) > 0:
                        orig_bitrate = int(val)
                    else:
                        probe_cmd2 = [
                            self.ffprobe_path, "-v", "error",
                            "-show_entries", "format=bit_rate",
                            "-of", "default=noprint_wrappers=1:nokey=1",
                            video_path
                        ]
                        res2 = subprocess.run(probe_cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                        val2 = res2.stdout.strip()
                        if val2.isdigit() and int(val2) > 0:
                            orig_bitrate = int(int(val2) * 0.95)
                except Exception:
                    pass

            # Áp dụng GPU tối ưu cho phần cứng máy hiện tại
            used_hw = False
            if gpu == "nvidia" and "nvidia" in gpus_supported:
                if codec == "h264":
                    v_encoder = "h264_nvenc"
                    used_hw = True
                    if orig_bitrate:
                        encoder_args = ["-rc:v", "vbr", "-b:v", str(orig_bitrate), "-maxrate:v", str(int(orig_bitrate * 1.25)), "-bufsize:v", str(orig_bitrate * 2), "-cq:v", "15", "-preset", "p4"]
                    else:
                        encoder_args = ["-cq:v", "15", "-preset", "p4", "-rc", "constqp"]
                elif codec == "hevc":
                    v_encoder = "hevc_nvenc"
                    used_hw = True
                    if orig_bitrate:
                        encoder_args = ["-rc:v", "vbr", "-b:v", str(orig_bitrate), "-maxrate:v", str(int(orig_bitrate * 1.25)), "-bufsize:v", str(orig_bitrate * 2), "-cq:v", "17", "-preset", "p4"]
                    else:
                        encoder_args = ["-cq:v", "17", "-preset", "p4", "-rc", "constqp"]
                elif codec == "av1" and "nvidia" in av1_supported:
                    v_encoder = "av1_nvenc"
                    used_hw = True
                    if orig_bitrate:
                        encoder_args = ["-rc:v", "vbr", "-b:v", str(orig_bitrate), "-maxrate:v", str(int(orig_bitrate * 1.25)), "-bufsize:v", str(orig_bitrate * 2), "-cq:v", "19", "-preset", "p4"]
                    else:
                        encoder_args = ["-cq:v", "19", "-preset", "p4", "-rc", "constqp"]
            elif gpu == "intel" and "intel" in gpus_supported:
                if codec == "h264":
                    v_encoder = "h264_qsv"
                    used_hw = True
                    encoder_args = ["-global_quality", "16", "-preset", "balanced"]
                elif codec == "hevc":
                    v_encoder = "hevc_qsv"
                    used_hw = True
                    encoder_args = ["-global_quality", "18", "-preset", "balanced"]
                elif codec == "av1" and "intel" in av1_supported:
                    v_encoder = "av1_qsv"
                    used_hw = True
                    encoder_args = ["-global_quality", "20", "-preset", "balanced"]
            elif gpu == "amd" and "amd" in gpus_supported:
                if codec == "h264":
                    v_encoder = "h264_amf"
                    used_hw = True
                    encoder_args = ["-rc", "0", "-quality", "0"]
                elif codec == "hevc":
                    v_encoder = "hevc_amf"
                    used_hw = True
                    encoder_args = ["-rc", "0", "-quality", "0"]
                elif codec == "av1" and "amd" in av1_supported:
                    v_encoder = "av1_amf"
                    used_hw = True
                    encoder_args = ["-rc", "0", "-quality", "0"]

            if not used_hw:
                # CPU fallback tối ưu theo số nhân CPU của máy
                if codec == "h264":
                    v_encoder = "libx264"
                    if orig_bitrate:
                        encoder_args = ["-b:v", str(orig_bitrate), "-maxrate", str(int(orig_bitrate * 1.25)), "-bufsize", str(orig_bitrate * 2), "-crf", "15", "-preset", cpu_preset, "-threads", "0"]
                    else:
                        encoder_args = ["-crf", "15", "-preset", cpu_preset, "-threads", "0"]
                elif codec == "hevc":
                    v_encoder = "libx265"
                    if orig_bitrate:
                        encoder_args = ["-b:v", str(orig_bitrate), "-maxrate", str(int(orig_bitrate * 1.25)), "-bufsize", str(orig_bitrate * 2), "-crf", "18", "-preset", cpu_preset, "-threads", "0"]
                    else:
                        encoder_args = ["-crf", "18", "-preset", cpu_preset, "-threads", "0"]
                elif codec == "av1":
                    v_encoder = "libsvtav1"
                    if orig_bitrate:
                        encoder_args = ["-b:v", str(orig_bitrate), "-crf", "22", "-preset", "6"]
                    else:
                        encoder_args = ["-crf", "22", "-preset", "6"]

            input_args = ["-i", video_path]
            if has_thumb:
                input_args += ["-loop", "1", "-t", f"{thumb_dur:.3f}", "-i", thumbnail_path]
            for b_item in active_brolls:
                input_args += ["-i", b_item["path"]]

            # Cấu hình lệnh FFmpeg ban đầu
            cmd = [
                self.ffmpeg_path,
                "-y",
                *input_args,
                "-filter_complex_script", filter_file_path,
                "-map", "[outv]",
                "-map", "[outa]",
                "-c:v", v_encoder,
                *encoder_args,
                "-c:a", a_encoder,
                "-b:a", "192k",
                output_path
            ]

        total_output_duration = sum([seg["end"] - seg["start"] for seg in keep_segments])
        if has_thumb:
            total_output_duration += thumb_dur

        if progress_callback:
            progress_callback(f"Starting accurate export using {v_encoder}...", progress=5)

        try:
            self._run_ffmpeg(cmd, total_output_duration, filter_file_path, progress_callback)
            if progress_callback:
                progress_callback("Accurate export completed!", progress=100)
            return True
        except Exception as e:
            # Nếu GPU bị lỗi và không phải CPU, tự động fallback về CPU
            if gpu != "cpu":
                if progress_callback:
                    progress_callback("GPU encoding failed. Falling back to CPU encoder...", progress=50)
                
                # Cấu hình lại cho CPU
                v_encoder_cpu = "libx264" if codec == "h264" else ("libx265" if codec == "hevc" else "libsvtav1")
                if orig_bitrate:
                    encoder_args_cpu = ["-b:v", str(orig_bitrate), "-maxrate", str(int(orig_bitrate * 1.25)), "-bufsize", str(orig_bitrate * 2), "-crf", "15", "-preset", cpu_preset, "-threads", "0"] if codec == "h264" else (["-b:v", str(orig_bitrate), "-maxrate", str(int(orig_bitrate * 1.25)), "-bufsize", str(orig_bitrate * 2), "-crf", "18", "-preset", cpu_preset, "-threads", "0"] if codec == "hevc" else ["-b:v", str(orig_bitrate), "-crf", "22", "-preset", "6"])
                else:
                    encoder_args_cpu = ["-crf", "15", "-preset", cpu_preset, "-threads", "0"] if codec == "h264" else (["-crf", "18", "-preset", cpu_preset, "-threads", "0"] if codec == "hevc" else ["-crf", "22", "-preset", "6"])
                
                # Tạo lại script filter vì hàm _run_ffmpeg đã xóa nó
                with open(filter_file_path, "w", encoding="utf-8") as f:
                    f.write("\n".join(filter_lines))

                cmd_cpu = [
                    self.ffmpeg_path,
                    "-y",
                    *input_args,
                    "-filter_complex_script", filter_file_path,
                    "-map", "[outv]",
                    "-map", "[outa]",
                    "-c:v", v_encoder_cpu,
                    *encoder_args_cpu,
                    "-c:a", a_encoder,
                    "-b:a", "192k",
                    output_path
                ]
                
                self._run_ffmpeg(cmd_cpu, total_output_duration, filter_file_path, progress_callback)
                if progress_callback:
                    progress_callback("Accurate export completed via CPU fallback!", progress=100)
                return True
            else:
                raise e
        finally:
            if ass_file_path and os.path.exists(ass_file_path):
                try:
                    os.remove(ass_file_path)
                except Exception:
                    pass
            if filter_file_path and os.path.exists(filter_file_path):
                try:
                    os.remove(filter_file_path)
                except Exception:
                    pass
