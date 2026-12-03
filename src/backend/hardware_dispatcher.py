# -*- coding: utf-8 -*-
"""
Hardware Dispatcher Module for Auto Cut Video AI:
Tự động phát hiện và tối ưu hóa toàn bộ phần cứng trên mọi máy tính Windows:
1. GPU Render / Encode thực tế (NVIDIA NVENC, Intel QSV, AMD AMF — xác minh bằng probe 1-frame thật)
2. NPU (Intel AI Boost qua OpenVINO, Qualcomm Hexagon qua QNN, AMD Ryzen AI)
3. DirectML (DirectX 12 GPU/NPU acceleration)
4. CUDA / Faster-Whisper CTranslate2 (Float16 / INT8_Float16 / Multi-Core INT8 CPU)
5. CPU & RAM (tự động điều chỉnh số luồng & preset theo số nhân CPU và dung lượng RAM)
"""
import os
import sys
import json
import ctypes
import shutil
import platform
import subprocess

from cache_utils import get_autocut_cache_dir

_WIN_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_IGNORED_ADAPTER_KEYWORDS = ("basic display", "virtual", "parsec", "remote", "mirror", "citrix", "idd", "teamviewer")


def get_system_ram_gb():
    """Đọc tổng dung lượng RAM vật lý của hệ thống (GB)."""
    try:
        if os.name == "nt":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return round(stat.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    return 8.0


def detect_all_video_adapters():
    """Liệt kê toàn bộ card đồ họa vật lý thực tế trên máy (NVIDIA, AMD, Intel)."""
    adapters = []
    if os.name == "nt":
        try:
            cmd = [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join \"`n\""
            ]
            out = subprocess.check_output(cmd, creationflags=_WIN_FLAGS, timeout=5).decode("utf-8", errors="ignore")
            for line in out.splitlines():
                name = line.strip()
                if name and not any(ig in name.lower() for ig in _IGNORED_ADAPTER_KEYWORDS):
                    if name not in adapters:
                        adapters.append(name)
        except Exception:
            pass

        if not adapters:
            try:
                cmd = ["wmic", "path", "win32_VideoController", "get", "name"]
                out = subprocess.check_output(cmd, creationflags=_WIN_FLAGS, timeout=4).decode("utf-8", errors="ignore")
                for line in out.splitlines():
                    name = line.strip()
                    if name and name.lower() != "name" and not any(ig in name.lower() for ig in _IGNORED_ADAPTER_KEYWORDS):
                        if name not in adapters:
                            adapters.append(name)
            except Exception:
                pass
    return adapters


def _resolve_ffmpeg(ffmpeg_path=None):
    if ffmpeg_path and os.path.isfile(ffmpeg_path):
        return ffmpeg_path
    found = shutil.which("ffmpeg")
    if found:
        return found
    for rel in (
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "bin", "ffmpeg.exe"),
        os.path.join(os.path.dirname(sys.executable), "..", "bin", "ffmpeg.exe"),
    ):
        cand = os.path.abspath(rel)
        if os.path.isfile(cand):
            return cand
    return None


def get_onnx_providers():
    """Lấy danh sách ONNX Runtime Execution Providers có sẵn."""
    try:
        import onnxruntime as ort
        return ort.get_available_providers()
    except Exception:
        return []


def detect_cuda_device():
    """Kiểm tra GPU NVIDIA CUDA và thông tin VRAM."""
    try:
        import torch
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            total_mem = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            return {
                "available": True,
                "name": name,
                "vram_gb": round(total_mem, 1),
                "device_count": torch.cuda.device_count()
            }
    except Exception:
        pass
    return {"available": False, "name": None, "vram_gb": 0.0, "device_count": 0}


def detect_npu_device():
    """Kiểm tra chip xử lý thần kinh NPU (Intel, Qualcomm, AMD)."""
    providers = get_onnx_providers()

    if "QNNExecutionProvider" in providers:
        return {
            "available": True,
            "type": "qualcomm_qnn",
            "name": "Qualcomm Hexagon NPU (Snapdragon X Elite)",
            "provider": "QNNExecutionProvider"
        }

    try:
        import openvino as ov
        core = ov.Core()
        if "NPU" in core.available_devices:
            dev_name = core.get_property("NPU", "DEVICE_NAME") or "Intel AI Boost NPU"
            return {
                "available": True,
                "type": "intel_npu",
                "name": dev_name,
                "provider": "OpenVINOExecutionProvider"
            }
    except Exception:
        pass

    if "OpenVINOExecutionProvider" in providers:
        return {
            "available": True,
            "type": "intel_npu",
            "name": "Intel NPU (OpenVINO)",
            "provider": "OpenVINOExecutionProvider"
        }

    if "VitisAIExecutionProvider" in providers:
        return {
            "available": True,
            "type": "amd_npu",
            "name": "AMD Ryzen AI NPU",
            "provider": "VitisAIExecutionProvider"
        }

    return {"available": False, "type": None, "name": None, "provider": None}


def detect_directml_device(adapters=None):
    """Kiểm tra DirectML (DirectX 12 GPU/NPU acceleration)."""
    providers = get_onnx_providers()
    if "DmlExecutionProvider" in providers:
        gpu_name = None
        try:
            import torch
            if torch.cuda.is_available():
                gpu_name = torch.cuda.get_device_name(0)
        except Exception:
            pass

        if not gpu_name:
            if adapters is None:
                adapters = detect_all_video_adapters()
            if adapters:
                gpu_name = adapters[0]

        return {
            "available": True,
            "name": gpu_name or "DirectX 12 Compatible GPU",
            "provider": "DmlExecutionProvider"
        }
    return {"available": False, "name": None, "provider": None}


def _probe_single_ffmpeg_encoder(ffmpeg_exe, encoder_name):
    """Thử encode thực tế 1 frame 256x256 (đạt kích thước tối thiểu của NVENC/QSV/AMF) để chắc chắn GPU & driver chạy thật."""
    try:
        cmd = [
            ffmpeg_exe, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.04",
            "-frames:v", "1", "-pix_fmt", "yuv420p",
            "-c:v", encoder_name, "-f", "null", "-"
        ]
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_WIN_FLAGS,
            timeout=3
        )
        return res.returncode == 0
    except Exception:
        return False


def probe_working_gpu_encoders(ffmpeg_path=None, force_refresh=False):
    """
    Kiểm tra thực tế bộ mã hóa GPU nào hoạt động trên phần cứng hiện tại.
    Tự động gắn cache theo dấu vân tay phần cứng để lần mở sau phản hồi < 5ms,
    nhưng tự probe lại ngay khi đổi máy / đổi GPU / đổi FFmpeg.
    """
    ffmpeg_exe = _resolve_ffmpeg(ffmpeg_path)
    if not ffmpeg_exe:
        return {"gpus": [], "av1_gpus": [], "cached": False}

    adapters = detect_all_video_adapters()
    cuda_info = detect_cuda_device()
    hw_signature = f"{os.path.abspath(ffmpeg_exe)}|{','.join(adapters)}|{cuda_info.get('name') or ''}"

    cache_path = os.path.join(get_autocut_cache_dir("hw"), "hw_encoders_v3.json")
    if not force_refresh and os.path.isfile(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as cf:
                cached = json.load(cf)
            if isinstance(cached, dict) and cached.get("signature") == hw_signature:
                return {
                    "gpus": list(cached.get("gpus", [])),
                    "av1_gpus": list(cached.get("av1_gpus", [])),
                    "cached": True
                }
        except Exception:
            pass

    # Đọc danh sách encoder biên dịch sẵn trong FFmpeg để lọc nhanh trước khi probe 1-frame
    compiled_output = ""
    try:
        enc_res = subprocess.run(
            [ffmpeg_exe, "-encoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=_WIN_FLAGS,
            timeout=4
        )
        compiled_output = enc_res.stdout or ""
    except Exception:
        compiled_output = ""

    working_gpus = []
    av1_gpus = []
    candidates = [
        ("nvidia", "h264_nvenc", "av1_nvenc"),
        ("intel", "h264_qsv", "av1_qsv"),
        ("amd", "h264_amf", "av1_amf"),
    ]
    for vendor, h264_enc, av1_enc in candidates:
        if compiled_output and h264_enc not in compiled_output:
            continue
        if _probe_single_ffmpeg_encoder(ffmpeg_exe, h264_enc):
            working_gpus.append(vendor)
            if (not compiled_output or av1_enc in compiled_output) and _probe_single_ffmpeg_encoder(ffmpeg_exe, av1_enc):
                av1_gpus.append(vendor)

    try:
        tmp_p = f"{cache_path}.{os.getpid()}.tmp"
        with open(tmp_p, "w", encoding="utf-8") as cf:
            json.dump({"signature": hw_signature, "gpus": working_gpus, "av1_gpus": av1_gpus}, cf, ensure_ascii=False, indent=2)
        os.replace(tmp_p, cache_path)
    except Exception:
        pass

    return {"gpus": working_gpus, "av1_gpus": av1_gpus, "cached": False}


def get_optimal_runtime_config(model_size="turbo", gpu_pref="auto", ffmpeg_path=None):
    """
    Tự động tính toán cấu hình tối ưu nhất cho phần cứng của máy đang chạy:
    - Engine ASR Faster-Whisper / Whisper GPU vs CPU INT8 đa luồng
    - Bộ mã hóa FFmpeg (NVENC / QSV / AMF / CPU preset phù hợp số nhân)
    """
    cores = os.cpu_count() or 4
    ram_gb = get_system_ram_gb()
    cuda_info = detect_cuda_device()
    probe_res = probe_working_gpu_encoders(ffmpeg_path=ffmpeg_path)
    working_gpus = probe_res.get("gpus", [])
    av1_gpus = probe_res.get("av1_gpus", [])

    # 1. ASR config (Faster-Whisper CTranslate2 mặc định)
    if cuda_info.get("available"):
        vram = float(cuda_info.get("vram_gb") or 0.0)
        asr_device = "cuda"
        asr_compute_type = "float16" if vram >= 5.5 else "int8_float16"
        cpu_threads = max(2, min(cores // 2, 6))
    else:
        asr_device = "cpu"
        asr_compute_type = "int8"
        cpu_threads = max(2, min(max(2, cores - 1), 12))

    # 2. FFmpeg GPU best match
    pref = (gpu_pref or "auto").lower().strip()
    if pref in ("nvidia", "intel", "amd") and pref in working_gpus:
        best_gpu = pref
    elif pref == "cpu":
        best_gpu = "cpu"
    else:
        best_gpu = "cpu"
        for cand in ("nvidia", "intel", "amd"):
            if cand in working_gpus:
                best_gpu = cand
                break

    # 3. CPU preset thích ứng theo số nhân CPU
    if cores >= 10:
        cpu_preset = "medium"
    elif cores >= 6:
        cpu_preset = "fast"
    else:
        cpu_preset = "veryfast"

    return {
        "asr_engine": "faster_whisper",
        "device": asr_device,
        "compute_type": asr_compute_type,
        "cpu_threads": cpu_threads,
        "vram_gb": float(cuda_info.get("vram_gb") or 0.0),
        "best_gpu": best_gpu,
        "working_encoders": working_gpus,
        "av1_encoders": av1_gpus,
        "cpu_preset": cpu_preset,
        "ffmpeg_threads": max(2, cores),
        "cores": cores,
        "ram_gb": ram_gb,
        "model_size": model_size,
    }


def detect_all_hardware(ffmpeg_path=None):
    """
    Quét và tổng hợp toàn bộ năng lực phần cứng AI & Encode trên hệ thống.
    """
    adapters = detect_all_video_adapters()
    ram_gb = get_system_ram_gb()
    npu_info = detect_npu_device()
    cuda_info = detect_cuda_device()
    dml_info = detect_directml_device(adapters=adapters)
    onnx_providers = get_onnx_providers()
    enc_probe = probe_working_gpu_encoders(ffmpeg_path=ffmpeg_path)
    working_encoders = enc_probe.get("gpus", [])
    av1_encoders = enc_probe.get("av1_gpus", [])

    recommended_gpu = "cpu"
    for cand in ("nvidia", "intel", "amd"):
        if cand in working_encoders:
            recommended_gpu = cand
            break

    primary_engine = "CPU"
    display_name = f"AI Engine: CPU ({os.cpu_count() or 4} Threads, {ram_gb:.0f}GB RAM)"
    recommended_provider = "CPUExecutionProvider"

    if cuda_info["available"]:
        primary_engine = cuda_info["name"]
        display_name = f"AI Engine: {cuda_info['name']} (CUDA {cuda_info['vram_gb']}GB)"
        recommended_provider = "CUDAExecutionProvider" if "CUDAExecutionProvider" in onnx_providers else "DmlExecutionProvider"
    elif npu_info["available"]:
        primary_engine = npu_info["name"]
        display_name = f"AI Engine: {npu_info['name']}"
        recommended_provider = npu_info["provider"]
    elif dml_info["available"]:
        primary_engine = dml_info["name"]
        display_name = f"AI Engine: DirectML ({dml_info['name']})"
        recommended_provider = "DmlExecutionProvider"
    elif adapters:
        primary_engine = adapters[0]
        display_name = f"AI Engine: {adapters[0]}"

    return {
        "primary_engine": primary_engine,
        "display_name": display_name,
        "recommended_provider": recommended_provider,
        "recommended_gpu": recommended_gpu,
        "working_encoders": working_encoders,
        "av1_encoders": av1_encoders,
        "adapters": adapters,
        "ram_gb": ram_gb,
        "onnx_providers": onnx_providers,
        "devices": {
            "npu": npu_info,
            "cuda": cuda_info,
            "directml": dml_info,
            "cpu": {
                "name": platform.processor() or "CPU",
                "cores": os.cpu_count() or 4
            }
        }
    }


def get_preferred_onnx_providers(preference="auto"):
    """
    Tạo danh sách ONNX Execution Providers theo cấu hình ưu tiên fallback.
    """
    available = get_onnx_providers()
    providers = []

    if preference == "npu":
        for p in ["QNNExecutionProvider", "OpenVINOExecutionProvider", "VitisAIExecutionProvider"]:
            if p in available and p not in providers:
                providers.append(p)
    elif preference == "directml":
        if "DmlExecutionProvider" in available:
            providers.append("DmlExecutionProvider")
    elif preference == "cuda":
        if "CUDAExecutionProvider" in available:
            providers.append("CUDAExecutionProvider")

    for p in ["QNNExecutionProvider", "OpenVINOExecutionProvider", "DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]:
        if p in available and p not in providers:
            providers.append(p)

    if "CPUExecutionProvider" not in providers and "CPUExecutionProvider" in available:
        providers.append("CPUExecutionProvider")

    return providers


if __name__ == "__main__":
    info = detect_all_hardware()
    print(json.dumps(info, ensure_ascii=False, indent=2))
