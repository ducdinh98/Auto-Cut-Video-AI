# -*- coding: utf-8 -*-
"""
Hardware Dispatcher Module for Auto Cut Video AI:
Tự động phát hiện và điều phối tăng tốc phần cứng AI:
1. NPU (Intel AI Boost qua OpenVINO, Qualcomm Hexagon qua QNN, AMD Ryzen AI)
2. DirectML (DirectX 12 DirectML - tương thích với mọi GPU Intel Iris Xe/Arc, AMD Radeon, NVIDIA GeForce)
3. NVIDIA CUDA (qua PyTorch / ONNX CUDA)
4. CPU Fallback (đa luồng AVX2/AVX-512)
"""
import os
import sys
import platform
import subprocess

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
    
    # 1. Qualcomm Snapdragon X Elite NPU (QNN)
    if "QNNExecutionProvider" in providers:
        return {
            "available": True,
            "type": "qualcomm_qnn",
            "name": "Qualcomm Hexagon NPU (Snapdragon X Elite)",
            "provider": "QNNExecutionProvider"
        }

    # 2. Intel NPU qua OpenVINO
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

    # 3. ONNX OpenVINO Provider
    if "OpenVINOExecutionProvider" in providers:
        return {
            "available": True,
            "type": "intel_npu",
            "name": "Intel NPU (OpenVINO)",
            "provider": "OpenVINOExecutionProvider"
        }

    # 4. AMD Vitis AI / Ryzen AI
    if "VitisAIExecutionProvider" in providers:
        return {
            "available": True,
            "type": "amd_npu",
            "name": "AMD Ryzen AI NPU",
            "provider": "VitisAIExecutionProvider"
        }

    return {"available": False, "type": None, "name": None, "provider": None}

def detect_directml_device():
    """Kiểm tra DirectML (DirectX 12 GPU/NPU acceleration)."""
    providers = get_onnx_providers()
    if "DmlExecutionProvider" in providers:
        # Lấy tên GPU DirectX qua WMIC hoặc PowerShell nếu có
        gpu_name = None
        try:
            cmd = ["wmic", "path", "win32_VideoController", "get", "name"]
            out = subprocess.check_output(cmd, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0).decode("utf-8", errors="ignore")
            lines = [l.strip() for l in out.splitlines() if l.strip() and "Name" not in l]
            if lines:
                gpu_name = lines[0]
        except Exception:
            pass

        return {
            "available": True,
            "name": gpu_name or "DirectX 12 Compatible GPU",
            "provider": "DmlExecutionProvider"
        }
    return {"available": False, "name": None, "provider": None}

def detect_all_hardware():
    """
    Quét và tổng hợp toàn bộ năng lực phần cứng AI trên hệ thống.
    Xác định Recommended AI Engine theo chuỗi ưu tiên:
    NPU -> DirectML -> CUDA -> CPU
    """
    npu_info = detect_npu_device()
    cuda_info = detect_cuda_device()
    dml_info = detect_directml_device()
    onnx_providers = get_onnx_providers()

    primary_engine = "CPU"
    display_name = "AI Engine: CPU (AVX2)"
    recommended_provider = "CPUExecutionProvider"

    if npu_info["available"]:
        primary_engine = npu_info["name"]
        display_name = f"AI Engine: {npu_info['name']}"
        recommended_provider = npu_info["provider"]
    elif cuda_info["available"]:
        primary_engine = cuda_info["name"]
        display_name = f"AI Engine: {cuda_info['name']} (CUDA)"
        recommended_provider = "CUDAExecutionProvider" if "CUDAExecutionProvider" in onnx_providers else "DmlExecutionProvider"
    elif dml_info["available"]:
        primary_engine = dml_info["name"]
        display_name = f"AI Engine: DirectML ({dml_info['name']})"
        recommended_provider = "DmlExecutionProvider"

    return {
        "primary_engine": primary_engine,
        "display_name": display_name,
        "recommended_provider": recommended_provider,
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

    # Fallback chuỗi đầy đủ:
    for p in ["QNNExecutionProvider", "OpenVINOExecutionProvider", "DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]:
        if p in available and p not in providers:
            providers.append(p)

    if "CPUExecutionProvider" not in providers and "CPUExecutionProvider" in available:
        providers.append("CPUExecutionProvider")

    return providers

if __name__ == "__main__":
    import json
    info = detect_all_hardware()
    print(json.dumps(info, ensure_ascii=False, indent=2))
