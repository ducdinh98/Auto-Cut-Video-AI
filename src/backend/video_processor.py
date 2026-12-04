import os
import sys
import json
import math
import subprocess
import shutil
import winreg
import re
import uuid

from cache_utils import get_autocut_cache_dir, compute_file_fingerprint
from hardware_dispatcher import probe_working_gpu_encoders, get_optimal_runtime_config

_AUDIO_EXTENSIONS = ('.mp3', '.wav', '.m4a', '.flac', '.aac', '.ogg', '.wma', '.opus', '.aiff')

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

    def _probe_video_stream_info(self, file_path):
        """Phát hiện video stream thực (bỏ qua file audio & ảnh bìa attached_pic), xử lý xoay khung hình."""
        info = {"has_video": False, "width": 0, "height": 0, "fps": 30.0, "duration": 0.0}
        if not file_path or not os.path.isfile(file_path):
            return info

        is_audio_ext = str(file_path).lower().endswith(_AUDIO_EXTENSIONS)
        if self.ffprobe_path:
            try:
                cmd = [
                    self.ffprobe_path, "-v", "quiet",
                    "-print_format", "json",
                    "-show_format", "-show_streams",
                    file_path
                ]
                res = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
                )
                if res.returncode == 0 and res.stdout:
                    data = json.loads(res.stdout)
                    fmt_dur = float((data.get("format") or {}).get("duration") or 0.0)
                    info["duration"] = fmt_dur
                    if not is_audio_ext:
                        for s in data.get("streams", []):
                            if s.get("codec_type") != "video":
                                continue
                            disp = s.get("disposition") or {}
                            if disp.get("attached_pic") == 1:
                                continue
                            cname = str(s.get("codec_name") or "").lower()
                            nb_frames = int(s.get("nb_frames") or 0) if str(s.get("nb_frames") or "").isdigit() else 0
                            if cname in ("mjpeg", "png", "bmp", "webp", "gif") and nb_frames <= 1:
                                continue
                            w = int(s.get("width") or 0)
                            h = int(s.get("height") or 0)
                            if w <= 0 or h <= 0:
                                continue
                            rot = 0
                            tags = s.get("tags") or {}
                            if "rotate" in tags:
                                try:
                                    rot = int(float(tags["rotate"]))
                                except Exception:
                                    rot = 0
                            if rot == 0:
                                for sd in s.get("side_data_list") or []:
                                    if "rotation" in sd:
                                        try:
                                            rot = int(float(sd["rotation"]))
                                            break
                                        except Exception:
                                            pass
                            if abs(rot) in (90, 270):
                                w, h = h, w
                            w = max(2, (w // 2) * 2)
                            h = max(2, (h // 2) * 2)
                            fps_val = 30.0
                            fr = s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1"
                            if "/" in str(fr):
                                num, den = str(fr).split("/", 1)
                                try:
                                    if float(den) > 0 and float(num) > 0:
                                        fps_val = float(num) / float(den)
                                except Exception:
                                    pass
                            else:
                                try:
                                    if float(fr) > 0:
                                        fps_val = float(fr)
                                except Exception:
                                    pass
                            if fmt_dur <= 0 and s.get("duration"):
                                try:
                                    info["duration"] = float(s["duration"])
                                except Exception:
                                    pass
                            info.update({
                                "has_video": True,
                                "width": w,
                                "height": h,
                                "fps": fps_val,
                            })
                            return info
                    return info
            except Exception:
                pass

        try:
            import av
            with av.open(file_path) as c:
                if c.duration:
                    info["duration"] = float(c.duration / 1000000.0)
                if not is_audio_ext:
                    for s in c.streams:
                        if s.type != "video":
                            continue
                        disp = getattr(s, "disposition", None)
                        if disp is not None:
                            disp_val = getattr(disp, "value", disp if isinstance(disp, int) else 0)
                            if ("attached_pic" in str(disp).lower()) or (isinstance(disp_val, int) and bool(disp_val & 0x0400)):
                                continue
                        cname = str(getattr(getattr(s, "codec_context", None), "name", "") or "").lower()
                        if cname in ("mjpeg", "png", "bmp", "webp", "gif") and (getattr(s, "frames", 0) or 0) <= 1:
                            continue
                        w = max(2, (int(s.width or 0) // 2) * 2)
                        h = max(2, (int(s.height or 0) // 2) * 2)
                        if w > 0 and h > 0:
                            info.update({
                                "has_video": True,
                                "width": w,
                                "height": h,
                                "fps": float(s.average_rate) if s.average_rate else 30.0,
                            })
                            return info
        except Exception:
            pass
        return info

    def _normalize_audio_brolls(self, active_brolls, broll_segments, total_audio_dur, probe_cache, force_full=False):
        """
        Chuẩn hóa danh sách B-Roll cho A-Roll chỉ có Audio:
        - Loại bỏ chồng lấn, đóng khe hở làm tròn nhỏ (<= 0.05s).
        - Khi force_full=True, tự động lấp kín 100% khoảng trống đầu/giữa/cuối để không có khoảng đen.
        """
        if total_audio_dur <= 0.01:
            return []

        def _get_dur(path):
            if path in probe_cache and probe_cache[path].get("duration", 0) > 0:
                return float(probe_cache[path]["duration"])
            p_info = self._probe_video_stream_info(path)
            probe_cache[path] = p_info
            return float(p_info["duration"]) if p_info.get("duration", 0) > 0 else 5.0

        pool = []
        for item in (active_brolls or []):
            p = item.get("path")
            if p and os.path.isfile(p) and p not in pool:
                pool.append(p)
        for seg in (broll_segments or []):
            p = seg.get("path")
            if p and os.path.isfile(p) and p not in pool:
                pool.append(p)

        cleaned = []
        prev_end = 0.0
        for item in sorted(active_brolls or [], key=lambda x: (float(x.get("start", 0.0)), float(x.get("end", 0.0)))):
            p = item.get("path")
            if not p or not os.path.isfile(p):
                continue
            s = max(0.0, min(total_audio_dur, float(item.get("start", 0.0))))
            e = max(0.0, min(total_audio_dur, float(item.get("end", s))))
            src_s = float(item.get("src_start", 0.0) or 0.0)
            if s < prev_end:
                shift = prev_end - s
                s = prev_end
                src_s += shift
            if e - s <= 0.002:
                continue
            f_dur = _get_dur(p)
            dur = e - s
            if f_dur > 0:
                src_s = max(0.0, min(src_s, max(0.0, f_dur - dur)))
            cleaned.append({"path": p, "start": s, "end": e, "src_start": src_s})
            prev_end = e

        if not force_full:
            for k in range(len(cleaned) - 1):
                gap = cleaned[k + 1]["start"] - cleaned[k]["end"]
                if 0.0 < gap <= 0.05:
                    f_dur = _get_dur(cleaned[k]["path"])
                    if (cleaned[k + 1]["start"] - cleaned[k]["start"]) <= f_dur + 1e-6:
                        cleaned[k]["end"] = cleaned[k + 1]["start"]
                    else:
                        cleaned[k + 1]["start"] = cleaned[k]["end"]
            return cleaned

        if not pool:
            return cleaned

        def _tile_gap(g_start, g_end, prev_path, next_path):
            tiled = []
            cur = g_start
            cur_prev = prev_path
            iters = 0
            max_iters = max(64, int((g_end - g_start) / 0.05) + 32)
            while g_end - cur > 0.002 and iters < max_iters:
                iters += 1
                rem = g_end - cur
                cand_pool = [p for p in pool if p != cur_prev] if len(pool) >= 2 else list(pool)
                if next_path and rem <= 6.0 and len(cand_pool) >= 2:
                    no_next = [p for p in cand_pool if p != next_path]
                    if no_next:
                        cand_pool = no_next
                chosen = cand_pool[(iters - 1) % len(cand_pool)]
                f_dur = max(0.2, _get_dur(chosen))
                seg_dur = min(rem, f_dur, 5.0 if rem > 6.5 else rem)
                if rem > 5.0 and (rem - 5.0) < 1.2 and rem <= f_dur:
                    seg_dur = rem
                seg_dur = min(rem, max(0.05, seg_dur)) if rem >= 0.05 else rem
                tiled.append({
                    "path": chosen,
                    "start": cur,
                    "end": cur + seg_dur,
                    "src_start": 0.0
                })
                cur += seg_dur
                cur_prev = chosen
            return tiled

        filled = []
        cursor = 0.0
        for item in cleaned:
            gap = item["start"] - cursor
            if gap > 0.002:
                prev_it = filled[-1] if filled else None
                if gap <= 1.0 and prev_it is not None and (item["start"] - prev_it["start"]) <= _get_dur(prev_it["path"]) + 1e-6:
                    prev_it["end"] = item["start"]
                    f_dur_p = _get_dur(prev_it["path"])
                    prev_it["src_start"] = max(0.0, min(prev_it["src_start"], max(0.0, f_dur_p - (prev_it["end"] - prev_it["start"]))))
                elif gap <= 1.0 and (item["end"] - cursor) <= _get_dur(item["path"]) + 1e-6:
                    item["src_start"] = max(0.0, item["src_start"] - gap)
                    item["start"] = cursor
                else:
                    filled.extend(_tile_gap(cursor, item["start"], prev_it["path"] if prev_it else None, item["path"]))
            filled.append(item)
            cursor = item["end"]

        if total_audio_dur - cursor > 0.002:
            gap = total_audio_dur - cursor
            prev_it = filled[-1] if filled else None
            if gap <= 1.0 and prev_it is not None and (total_audio_dur - prev_it["start"]) <= _get_dur(prev_it["path"]) + 1e-6:
                prev_it["end"] = total_audio_dur
                f_dur_p = _get_dur(prev_it["path"])
                prev_it["src_start"] = max(0.0, min(prev_it["src_start"], max(0.0, f_dur_p - (prev_it["end"] - prev_it["start"]))))
            else:
                filled.extend(_tile_gap(cursor, total_audio_dur, prev_it["path"] if prev_it else None, None))

        if filled:
            filled[0]["start"] = 0.0
            for k in range(len(filled) - 1):
                filled[k]["end"] = filled[k + 1]["start"]
            filled[-1]["end"] = total_audio_dur
            filled = [it for it in filled if it["end"] - it["start"] > 0.0005]
        return filled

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

        audio_extensions = _AUDIO_EXTENSIONS
        broll_segments = export_settings.get("broll_segments", [])
        is_audio_output = output_path.lower().endswith(audio_extensions) or (
            bool(export_settings.get("is_audio_only", False)) and not broll_segments
        )

        # 1. Tạo chuỗi filter complex
        filter_lines = []
        n_segs = len(keep_segments)

        is_burn_only = export_settings.get("burn_only", False)
        thumbnail_path = export_settings.get("thumbnail_path")
        has_thumb = bool(thumbnail_path and os.path.exists(thumbnail_path) and not is_audio_output)
        thumb_dur = float(export_settings.get("thumbnail_duration", 0.08))

        main_probe = self._probe_video_stream_info(video_path)
        has_input_video = bool(main_probe.get("has_video", False))
        broll_probe_cache = {}

        # Always parse dimensions
        meta = export_settings.get("metadata", {})
        width = meta.get("width")
        height = meta.get("height")
        fps = meta.get("fps", 30.0)

        if not has_input_video and not is_audio_output:
            if (
                meta.get("resolution_source") == "broll"
                and int(width or 0) > 0
                and int(height or 0) > 0
            ):
                width = int(width)
                height = int(height)
                fps = float(fps or 30.0)
            else:
                seen_bp = set()
                probed_list = []
                for b in broll_segments:
                    bp = b.get("path")
                    if bp and bp not in seen_bp and os.path.isfile(bp):
                        seen_bp.add(bp)
                        bp_info = broll_probe_cache.setdefault(bp, self._probe_video_stream_info(bp))
                        if bp_info.get("has_video") and bp_info.get("width", 0) > 0 and bp_info.get("height", 0) > 0:
                            probed_list.append(bp_info)
                if probed_list:
                    n_port = sum(1 for x in probed_list if x["height"] > x["width"])
                    n_land = sum(1 for x in probed_list if x["width"] > x["height"])
                    if n_port > n_land:
                        pool = [x for x in probed_list if x["height"] > x["width"]]
                    elif n_land > n_port:
                        pool = [x for x in probed_list if x["width"] > x["height"]]
                    else:
                        pool = probed_list
                    counts = {}
                    for x in pool:
                        wh = (int(x["width"]), int(x["height"]))
                        counts[wh] = counts.get(wh, 0) + 1
                    best_w, best_h = max(counts.keys(), key=lambda wh: (counts[wh], wh[0] * wh[1]))
                    fps_vals = sorted([float(x.get("fps") or 30.0) for x in pool if float(x.get("fps") or 0) > 0])
                    width, height = best_w, best_h
                    fps = fps_vals[len(fps_vals) // 2] if fps_vals else 30.0
                else:
                    width, height, fps = 1920, 1080, 30.0
        elif not width or not height:
            if main_probe.get("has_video") and main_probe.get("width", 0) > 0:
                width = main_probe["width"]
                height = main_probe["height"]
                fps = main_probe.get("fps") or 30.0
            else:
                width = 1080
                height = 1920

        width = max(2, (int(width) // 2) * 2)
        height = max(2, (int(height) // 2) * 2)
        fps = float(fps) if fps and float(fps) > 0 else 30.0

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
        active_brolls = []
        force_full_broll = any(bool(b.get("full_cover")) for b in broll_segments)
        min_ov_thresh = 0.002 if (not has_input_video or force_full_broll) else 0.1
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
                        if ov_e - ov_s > min_ov_thresh:
                            fin_s = self._map_time_to_final(ov_s, keep_segments)
                            fin_e = self._map_time_to_final(ov_e, keep_segments)
                            active_brolls.append({
                                "path": b_path,
                                "start": fin_s,
                                "end": fin_e,
                                "src_start": base_b_start + max(0.0, ov_s - orig_s)
                            })

        if active_brolls or not has_input_video:
            # Khi có B-Roll hoặc A-Roll là audio, luôn dùng nhánh multi-input chuẩn
            is_burn_only = False

        total_audio_dur = sum([max(0.0, float(seg["end"]) - float(seg["start"])) for seg in keep_segments])
        broll_input_specs = []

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
        elif not has_input_video:
            # A-Roll chỉ có Audio đang xuất ra Video kèm B-Roll (hỗ trợ phủ Full 100% không khoảng đen)
            for i, seg in enumerate(keep_segments):
                start = seg["start"]
                end = seg["end"]
                dur = end - start
                if dur > 0.06:
                    fade_in = "afade=t=in:st=0:d=0.018"
                    fade_out = f"afade=t=out:st={dur-0.018:.3f}:d=0.018"
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,{fade_in},{fade_out}[a{i}];")
                else:
                    filter_lines.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{i}];")

            if has_thumb:
                a_concat_inputs = "[athumb]" + "".join([f"[a{i}]" for i in range(n_segs)])
                n_a_concat = n_segs + 1
            else:
                a_concat_inputs = "".join([f"[a{i}]" for i in range(n_segs)])
                n_a_concat = n_segs

            if af_chain:
                filter_lines.append(f"{a_concat_inputs}concat=n={n_a_concat}:v=0:a=1[raw_outa];")
                filter_lines.append(f"[raw_outa]{af_chain}[outa];")
            else:
                filter_lines.append(f"{a_concat_inputs}concat=n={n_a_concat}:v=0:a=1[outa];")

            active_brolls = self._normalize_audio_brolls(
                active_brolls,
                broll_segments,
                total_audio_dur,
                broll_probe_cache,
                force_full=force_full_broll
            )

            fps_str = f"{fps:.3f}".rstrip("0").rstrip(".") or "30"
            is_seamless_full = (
                bool(active_brolls)
                and total_audio_dur > 0.01
                and active_brolls[0]["start"] <= 0.005
                and active_brolls[-1]["end"] >= total_audio_dur - 0.005
                and all((active_brolls[k + 1]["start"] - active_brolls[k]["end"]) <= 0.005 for k in range(len(active_brolls) - 1))
            )

            broll_base_in = 1 + (1 if has_thumb else 0)
            if is_seamless_full:
                frame_items = []
                cur_frame = 0
                total_target_frames = max(1, int(math.ceil(total_audio_dur * fps)))
                n_b = len(active_brolls)
                for idx, b_item in enumerate(active_brolls):
                    f_start = cur_frame
                    if idx == n_b - 1:
                        f_end = max(f_start + 1, total_target_frames)
                    else:
                        f_end = int(round(b_item["end"] * fps))
                    if f_end <= f_start:
                        continue
                    frame_items.append({
                        "path": b_item["path"],
                        "src_start": float(b_item.get("src_start", 0.0) or 0.0),
                        "n_frames": f_end - f_start
                    })
                    cur_frame = f_end

                if not frame_items and active_brolls:
                    frame_items.append({
                        "path": active_brolls[0]["path"],
                        "src_start": float(active_brolls[0].get("src_start", 0.0) or 0.0),
                        "n_frames": total_target_frames
                    })

                v_concat_labels = []
                for idx, f_item in enumerate(frame_items):
                    b_in = broll_base_in + idx
                    n_frames = f_item["n_frames"]
                    seg_dur = n_frames / fps
                    src_start = f_item["src_start"]
                    bp_info = broll_probe_cache.setdefault(f_item["path"], self._probe_video_stream_info(f_item["path"]))
                    file_dur = float(bp_info.get("duration") or 0.0)

                    if file_dur > 0 and (src_start + seg_dur) <= (file_dur - 0.05):
                        broll_input_specs.append(["-ss", f"{src_start:.3f}", "-t", f"{seg_dur + 0.5:.3f}", "-i", f_item["path"]])
                        start_trim_filter = ""
                    else:
                        s_in = max(0.0, min(src_start, max(0.0, file_dur - 0.05))) if file_dur > 0 else max(0.0, src_start)
                        broll_input_specs.append(["-stream_loop", "-1", "-i", f_item["path"]])
                        start_trim_filter = f",trim=start={s_in:.3f},setpts=PTS-STARTPTS" if s_in > 0.01 else ""

                    filter_lines.append(
                        f"[{b_in}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                        f"crop={width}:{height},setsar=1,fps={fps_str},format=yuv420p"
                        f"{start_trim_filter},tpad=stop_mode=clone:stop_duration=1.0,"
                        f"trim=end_frame={n_frames},setpts=PTS-STARTPTS[bv{idx}];"
                    )
                    v_concat_labels.append(f"[bv{idx}]")

                k_concat = len(v_concat_labels)
                filter_lines.append(
                    f"{''.join(v_concat_labels)}concat=n={k_concat}:v=1:a=0,"
                    f"tpad=stop_mode=clone:stop_duration=0.5,trim=duration={total_audio_dur:.4f},setpts=PTS-STARTPTS[raw_concatv];"
                )
                if has_thumb:
                    filter_lines.append("[vthumb]format=yuv420p,setsar=1,setpts=PTS-STARTPTS[vthumb_fmt];")
                    filter_lines.append("[vthumb_fmt][raw_concatv]concat=n=2:v=1:a=0,setpts=PTS-STARTPTS[concatv];")
                else:
                    filter_lines.append("[raw_concatv]copy[concatv];")
            else:
                filter_lines.append(f"color=c=black:s={width}x{height}:r={fps_str}:d={max(0.1, total_audio_dur):.4f},format=yuv420p[base_blackv];")
                if has_thumb:
                    filter_lines.append("[vthumb]format=yuv420p,setsar=1[vthumb_fmt];")
                    filter_lines.append("[vthumb_fmt][base_blackv]concat=n=2:v=1:a=0[curv0];")
                    cur_v = "[curv0]"
                else:
                    cur_v = "[base_blackv]"

                thumb_off = thumb_dur if has_thumb else 0.0
                for idx, b_item in enumerate(active_brolls):
                    b_in = broll_base_in + idx
                    b_dur = b_item["end"] - b_item["start"]
                    b_start = b_item["start"] + thumb_off
                    b_end = b_item["end"] + thumb_off
                    b_src_start = float(b_item.get("src_start", 0.0) or 0.0)
                    broll_input_specs.append(["-i", b_item["path"]])
                    filter_lines.append(
                        f"[{b_in}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                        f"crop={width}:{height},setsar=1,fps={fps_str},format=yuv420p,"
                        f"trim=start={b_src_start:.3f}:duration={b_dur:.3f},"
                        f"setpts=PTS-STARTPTS+{b_start:.3f}/TB[bv{idx}];"
                    )
                    next_v = f"[bov{idx}]"
                    filter_lines.append(
                        f"{cur_v}[bv{idx}]overlay=x=0:y=0:enable='between(t,{b_start:.3f},{b_end:.3f})':eof_action=pass{next_v};"
                    )
                    cur_v = next_v
                filter_lines.append(f"{cur_v}copy[concatv];")

            sub_settings = export_settings.get("subtitle_settings", {})
            words = export_settings.get("words", [])
            burn_subtitles = sub_settings.get("burn_subtitles", False) and len(words) > 0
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
                    font_dir_arg = f":fontsdir='{';'.join(font_dirs)}'" if font_dirs else ""
                    filter_lines.append(f"[concatv]subtitles='{ass_path_clean}'{font_dir_arg}[outv]")
                except Exception as sub_err:
                    print(f"[Warning] Failed to generate subtitles: {sub_err}", file=sys.stderr)
                    ass_file_path = None
                    filter_lines.append("[concatv]copy[outv]")
            else:
                filter_lines.append("[concatv]copy[outv]")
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
        v_encoder = "audio"
        gpu = "cpu"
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
            if has_input_video:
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
            if not has_input_video:
                for spec in broll_input_specs:
                    input_args += spec
            else:
                for b_item in active_brolls:
                    input_args += ["-i", b_item["path"]]

            extra_out_args = ["-pix_fmt", "yuv420p", "-movflags", "+faststart"] if not has_input_video else []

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
                *extra_out_args,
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
                    *extra_out_args,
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
