# -*- coding: utf-8 -*-
"""
ONNX Semantic Multimodal Vision Engine (CLIP ViT-B-32 Quantized INT8) cho Auto Cut Video AI:
- Chạy 100% Offline trên mọi máy Windows (tận dụng GPU/NPU DirectML/CUDA nếu tương thích,
  tự động fallback mượt mà sang CPUExecutionProvider).
- Hỗ trợ đa lĩnh vực: Công nghệ, Gaming, Văn phòng/Code, Ẩm thực, Đồ uống, Du lịch,
  Phong cảnh, Nội thất, Mỹ phẩm, Thời trang, Thể thao, Vlog đời sống...
- Không cần cài đặt Ollama hay open_clip ngoài.
"""
import os
import sys
import json
import shutil
import numpy as np

if os.path.isdir(r"D:\cache"):
    os.environ.setdefault("HF_HOME", r"D:\cache\huggingface")
    os.environ.setdefault("HF_HUB_CACHE", r"D:\cache\huggingface\hub")

from cache_utils import get_autocut_cache_dir
from hardware_dispatcher import get_preferred_onnx_providers

_CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32).reshape(1, 3, 1, 1)
_CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32).reshape(1, 3, 1, 1)

_ENGINE_INSTANCE = None


def _find_clip_onnx_dir():
    """Tìm thư mục chứa vision_model_quantized.onnx và concept_bank_v2.npz (hoặc v1) (cache hoặc bundled)."""
    candidates = [
        get_autocut_cache_dir("models/clip_onnx"),
    ]
    env_models = os.environ.get("MODELS_DIR", "").strip()
    if env_models:
        candidates.append(os.path.join(env_models, "clip_onnx"))
    backend_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.abspath(os.path.join(backend_dir, "..", "..", "models", "clip_onnx")))
    candidates.append(os.path.abspath(os.path.join(os.path.dirname(sys.executable), "..", "models", "clip_onnx")))

    for bank_name in ("concept_bank_v2.npz", "concept_bank_v1.npz"):
        for c in candidates:
            vis_p = os.path.join(c, "vision_model_quantized.onnx")
            bank_p = os.path.join(c, bank_name)
            if os.path.isfile(vis_p) and os.path.isfile(bank_p):
                return c
    return candidates[0]


def _ensure_clip_assets():
    """Trả về đường dẫn clip_onnx dir, tự tải từ HuggingFace vào cache nếu máy mới chưa có."""
    clip_dir = _find_clip_onnx_dir()
    vis_p = os.path.join(clip_dir, "vision_model_quantized.onnx")
    bank_v2 = os.path.join(clip_dir, "concept_bank_v2.npz")
    bank_v1 = os.path.join(clip_dir, "concept_bank_v1.npz")
    if os.path.isfile(vis_p) and (os.path.isfile(bank_v2) or os.path.isfile(bank_v1)):
        return clip_dir

    # Máy mới chưa có sẵn trong cache/bundled -> tải vào cache/models/clip_onnx
    cache_dir = get_autocut_cache_dir("models/clip_onnx")
    os.makedirs(cache_dir, exist_ok=True)
    hf_cache = get_autocut_cache_dir("hf_hub")
    try:
        from huggingface_hub import hf_hub_download
        repo_id = "Xenova/clip-vit-base-patch32"
        if not os.path.isfile(os.path.join(cache_dir, "vision_model_quantized.onnx")):
            dl_v = hf_hub_download(repo_id=repo_id, filename="onnx/vision_model_quantized.onnx", cache_dir=hf_cache)
            shutil.copy2(dl_v, os.path.join(cache_dir, "vision_model_quantized.onnx"))
        for bname, bpath in (("concept_bank_v2.npz", bank_v2), ("concept_bank_v1.npz", bank_v1)):
            if os.path.isfile(bpath) and not os.path.isfile(os.path.join(cache_dir, bname)):
                shutil.copy2(bpath, os.path.join(cache_dir, bname))
    except Exception as ex:
        print(f"[Warning] Cannot auto-download CLIP ONNX assets: {ex}", file=sys.stderr)
    return cache_dir


def _preprocess_pil_batch(pil_images):
    """Resize bicubic cạnh ngắn=224, center crop 224x224, chuẩn hóa CLIP [N, 3, 224, 224] float32."""
    from PIL import Image
    arrs = []
    for img in pil_images:
        rgb = img.convert("RGB")
        w, h = rgb.size
        if w <= 0 or h <= 0:
            continue
        if w < h:
            nw, nh = 224, max(224, int(round(h * (224.0 / w))))
        else:
            nh, nw = 224, max(224, int(round(w * (224.0 / h))))
        res = rgb.resize((nw, nh), Image.BICUBIC)
        left = max(0, (nw - 224) // 2)
        top = max(0, (nh - 224) // 2)
        crop = res.crop((left, top, left + 224, top + 224))
        np_img = np.asarray(crop, dtype=np.float32) / 255.0
        np_chw = np.transpose(np_img, (2, 0, 1))
        arrs.append(np_chw)
    if not arrs:
        return None
    batch = np.stack(arrs, axis=0)
    batch = (batch - _CLIP_MEAN) / _CLIP_STD
    return batch.astype(np.float32)


class OnnxClipEngine:
    """Bộ phân tích ngữ nghĩa khung hình video bằng CLIP ViT-B-32 ONNX (Offline)."""

    def __init__(self):
        self.session = None
        self.active_provider = "CPUExecutionProvider"
        self.input_name = "pixel_values"
        self.output_idx = 0
        self.text_embeds = None
        self.concepts = []
        self.bank_version = "v1"
        self._load_error = None
        self._load()

    def _load(self):
        try:
            import onnxruntime as ort
            clip_dir = _ensure_clip_assets()
            vis_path = os.path.join(clip_dir, "vision_model_quantized.onnx")
            bank_v2 = os.path.join(clip_dir, "concept_bank_v2.npz")
            bank_v1 = os.path.join(clip_dir, "concept_bank_v1.npz")
            if os.path.isfile(bank_v2):
                bank_path = bank_v2
                self.bank_version = "v2"
            else:
                bank_path = bank_v1
                self.bank_version = "v1"
            if not (os.path.isfile(vis_path) and os.path.isfile(bank_path)):
                self._load_error = "Missing vision_model_quantized.onnx or concept_bank"
                return

            data = np.load(bank_path, allow_pickle=False)
            self.text_embeds = data["embeddings"].astype(np.float32)
            meta_str = str(data["meta_json"][0])
            self.concepts = json.loads(meta_str)

            # Model CLIP INT8 quantized tối ưu cho tập lệnh CPU AVX2/VNNI (~55ms/frame) và tránh crash DirectML trên toán tử QLinearMatMul
            pref_list = get_preferred_onnx_providers()
            sess_opts = ort.SessionOptions()
            sess_opts.log_severity_level = 3
            sess_opts.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) // 2))

            safe_candidates = []
            if "OpenVINOExecutionProvider" in pref_list:
                safe_candidates.append(["OpenVINOExecutionProvider", "CPUExecutionProvider"])
            safe_candidates.append(["CPUExecutionProvider"])

            for cand_providers in safe_candidates:
                try:
                    sess = ort.InferenceSession(vis_path, providers=cand_providers, sess_options=sess_opts)
                    in_name = sess.get_inputs()[0].name
                    out_names = [o.name for o in sess.get_outputs()]
                    out_idx = out_names.index("image_embeds") if "image_embeds" in out_names else 0
                    dummy = np.zeros((1, 3, 224, 224), dtype=np.float32)
                    sess.run(None, {in_name: dummy})
                    self.session = sess
                    self.input_name = in_name
                    self.output_idx = out_idx
                    used_provs = sess.get_providers()
                    self.active_provider = used_provs[0] if used_provs else "CPUExecutionProvider"
                    return
                except Exception:
                    continue
            self._load_error = "Unable to initialize ONNX Runtime session for CLIP vision model"
        except Exception as ex:
            self._load_error = str(ex)

    def is_ready(self) -> bool:
        return self.session is not None and self.text_embeds is not None and len(self.concepts) > 0

    def analyze_frames(self, pil_images, timestamps=None, sharp_scores=None, product_context=None):
        """
        Chấm điểm ngữ nghĩa lô ảnh trích xuất từ B-Roll (tối đa 4 khung hình),
        hỗ trợ hiệu chỉnh mềm theo ngữ cảnh sản phẩm công nghệ (smartwatch, audio, laptop, camera...).
        Trả về dict tương thích 100% với Vision LLM output của BRollProcessor.
        """
        if not self.is_ready() or not pil_images:
            return None

        batch = _preprocess_pil_batch(pil_images)
        if batch is None or batch.shape[0] == 0:
            return None

        outs = self.session.run(None, {self.input_name: batch})
        img_embeds = outs[self.output_idx].astype(np.float32)
        norms = np.linalg.norm(img_embeds, axis=1, keepdims=True)
        img_embeds = img_embeds / np.maximum(norms, 1e-8)

        # Kết hợp trọng số độ nét từng frame để ưu tiên khung hình rõ nét nhất
        n_frames = img_embeds.shape[0]
        if sharp_scores and len(sharp_scores) >= n_frames:
            w = np.array([max(0.15, float(s)) for s in sharp_scores[:n_frames]], dtype=np.float32)
            w = w / np.sum(w)
        else:
            w = np.full((n_frames,), 1.0 / n_frames, dtype=np.float32)

        mean_embed = np.sum(img_embeds * w[:, None], axis=0)
        mean_norm = float(np.linalg.norm(mean_embed))
        if mean_norm > 1e-8:
            mean_embed = mean_embed / mean_norm

        raw_sims = np.dot(self.text_embeds, mean_embed)  # shape: [num_concepts]
        cal_sims = raw_sims.copy()

        active_cat = ""
        ctx_conf = 0.0
        if isinstance(product_context, dict):
            active_cat = str(product_context.get("category") or "").strip().lower()
            ctx_conf = float(product_context.get("confidence") or 0.0)

        if active_cat not in ("", "general", "auto") and ctx_conf >= 0.35:
            for idx_c, c in enumerate(self.concepts):
                c_cat = str(c.get("category") or "").strip().lower()
                c_topic = str(c.get("topic") or "").strip().lower()
                if c_cat == active_cat:
                    cal_sims[idx_c] += 0.038
                elif c_cat == "shared_tech":
                    cal_sims[idx_c] += 0.015
                elif c_cat == "lifestyle":
                    if c_topic == "the_thao" and active_cat == "smartwatch":
                        cal_sims[idx_c] += 0.012
                elif c_cat:
                    if c_topic in ("man_hinh_phone", "ung_dung_app"):
                        cal_sims[idx_c] -= 0.015
                    else:
                        cal_sims[idx_c] -= 0.042

        order = np.argsort(-cal_sims)
        best_idx = int(order[0])
        top1 = self.concepts[best_idx]
        top2 = self.concepts[int(order[1])] if len(order) > 1 else top1

        _PHONE_TOPIC_ALIASES = {
            "camera_phone": "camera",
            "mat_lung_phone": "mat_lung",
            "man_hinh_phone": "man_hinh",
            "khung_vien_phone": "khung_vien",
            "tren_tay_phone": "tren_tay",
            "choi_game_phone": "choi_game",
            "phu_kien_phone": "phu_kien",
            "sac_pin_phone": "sac_pin",
        }

        def _norm_topic(t):
            return _PHONE_TOPIC_ALIASES.get(t, t)

        primary_topic = _norm_topic(top1.get("topic", "chi_tiet"))

        # Chọn best_in_sec dựa vào độ nét của từng frame
        best_in = 0.8
        if timestamps and len(timestamps) >= 1:
            if sharp_scores and len(sharp_scores) == len(timestamps):
                max_s = max(sharp_scores) if max(sharp_scores) > 0 else 1.0
                chosen = None
                for ts, sc in zip(timestamps, sharp_scores):
                    if float(ts) >= 0.4 and sc >= max_s * 0.75:
                        chosen = float(ts)
                        break
                if chosen is None:
                    best_f_idx = int(np.argmax(sharp_scores))
                    chosen = float(timestamps[best_f_idx])
                best_in = round(max(0.0, chosen), 2)
            else:
                best_in = round(float(timestamps[0]), 2)

        tags = []
        for t in list(top1.get("tags", [])) + list(top2.get("tags", [])):
            if t and t not in tags:
                tags.append(t)
            if len(tags) >= 8:
                break

        sec_topics = []
        for cand_idx in order[1:5]:
            ct = _norm_topic(self.concepts[int(cand_idx)].get("topic", ""))
            if ct and ct != primary_topic and ct not in sec_topics:
                sec_topics.append(ct)
            if len(sec_topics) >= 2:
                break

        return {
            "primary_topic": primary_topic,
            "secondary_topics": sec_topics,
            "category": top1.get("category", ""),
            "shot_type": top1.get("shot_type", "medium"),
            "best_in_sec": best_in,
            "description": top1["description"],
            "tags": tags,
            "top_score": round(float(raw_sims[best_idx]), 4),
            "bank_version": self.bank_version,
            "model_used": f"CLIP-ONNX ({self.active_provider.replace('ExecutionProvider', '')})",
        }


def get_onnx_clip_engine() -> OnnxClipEngine:
    global _ENGINE_INSTANCE
    if _ENGINE_INSTANCE is None:
        _ENGINE_INSTANCE = OnnxClipEngine()
    return _ENGINE_INSTANCE
