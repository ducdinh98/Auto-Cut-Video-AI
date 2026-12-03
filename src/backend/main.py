import os
import sys
import io
import json
import argparse
import traceback

# Ép buộc stdout và stderr sử dụng UTF-8 trên Windows để tránh lỗi encoding charmap (cp1252)
if sys.platform.startswith('win'):
    if hasattr(sys.stdout, 'buffer'):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    if hasattr(sys.stderr, 'buffer'):
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

# Thêm thư mục hiện tại vào sys.path để import các module local
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from audio_processor import AudioProcessor
from nlp_processor import NLPProcessor
from video_processor import VideoProcessor
from llm_processor import LLMProcessor
from broll_processor import BRollProcessor
from nle_exporter import generate_capcut_draft, generate_filmora_project, generate_fcp7_xml

def send_ipc(msg_type, **kwargs):
    """Gửi tin nhắn dạng JSON tới Electron qua stdout."""
    payload = {"type": msg_type, **kwargs}
    print(json.dumps(payload, ensure_ascii=False), flush=True)

def progress_callback_wrapper(message, progress=0):
    send_ipc("progress", percent=progress, progress=progress, message=message)

def main():
    parser = argparse.ArgumentParser(description="Auto Cut Video Backend CLI Sidecar")
    parser.add_argument("--action", required=True, choices=["analyze", "process", "detect_gpu", "probe", "analyze_broll", "probe_broll", "export_capcut", "export_filmora", "export_premiere_xml", "generate_proxy", "generate_filmstrip", "detect_ai_hardware"], help="Hành động cần thực hiện")
    parser.add_argument("--input", help="Đường dẫn file video đầu vào")
    parser.add_argument("--output", help="Đường dẫn file video đầu ra (cho action process)")
    parser.add_argument("--cuts", help="Đường dẫn file JSON chứa danh sách cuts")
    parser.add_argument("--settings", help="Đường dẫn file JSON chứa cấu hình xử lý")
    
    args = parser.parse_args()

    try:
        # Đọc settings trước để lấy input nếu không truyền qua CLI
        settings = {}
        if args.settings and os.path.exists(args.settings):
            with open(args.settings, "r", encoding="utf-8") as f:
                settings = json.load(f)

        # Kiểm tra tính hợp lệ của input
        actual_input = args.input or settings.get("videoPath") or settings.get("inputPath")
        no_input_actions = ["analyze_broll", "export_capcut", "export_filmora", "export_premiere_xml", "detect_ai_hardware", "detect_gpu"]
        
        if not actual_input and args.action not in no_input_actions:
            send_ipc("error", message="Thiếu tham số --input cho hành động này.")
            sys.exit(1)
        
        if actual_input and not os.path.exists(actual_input) and args.action not in no_input_actions:
            send_ipc("error", message=f"File video đầu vào không tồn tại: {actual_input}")
            sys.exit(1)

        # Action: Detect GPU encoders for FFmpeg
        if args.action == "detect_gpu":
            vp = VideoProcessor()
            gpus = vp.detect_gpu_encoders()
            send_ipc("result", gpus=gpus)
            return

        # Action: Detect AI Hardware & NPU
        if args.action == "detect_ai_hardware":
            from hardware_dispatcher import detect_all_hardware
            hw_info = detect_all_hardware()
            send_ipc("result", hardware_info=hw_info)
            return

        # Action: Generate Video Proxy
        if args.action == "generate_proxy":
            vp = VideoProcessor()
            proxy_path = vp.generate_video_proxy(
                video_path=actual_input,
                progress_callback=progress_callback_wrapper
            )
            send_ipc("result", proxy_path=proxy_path)
            return

        # Action: Generate Filmstrip
        if args.action == "generate_filmstrip":
            vp = VideoProcessor()
            interval = float(settings.get("interval_sec", 1.0))
            meta = vp.generate_filmstrip(
                video_path=actual_input,
                interval_sec=interval,
                progress_callback=progress_callback_wrapper
            )
            send_ipc("result", filmstrip=meta)
            return

        # Action: Probe B-Roll clip
        if args.action == "probe_broll":
            bp = BRollProcessor()
            temp_dir = settings.get("temp_dir") or os.environ.get("TEMP")
            info = bp.probe_broll_clip(args.input, temp_dir=temp_dir)
            send_ipc("result", broll_info=info)
            return

        # Action: Analyze & Match B-Roll with Transcript
        if args.action == "analyze_broll":
            api_key = settings.get("llm_api_key", "")
            nlp_engine = settings.get("nlp_engine", "gemini")
            llm_model = settings.get("llm_model", "auto")
            
            bp = BRollProcessor(
                api_key=api_key,
                engine=nlp_engine,
                model=llm_model
            )
            transcript_words = settings.get("words", [])
            broll_clips = settings.get("brolls", [])
            broll_settings = settings.get("broll_settings", {})

            placements = bp.match_broll_with_transcript(
                transcript_words=transcript_words,
                broll_clips=broll_clips,
                settings=broll_settings,
                progress_callback=progress_callback_wrapper
            )
            send_ipc("result", broll_placements=placements, updated_brolls=broll_clips, api_error=bp.api_error_occurred, api_keys_status=bp.key_statuses)
            return

        # Action: Probe metadata
        if args.action == "probe":
            import av
            container = av.open(args.input)
            video_stream = next((s for s in container.streams if s.type == 'video'), None)
            audio_stream = next((s for s in container.streams if s.type == 'audio'), None)
            
            is_audio_only = (video_stream is None) and (audio_stream is not None)
            
            metadata = {
                "duration": container.duration / 1000000.0 if container.duration else 0.0,
                "width": video_stream.width if video_stream else 0,
                "height": video_stream.height if video_stream else 0,
                "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
                "codec": video_stream.codec_context.name if video_stream else (audio_stream.codec_context.name if audio_stream else "unknown"),
                "has_audio": audio_stream is not None,
                "has_video": video_stream is not None,
                "is_audio_only": is_audio_only
            }
            send_ipc("result", metadata=metadata)
            return

        # Action: Export CapCut Draft
        if args.action == "export_capcut":
            video_path = actual_input or settings.get("videoPath") or settings.get("inputPath")
            metadata = settings.get("metadata", {})
            if not metadata or not metadata.get("duration"):
                try:
                    import av
                    container = av.open(video_path)
                    video_stream = next((s for s in container.streams if s.type == 'video'), None)
                    metadata = {
                        "duration": container.duration / 1000000.0 if container.duration else 0.0,
                        "width": video_stream.width if video_stream else 1920,
                        "height": video_stream.height if video_stream else 1080,
                        "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
                    }
                except Exception:
                    pass

            keep_segments = settings.get("keep_segments") or settings.get("keepSegments") or []
            if not keep_segments and args.cuts and os.path.exists(args.cuts):
                with open(args.cuts, "r", encoding="utf-8") as f:
                    keep_segments = json.load(f)
            
            words = settings.get("words", [])
            custom_draft_dir = settings.get("custom_draft_dir") or settings.get("draft_root_dir")
            project_name = settings.get("project_name") or settings.get("projectName") or settings.get("defaultName") or "AutoCut_Project"
            broll_segments = settings.get("broll_segments") or settings.get("brollSegments") or settings.get("brollPlacements") or []

            is_cut_preview = settings.get("is_cut_preview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("isCutPreview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("preview_mode")
            if is_cut_preview is None:
                is_cut_preview = settings.get("previewMode", True)
            
            broll_clips = settings.get("broll_clips") or settings.get("brollClips") or settings.get("all_media_items") or []

            draft_path = generate_capcut_draft(
                video_path=video_path,
                metadata=metadata,
                keep_segments=keep_segments,
                words=words,
                custom_draft_dir=custom_draft_dir,
                project_name=project_name,
                broll_segments=broll_segments,
                is_cut_preview=is_cut_preview,
                broll_clips=broll_clips
            )
            send_ipc("result", 
                     draft_path=draft_path,
                     draft_folder=draft_path,
                     project_name=os.path.basename(draft_path))
            return

        # Action: Export Wondershare Filmora (.wfp)
        if args.action == "export_filmora":
            video_path = actual_input or settings.get("videoPath") or settings.get("inputPath")
            metadata = settings.get("metadata", {})
            if not metadata or not metadata.get("duration"):
                try:
                    import av
                    container = av.open(video_path)
                    video_stream = next((s for s in container.streams if s.type == 'video'), None)
                    metadata = {
                        "duration": container.duration / 1000000.0 if container.duration else 0.0,
                        "width": video_stream.width if video_stream else 1920,
                        "height": video_stream.height if video_stream else 1080,
                        "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
                    }
                except Exception:
                    pass

            keep_segments = settings.get("keep_segments") or settings.get("keepSegments") or []
            if not keep_segments and args.cuts and os.path.exists(args.cuts):
                with open(args.cuts, "r", encoding="utf-8") as f:
                    keep_segments = json.load(f)

            output_wfp = args.output or settings.get("output") or settings.get("output_path") or settings.get("outputPath")
            if not output_wfp:
                send_ipc("error", message="Thiếu đường dẫn file đầu ra (.wfp) cho export_filmora.")
                sys.exit(1)

            broll_segments = settings.get("broll_segments") or settings.get("brollSegments") or settings.get("brollPlacements") or []

            is_cut_preview = settings.get("is_cut_preview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("isCutPreview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("preview_mode")
            if is_cut_preview is None:
                is_cut_preview = settings.get("previewMode", True)
            
            broll_clips = settings.get("broll_clips") or settings.get("brollClips") or settings.get("all_media_items") or []

            wfp_path = generate_filmora_project(
                video_path=video_path,
                metadata=metadata,
                keep_segments=keep_segments,
                output_wfp_path=output_wfp,
                broll_segments=broll_segments,
                is_cut_preview=is_cut_preview,
                broll_clips=broll_clips
            )
            send_ipc("result", 
                     wfp_path=wfp_path,
                     output_path=wfp_path,
                     project_name=os.path.basename(wfp_path))
            return

        # Action: Export Premiere / DaVinci Resolve XML (.xml)
        if args.action == "export_premiere_xml":
            video_path = actual_input or settings.get("videoPath") or settings.get("inputPath")
            metadata = settings.get("metadata", {})
            if not metadata or not metadata.get("duration"):
                try:
                    import av
                    with av.open(video_path) as container:
                        video_stream = next((s for s in container.streams if s.type == 'video'), None)
                        metadata = {
                            "duration": container.duration / 1000000.0 if container.duration else 0.0,
                            "width": video_stream.width if video_stream else 1920,
                            "height": video_stream.height if video_stream else 1080,
                            "fps": float(video_stream.average_rate) if video_stream and video_stream.average_rate else 30.0,
                        }
                except Exception:
                    pass

            keep_segments = settings.get("keep_segments") or settings.get("keepSegments") or []
            if not keep_segments and args.cuts and os.path.exists(args.cuts):
                with open(args.cuts, "r", encoding="utf-8") as f:
                    keep_segments = json.load(f)

            output_xml = args.output or settings.get("output") or settings.get("output_path") or settings.get("outputPath")
            if not output_xml:
                send_ipc("error", message="Thiếu đường dẫn file đầu ra (.xml) cho export_premiere_xml.")
                sys.exit(1)

            broll_segments = settings.get("broll_segments") or settings.get("brollSegments") or settings.get("brollPlacements") or []

            is_cut_preview = settings.get("is_cut_preview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("isCutPreview")
            if is_cut_preview is None:
                is_cut_preview = settings.get("preview_mode")
            if is_cut_preview is None:
                is_cut_preview = settings.get("previewMode", True)

            broll_clips = settings.get("broll_clips") or settings.get("brollClips") or settings.get("all_media_items") or []

            xml_path = generate_fcp7_xml(
                video_path=video_path,
                metadata=metadata,
                keep_segments=keep_segments,
                output_xml_path=output_xml,
                broll_segments=broll_segments,
                is_cut_preview=is_cut_preview,
                broll_clips=broll_clips
            )
            send_ipc("result", output_path=xml_path, project_name=os.path.basename(xml_path))
            return

        # Action: Analyze
        if args.action == "analyze":
            # 1. Khởi tạo AudioProcessor
            model_size = settings.get("model_size", "turbo")
            device = "cpu" if (settings.get("gpu") == "cpu" or not settings.get("use_gpu", True)) else "auto"
            
            ap = AudioProcessor(model_size=model_size, device=device)
            
            # 2. Transcribe
            words_list, metadata = ap.transcribe(
                video_path=args.input,
                model_size=model_size,
                device=device,
                progress_callback=progress_callback_wrapper
            )
            
            # 3. Phân tích HYBRID AI: Kết hợp AI Local (NLP nâng cấp) + AI Cloud (Gemini / OpenAI) + Ollama Local LLM
            nlp_engine = settings.get("nlp_engine", "gemini") # Tự động kích hoạt Hybrid AI (Local + Cloud)
            api_key = settings.get("llm_api_key", "") or settings.get("gemini_api_key", "")
            llm_model = settings.get("llm_model", "gemini-2.5-flash")
            custom_prompt = settings.get("custom_llm_prompt", "")

            processed_words = None
            keep_segments = None

            try:
                llm = LLMProcessor(
                    api_key=api_key,
                    engine=nlp_engine if nlp_engine in ["gemini", "openai", "local"] else "gemini",
                    model=llm_model,
                    custom_prompt=custom_prompt
                )
                llm_res = llm.process_with_llm(
                    words_list=words_list,
                    video_duration=metadata["duration"],
                    settings=settings,
                    progress_callback=progress_callback_wrapper
                )
                if llm_res is not None:
                    processed_words, keep_segments = llm_res
            except Exception as ex:
                send_ipc("progress", percent=75, message=f"Cảnh báo Hybrid LLM ({ex}). Chuyển về AI Local nâng cấp...")

            if processed_words is None:
                # Phân tích bằng NLPProcessor nội bộ đã nâng cấp (fallback an toàn)
                filler_words = settings.get("custom_filler_words", None)
                nlp = NLPProcessor(filler_words=filler_words)
                processed_words, keep_segments = nlp.process_transcript(
                    words_list=words_list,
                    video_duration=metadata["duration"],
                    settings=settings
                )
            
            # 4. Trả về kết quả cho Frontend
            send_ipc("result", 
                     words=processed_words, 
                     keep_segments=keep_segments, 
                     metadata=metadata)

        # Action: Process
        elif args.action == "process":
            if not args.output:
                send_ipc("error", message="Thiếu tham số --output cho hành động process.")
                sys.exit(1)
            
            if not args.cuts or not os.path.exists(args.cuts):
                send_ipc("error", message="Thiếu hoặc sai đường dẫn file JSON chứa các khoảng cuts (--cuts).")
                sys.exit(1)

            # Đọc danh sách segments cần giữ lại
            with open(args.cuts, "r", encoding="utf-8") as f:
                keep_segments = json.load(f)

            if not keep_segments:
                send_ipc("error", message="Danh sách cắt rỗng. Không có đoạn video nào được chọn để giữ lại.")
                sys.exit(1)

            vp = VideoProcessor()
            if not vp.check_ffmpeg():
                send_ipc("error", message="Không tìm thấy FFmpeg trên hệ thống. Vui lòng cài đặt FFmpeg trước.")
                sys.exit(1)

            mode = settings.get("export_mode", "accurate") # accurate (re-encode) hoặc fast (lossless copy)

            # Nếu có B-roll segments, bắt buộc dùng chế độ accurate để overlay mượt mà
            has_broll = bool(settings.get("broll_segments"))

            if mode == "fast" and not has_broll:
                vp.cut_lossless(
                    video_path=args.input,
                    keep_segments=keep_segments,
                    output_path=args.output,
                    progress_callback=progress_callback_wrapper
                )
            else:
                vp.cut_accurate(
                    video_path=args.input,
                    keep_segments=keep_segments,
                    output_path=args.output,
                    export_settings=settings,
                    progress_callback=progress_callback_wrapper
                )

    except Exception as e:
        err_msg = str(e)
        err_trace = traceback.format_exc()
        send_ipc("error", message=err_msg, trace=err_trace)
        sys.exit(1)

if __name__ == "__main__":
    main()
