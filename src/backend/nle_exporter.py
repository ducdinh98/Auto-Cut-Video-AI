import os
import sys
import json
import uuid
import time
import subprocess
import urllib.parse
from datetime import datetime

_AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".wma", ".opus", ".aiff")


def _probe_media_dims_and_dur(fp, def_w=1920, def_h=1080, def_fps=30.0):
    """Đo chính xác width, height, fps, duration, has_video của file media (bỏ qua ảnh bìa attached_pic)."""
    w, h, fps, dur, has_video = 0, 0, float(def_fps or 30.0), 0.0, False
    if not fp or not os.path.exists(fp):
        return {"width": def_w, "height": def_h, "fps": fps, "duration": 10.0, "has_video": False}
    is_audio_ext = str(fp).lower().endswith(_AUDIO_EXTENSIONS)
    try:
        cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", fp]
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if res.returncode == 0 and res.stdout:
            data = json.loads(res.stdout)
            dur = float((data.get("format") or {}).get("duration") or 0.0)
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
                    sw = int(s.get("width") or 0)
                    sh = int(s.get("height") or 0)
                    if sw <= 0 or sh <= 0:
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
                        sw, sh = sh, sw
                    w, h, has_video = sw, sh, True
                    fr = s.get("avg_frame_rate") or s.get("r_frame_rate") or f"{def_fps}/1"
                    if "/" in str(fr):
                        num, den = str(fr).split("/", 1)
                        try:
                            if float(den) > 0 and float(num) > 0:
                                fps = float(num) / float(den)
                        except Exception:
                            pass
                    else:
                        try:
                            if float(fr) > 0:
                                fps = float(fr)
                        except Exception:
                            pass
                    if dur <= 0 and s.get("duration"):
                        try:
                            dur = float(s["duration"])
                        except Exception:
                            pass
                    break
    except Exception:
        pass

    if dur <= 0 or (not is_audio_ext and not has_video):
        try:
            import av
            with av.open(fp) as c:
                if dur <= 0 and c.duration:
                    dur = float(c.duration / 1000000.0)
                if not is_audio_ext and not has_video:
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
                        if (s.width or 0) > 0 and (s.height or 0) > 0:
                            w = int(s.width)
                            h = int(s.height)
                            fps = float(s.average_rate) if s.average_rate else fps
                            has_video = True
                            break
        except Exception:
            pass

    return {
        "width": w if w > 0 else def_w,
        "height": h if h > 0 else def_h,
        "fps": fps if fps > 0 else float(def_fps or 30.0),
        "duration": dur if dur > 0 else 10.0,
        "has_video": has_video,
    }


def _is_audio_only_source(video_path, metadata):
    metadata = metadata or {}
    if metadata.get("is_audio_only"):
        return True
    if str(video_path or "").lower().endswith(_AUDIO_EXTENSIONS):
        return True
    mw = int(metadata.get("width") or 0)
    mh = int(metadata.get("height") or 0)
    if mw <= 0 or mh <= 0:
        return not _probe_media_dims_and_dur(video_path).get("has_video", False)
    return False


def _pick_dominant_canvas_from_infos(infos, def_w=1920, def_h=1080, def_fps=30.0):
    valid = [
        info for info in (infos or [])
        if info.get("has_video") and int(info.get("width") or 0) > 0 and int(info.get("height") or 0) > 0
    ]
    if not valid:
        return def_w, def_h, float(def_fps or 30.0)
    n_port = sum(1 for x in valid if int(x["height"]) > int(x["width"]))
    n_land = sum(1 for x in valid if int(x["width"]) > int(x["height"]))
    if n_port > n_land:
        pool = [x for x in valid if int(x["height"]) > int(x["width"])]
    elif n_land > n_port:
        pool = [x for x in valid if int(x["width"]) > int(x["height"])]
    else:
        pool = valid
    counts = {}
    for x in pool:
        wh = (int(x["width"]), int(x["height"]))
        counts[wh] = counts.get(wh, 0) + 1
    best_w, best_h = max(counts.keys(), key=lambda wh: (counts[wh], wh[0] * wh[1]))
    fps_vals = sorted([float(x.get("fps") or 30.0) for x in pool if float(x.get("fps") or 0) > 0])
    med_fps = fps_vals[len(fps_vals) // 2] if fps_vals else float(def_fps or 30.0)
    return best_w, best_h, med_fps


def _resolve_canvas_from_brolls(broll_segments, broll_clips, def_w=1920, def_h=1080, def_fps=30.0):
    cands = []
    for b in (broll_segments or []):
        p = b.get("path") if isinstance(b, dict) else None
        if p and p not in cands:
            cands.append(p)
    for bc in (broll_clips or []):
        p = bc.get("path") if isinstance(bc, dict) else str(bc)
        if p and p not in cands:
            cands.append(p)
    infos = []
    for p in cands:
        if os.path.exists(p):
            infos.append(_probe_media_dims_and_dur(p, def_w=def_w, def_h=def_h, def_fps=def_fps))
    return _pick_dominant_canvas_from_infos(infos, def_w=def_w, def_h=def_h, def_fps=def_fps)


def _prepare_mapped_brolls(broll_segments, keep_segments, total_seq_sec, is_audio_full=False, probe_cache=None):
    """
    Ánh xạ B-Roll sang thời gian sequence sau cắt lọc.
    Khi is_audio_full=True, loại khe hở và bảo đảm phủ kín 100% [0.0, total_seq_sec].
    """
    if probe_cache is None:
        probe_cache = {}
    if not broll_segments or total_seq_sec <= 0.01:
        return []

    def _get_file_dur(path, raw_b=None):
        if path in probe_cache and probe_cache[path].get("duration", 0) > 0:
            return float(probe_cache[path]["duration"])
        if raw_b and float(raw_b.get("file_duration") or 0) > 0:
            fd = float(raw_b["file_duration"])
            probe_cache[path] = {"duration": fd}
            return fd
        info = _probe_media_dims_and_dur(path)
        probe_cache[path] = info
        return float(info.get("duration") or 10.0)

    min_dur = 0.005 if is_audio_full else 0.05
    mapped = []
    pool = []
    for b in broll_segments:
        bp = b.get("path")
        if not bp or not os.path.exists(bp):
            continue
        if bp not in pool:
            pool.append(bp)
        orig_s = float(b.get("start", 0.0))
        orig_e = float(b.get("end", orig_s))
        base_in = float(b.get("broll_start", 0.0) or 0.0)
        f_dur = max(0.2, _get_file_dur(bp, b))

        if not keep_segments:
            seq_s = max(0.0, min(total_seq_sec, orig_s))
            seq_e = max(0.0, min(total_seq_sec, orig_e))
            if seq_e - seq_s > min_dur:
                src_in = max(0.0, min(base_in, max(0.0, f_dur - (seq_e - seq_s))))
                mapped.append({"path": bp, "seq_start": seq_s, "seq_end": seq_e, "src_start": src_in, "file_dur": f_dur})
        else:
            for seg in keep_segments:
                ks, ke = float(seg["start"]), float(seg["end"])
                ov_s = max(orig_s, ks)
                ov_e = min(orig_e, ke)
                if ov_e - ov_s > min_dur:
                    seq_s = map_time_to_sequence(ov_s, keep_segments)
                    seq_e = map_time_to_sequence(ov_e, keep_segments)
                    if seq_e - seq_s > min_dur:
                        src_in = base_in + max(0.0, ov_s - orig_s)
                        src_in = max(0.0, min(src_in, max(0.0, f_dur - (seq_e - seq_s))))
                        mapped.append({"path": bp, "seq_start": seq_s, "seq_end": seq_e, "src_start": src_in, "file_dur": f_dur})

    mapped.sort(key=lambda x: (x["seq_start"], x["seq_end"]))
    deduped = []
    prev_end = 0.0
    for item in mapped:
        if item["seq_start"] < prev_end:
            shift = prev_end - item["seq_start"]
            item["seq_start"] = prev_end
            item["src_start"] += shift
        if item["seq_end"] - item["seq_start"] <= min_dur:
            continue
        dur = item["seq_end"] - item["seq_start"]
        item["src_start"] = max(0.0, min(item["src_start"], max(0.0, item["file_dur"] - dur)))
        deduped.append(item)
        prev_end = item["seq_end"]

    if not is_audio_full or not pool:
        return deduped

    def _tile_seq_gap(gs, ge, prev_p, next_p):
        out = []
        cur = gs
        cur_p = prev_p
        iters = 0
        max_iters = max(64, int((ge - gs) / 0.05) + 32)
        while ge - cur > 0.005 and iters < max_iters:
            iters += 1
            rem = ge - cur
            cands = [p for p in pool if p != cur_p] if len(pool) >= 2 else list(pool)
            if next_p and rem <= 6.0 and len(cands) >= 2:
                no_n = [p for p in cands if p != next_p]
                if no_n:
                    cands = no_n
            chosen = cands[(iters - 1) % len(cands)]
            fd = max(0.2, _get_file_dur(chosen))
            seg_d = min(rem, fd, 5.0 if rem > 6.5 else rem)
            if rem > 5.0 and (rem - 5.0) < 1.2 and rem <= fd:
                seg_d = rem
            seg_d = min(rem, max(0.05, seg_d)) if rem >= 0.05 else rem
            out.append({"path": chosen, "seq_start": cur, "seq_end": cur + seg_d, "src_start": 0.0, "file_dur": fd})
            cur += seg_d
            cur_p = chosen
        return out

    filled = []
    cursor = 0.0
    for item in deduped:
        gap = item["seq_start"] - cursor
        if gap > 0.005:
            prev_it = filled[-1] if filled else None
            if gap <= 1.0 and prev_it is not None and (item["seq_start"] - prev_it["seq_start"]) <= prev_it["file_dur"] + 1e-6:
                prev_it["seq_end"] = item["seq_start"]
                prev_it["src_start"] = max(0.0, min(prev_it["src_start"], max(0.0, prev_it["file_dur"] - (prev_it["seq_end"] - prev_it["seq_start"]))))
            elif gap <= 1.0 and (item["seq_end"] - cursor) <= item["file_dur"] + 1e-6:
                item["src_start"] = max(0.0, item["src_start"] - gap)
                item["seq_start"] = cursor
            else:
                filled.extend(_tile_seq_gap(cursor, item["seq_start"], prev_it["path"] if prev_it else None, item["path"]))
        filled.append(item)
        cursor = item["seq_end"]

    if total_seq_sec - cursor > 0.005:
        gap = total_seq_sec - cursor
        prev_it = filled[-1] if filled else None
        if gap <= 1.0 and prev_it is not None and (total_seq_sec - prev_it["seq_start"]) <= prev_it["file_dur"] + 1e-6:
            prev_it["seq_end"] = total_seq_sec
            prev_it["src_start"] = max(0.0, min(prev_it["src_start"], max(0.0, prev_it["file_dur"] - (prev_it["seq_end"] - prev_it["seq_start"]))))
        else:
            filled.extend(_tile_seq_gap(cursor, total_seq_sec, prev_it["path"] if prev_it else None, None))

    if filled:
        filled[0]["seq_start"] = 0.0
        for k in range(len(filled) - 1):
            filled[k]["seq_end"] = filled[k + 1]["seq_start"]
        filled[-1]["seq_end"] = total_seq_sec
        filled = [it for it in filled if it["seq_end"] - it["seq_start"] > 0.005]
    return filled

def seconds_to_timecode(seconds, fps=30):
    """Chuyển đổi giây sang định dạng Timecode chuẩn SMPTE: HH:MM:SS:FF."""
    if seconds is None or seconds < 0:
        seconds = 0
    total_frames = int(round(seconds * fps))
    hrs = total_frames // (3600 * fps)
    rem_frames = total_frames % (3600 * fps)
    mins = rem_frames // (60 * fps)
    rem_frames %= (60 * fps)
    secs = rem_frames // fps
    frames = rem_frames % fps
    return f"{hrs:02d}:{mins:02d}:{secs:02d}:{frames:02d}"

def map_time_to_sequence(time_sec, keep_segments):
    if not keep_segments:
        return time_sec
    seq_sec = 0.0
    for seg in keep_segments:
        s, e = float(seg["start"]), float(seg["end"])
        if s <= time_sec <= e:
            return seq_sec + (time_sec - s)
        elif time_sec < s:
            return seq_sec
        seq_sec += (e - s)
    return seq_sec

def generate_fcp7_xml(video_path, metadata, keep_segments, output_xml_path, broll_segments=None, is_cut_preview=True, broll_clips=None):
    """
    Xuất timeline dạng Final Cut Pro 7 / Premiere XML (.xml) chuẩn xmeml version 4.
    Tương thích 100% khi Import vào Adobe Premiere Pro, DaVinci Resolve, Final Cut Pro.
    """
    video_path = os.path.abspath(video_path)
    file_name = os.path.basename(video_path)
    is_audio_only = _is_audio_only_source(video_path, metadata)
    is_audio_full = any(bool(b.get("full_cover")) for b in (broll_segments or []))
    broll_probe_cache = {}

    width = int((metadata or {}).get("width") or 0)
    height = int((metadata or {}).get("height") or 0)
    raw_fps = float((metadata or {}).get("fps") or 30.0)
    if is_audio_only and not (
        (metadata or {}).get("resolution_source") == "broll" and width > 0 and height > 0
    ):
        width, height, raw_fps = _resolve_canvas_from_brolls(broll_segments, broll_clips, def_w=1920, def_h=1080, def_fps=raw_fps)
    if width <= 0:
        width = 1080
    if height <= 0:
        height = 1920
    fps = int(round(raw_fps))
    if fps <= 0:
        fps = 30
    
    clean_p = video_path.replace("\\", "/")
    encoded_path = urllib.parse.quote(clean_p, safe="/:")
    path_url = f"file://localhost/{encoded_path}"
    
    total_src_duration_sec = float(metadata.get("duration") or 0.0)
    if total_src_duration_sec <= 0:
        if keep_segments:
            total_src_duration_sec = max(float(s.get("end", 0)) for s in keep_segments)
        else:
            total_src_duration_sec = 100.0
    src_total_frames = int(round(total_src_duration_sec * fps))

    # Nếu người dùng TẮT 'Preview Cắt' (is_cut_preview is False):
    # Giữ nguyên 100% video gốc A-roll không cắt lát, B-roll chèn vào đúng vị trí thời gian gốc
    if not is_cut_preview:
        keep_segments = [{"start": 0.0, "end": total_src_duration_sec}]

    total_seq_frames = 0
    clip_items_video = []
    clip_items_audio = []

    file_id = "file-1"

    for idx, seg in enumerate(keep_segments):
        start_sec = float(seg["start"])
        end_sec = float(seg["end"])
        in_frame = max(0, int(round(start_sec * fps)))
        out_frame = max(in_frame + 1, int(round(end_sec * fps)))
        clip_dur = out_frame - in_frame

        tl_start = total_seq_frames
        tl_end = total_seq_frames + clip_dur
        total_seq_frames += clip_dur

        clip_id_v = f"clipitem-v-{idx + 1}"
        clip_id_a1 = f"clipitem-a1-{idx + 1}"

        if is_audio_only:
            audio_file_ref = f"""                <file id="{file_id}">
                  <name>{file_name}</name>
                  <pathurl>{path_url}</pathurl>
                  <rate>
                    <timebase>{fps}</timebase>
                    <ntsc>FALSE</ntsc>
                  </rate>
                  <duration>{src_total_frames}</duration>
                  <media>
                    <audio>
                      <samplecharacteristics>
                        <depth>16</depth>
                        <samplerate>48000</samplerate>
                      </samplecharacteristics>
                      <channelcount>2</channelcount>
                    </audio>
                  </media>
                </file>""" if idx == 0 else f'            <file id="{file_id}"/>'

            a1_item = f"""          <clipitem id="{clip_id_a1}">
            <name>{file_name}</name>
            <duration>{src_total_frames}</duration>
            <rate>
              <timebase>{fps}</timebase>
              <ntsc>FALSE</ntsc>
            </rate>
            <start>{tl_start}</start>
            <end>{tl_end}</end>
            <in>{in_frame}</in>
            <out>{out_frame}</out>
{audio_file_ref}
            <sourcetrack>
              <mediatype>audio</mediatype>
              <trackindex>1</trackindex>
            </sourcetrack>
          </clipitem>"""
            clip_items_audio.append(a1_item)
        else:
            file_elem = f"""                <file id="{file_id}">
                  <name>{file_name}</name>
                  <pathurl>{path_url}</pathurl>
                  <rate>
                    <timebase>{fps}</timebase>
                    <ntsc>FALSE</ntsc>
                  </rate>
                  <duration>{src_total_frames}</duration>
                  <media>
                    <video>
                      <samplecharacteristics>
                        <width>{width}</width>
                        <height>{height}</height>
                      </samplecharacteristics>
                    </video>
                    <audio>
                      <samplecharacteristics>
                        <depth>16</depth>
                        <samplerate>48000</samplerate>
                      </samplecharacteristics>
                      <channelcount>2</channelcount>
                    </audio>
                  </media>
                </file>"""

            v_item = f"""          <clipitem id="{clip_id_v}">
            <name>{file_name}</name>
            <duration>{src_total_frames}</duration>
            <rate>
              <timebase>{fps}</timebase>
              <ntsc>FALSE</ntsc>
            </rate>
            <start>{tl_start}</start>
            <end>{tl_end}</end>
            <in>{in_frame}</in>
            <out>{out_frame}</out>
{file_elem}
          </clipitem>"""
            clip_items_video.append(v_item)

            a1_item = f"""          <clipitem id="{clip_id_a1}">
            <name>{file_name}</name>
            <duration>{src_total_frames}</duration>
            <rate>
              <timebase>{fps}</timebase>
              <ntsc>FALSE</ntsc>
            </rate>
            <start>{tl_start}</start>
            <end>{tl_end}</end>
            <in>{in_frame}</in>
            <out>{out_frame}</out>
            <file id="{file_id}"/>
            <sourcetrack>
              <mediatype>audio</mediatype>
              <trackindex>1</trackindex>
            </sourcetrack>
          </clipitem>"""
            clip_items_audio.append(a1_item)

    broll_track_xml = ""
    if broll_segments:
        prepared_brolls = _prepare_mapped_brolls(
            broll_segments,
            keep_segments,
            total_seq_frames / float(fps),
            is_audio_full=is_audio_full,
            probe_cache=broll_probe_cache,
        )
        broll_clips_xml = []
        prev_tl_end = 0
        n_pb = len(prepared_brolls)
        for b_idx, b in enumerate(prepared_brolls):
            b_path = b["path"]
            b_name = os.path.basename(b_path)
            b_clean = b_path.replace("\\", "/")
            b_encoded = urllib.parse.quote(b_clean, safe="/:")
            b_url = f"file://localhost/{b_encoded}"
            b_id = f"file-broll-{b_idx + 1}"

            if is_audio_full:
                b_tl_start = prev_tl_end
                if b_idx == n_pb - 1:
                    b_tl_end = max(b_tl_start + 1, total_seq_frames)
                else:
                    b_tl_end = int(round(b["seq_end"] * fps))
                if b_tl_end <= b_tl_start:
                    continue
                prev_tl_end = b_tl_end
            else:
                b_tl_start = int(round(b["seq_start"] * fps))
                b_tl_end = int(round(b["seq_end"] * fps))
                if b_tl_end <= b_tl_start:
                    continue

            b_dur_frames = b_tl_end - b_tl_start
            b_src_total = max(b_dur_frames, int(round(float(b.get("file_dur", 10.0)) * fps)))
            b_in = int(round(float(b.get("src_start", 0.0)) * fps))
            b_in = max(0, min(b_in, max(0, b_src_total - b_dur_frames)))
            b_out = b_in + b_dur_frames

            b_item = f"""          <clipitem id="clipitem-broll-{b_idx + 1}">
            <name>{b_name}</name>
            <duration>{b_src_total}</duration>
            <rate>
              <timebase>{fps}</timebase>
              <ntsc>FALSE</ntsc>
            </rate>
            <start>{b_tl_start}</start>
            <end>{b_tl_end}</end>
            <in>{b_in}</in>
            <out>{b_out}</out>
            <file id="{b_id}">
              <name>{b_name}</name>
              <pathurl>{b_url}</pathurl>
              <rate>
                <timebase>{fps}</timebase>
                <ntsc>FALSE</ntsc>
              </rate>
              <duration>{b_src_total}</duration>
              <media>
                <video>
                  <samplecharacteristics>
                    <width>{width}</width>
                    <height>{height}</height>
                  </samplecharacteristics>
                </video>
              </media>
            </file>
          </clipitem>"""
            broll_clips_xml.append(b_item)
        if broll_clips_xml:
            broll_track_xml = f"""        <track>
{chr(10).join(broll_clips_xml)}
        </track>"""

    video_tracks_xml = broll_track_xml if (is_audio_only and broll_track_xml) else (
        f"""        <track>
{chr(10).join(clip_items_video)}
        </track>
{broll_track_xml}"""
    )

    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="sequence-1">
    <name>AutoCut_{os.path.splitext(file_name)[0]}</name>
    <duration>{total_seq_frames}</duration>
    <rate>
      <timebase>{fps}</timebase>
      <ntsc>FALSE</ntsc>
    </rate>
    <timecode>
      <rate>
        <timebase>{fps}</timebase>
        <ntsc>FALSE</ntsc>
      </rate>
      <string>00:00:00:00</string>
      <frame>0</frame>
      <displayformat>NDF</displayformat>
    </timecode>
    <media>
      <video>
        <format>
          <samplecharacteristics>
            <rate>
              <timebase>{fps}</timebase>
              <ntsc>FALSE</ntsc>
            </rate>
            <width>{width}</width>
            <height>{height}</height>
            <pixelaspectratio>square</pixelaspectratio>
          </samplecharacteristics>
        </format>
{video_tracks_xml}
      </video>
      <audio>
        <format>
          <samplecharacteristics>
            <depth>16</depth>
            <samplerate>48000</samplerate>
          </samplecharacteristics>
        </format>
        <track>
{chr(10).join(clip_items_audio)}
        </track>
      </audio>
    </media>
  </sequence>
</xmeml>
"""
    with open(output_xml_path, "w", encoding="utf-8") as f:
        f.write(xml_content)
    return output_xml_path

def generate_edl(video_path, metadata, keep_segments, output_edl_path):
    """
    Xuất danh sách quyết định cắt CMX 3600 Edit Decision List (.edl).
    Tương thích phổ quát với mọi NLE.
    """
    file_name = os.path.basename(video_path)
    raw_fps = float(metadata.get("fps") or 30.0)
    fps = int(round(raw_fps))
    if fps <= 0:
        fps = 30

    lines = [
        f"TITLE: AutoCut_{os.path.splitext(file_name)[0]}",
        "FCM: NON-DROP FRAME",
        ""
    ]

    total_rec_sec = 0.0
    for idx, seg in enumerate(keep_segments):
        start_sec = float(seg["start"])
        end_sec = float(seg["end"])
        dur = end_sec - start_sec

        src_in = seconds_to_timecode(start_sec, fps)
        src_out = seconds_to_timecode(end_sec, fps)

        rec_in = seconds_to_timecode(total_rec_sec, fps)
        total_rec_sec += dur
        rec_out = seconds_to_timecode(total_rec_sec, fps)

        ev_num = f"{idx + 1:03d}"
        lines.append(f"{ev_num}  AX       AA/V  C        {src_in} {src_out} {rec_in} {rec_out}")
        lines.append(f"* FROM CLIP NAME: {file_name}")
        lines.append("")

    with open(output_edl_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return output_edl_path

def generate_capcut_draft(video_path, metadata, keep_segments, words=None, custom_draft_dir=None, project_name="AutoCut_Project", broll_segments=None, is_cut_preview=True, broll_clips=None):
    """
    Tự động tạo thư mục Dự án CapCut Desktop (draft_content.json + timeline_layout.json + draft_meta_info.json + draft_cover.jpg).
    Tương thích 100% với CapCut Desktop 9.x / 10.x / 11.x.
    Mở trực tiếp hiển thị timeline đầy đủ, không bị màn hình đen, thumbnail video rõ nét.
    """
    import subprocess
    video_path = os.path.abspath(video_path)
    video_url = video_path.replace("\\", "/")
    file_name = os.path.basename(video_path)
    is_audio_only = _is_audio_only_source(video_path, metadata)
    is_audio_full = any(bool(b.get("full_cover")) for b in (broll_segments or []))
    broll_probe_cache = {}

    width = int((metadata or {}).get("width") or 0)
    height = int((metadata or {}).get("height") or 0)
    raw_fps = float((metadata or {}).get("fps") or 30.0)
    if is_audio_only and not (
        (metadata or {}).get("resolution_source") == "broll" and width > 0 and height > 0
    ):
        width, height, raw_fps = _resolve_canvas_from_brolls(broll_segments, broll_clips, def_w=1920, def_h=1080, def_fps=raw_fps)
    if width <= 0:
        width = 1920
    if height <= 0:
        height = 1080
    fps = raw_fps if raw_fps > 0 else 30.0
    duration_sec = float(metadata.get("duration") or 0.0)
    if duration_sec <= 0:
        if keep_segments:
            duration_sec = max(float(s.get("end", 0)) for s in keep_segments)
        else:
            duration_sec = 100.0
    duration_us = int(round(duration_sec * 1000000))
    now_us = int(time.time() * 1000000)

    # Nếu người dùng TẮT 'Preview Cắt' (is_cut_preview is False):
    # Giữ nguyên 100% video gốc A-roll không cắt lát, B-roll chèn vào đúng vị trí thời gian gốc
    if not is_cut_preview:
        keep_segments = [{"start": 0.0, "end": duration_sec}]

    # Tự động tìm thư mục Draft của CapCut từ globalSetting hoặc root_meta_info.json
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    global_setting_path = os.path.join(local_app_data, r"CapCut\User Data\Config\globalSetting")
    custom_from_setting = None
    if os.path.exists(global_setting_path):
        try:
            with open(global_setting_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.startswith("currentCustomDraftPath="):
                        val = line.strip().split("=", 1)[1]
                        val = val.replace("\\\\", "\\").strip()
                        if os.path.isdir(val):
                            custom_from_setting = val
                        break
        except Exception:
            pass

    def_capcut_root = os.path.join(local_app_data, r"CapCut\User Data\Projects\com.lveditor.draft")
    root_meta_path = os.path.join(def_capcut_root, "root_meta_info.json")

    # Ưu tiên số 1: Đường dẫn custom_draft_dir truyền trực tiếp (nếu có và hợp lệ)
    base_dir = None
    if custom_draft_dir and os.path.isdir(custom_draft_dir):
        base_dir = custom_draft_dir
    # Ưu tiên số 2: currentCustomDraftPath đọc từ CapCut globalSetting (nơi CapCut thực sự mở/lưu project)
    elif custom_from_setting and os.path.isdir(custom_from_setting):
        base_dir = custom_from_setting
    # Ưu tiên số 3: draft_root_path đã được lưu trong root_meta_info.json
    elif os.path.exists(root_meta_path):
        try:
            with open(root_meta_path, "r", encoding="utf-8") as f:
                rm = json.load(f)
            d_root = rm.get("draft_root_path")
            if d_root and os.path.isdir(d_root):
                base_dir = d_root
            elif rm.get("all_draft_store"):
                for st in rm["all_draft_store"]:
                    st_root = st.get("draft_root_path")
                    if st_root and os.path.isdir(st_root):
                        base_dir = st_root
                        break
        except Exception:
            pass

    # Ưu tiên số 4: Thư mục mặc định CapCut com.lveditor.draft trên ổ C:
    if not base_dir:
        if os.path.isdir(def_capcut_root):
            base_dir = def_capcut_root
        else:
            base_dir = os.path.join(os.path.expanduser("~"), "Downloads", "CapCut_Drafts")
            os.makedirs(base_dir, exist_ok=True)

    clean_name = "".join(c for c in project_name if c.isalnum() or c in (' ', '_', '-')).strip()
    if not clean_name:
        clean_name = f"AutoCut_{int(time.time())}"

    draft_folder = os.path.join(base_dir, clean_name)
    os.makedirs(draft_folder, exist_ok=True)

    # Dọn dẹp các file rác .tmp và .bak nếu có từ lần chạy trước
    for r_dir, _, r_files in os.walk(draft_folder):
        for rf in r_files:
            if rf.endswith((".tmp", ".bak")):
                try:
                    os.remove(os.path.join(r_dir, rf))
                except Exception:
                    pass

    # Tái sử dụng draft_id nếu đã tồn tại để tránh xung đột timeline trong CapCut
    proj_id = None
    existing_meta_path = os.path.join(draft_folder, "draft_meta_info.json")
    if os.path.exists(existing_meta_path):
        try:
            with open(existing_meta_path, "r", encoding="utf-8") as f:
                em = json.load(f)
            proj_id = em.get("draft_id")
        except Exception:
            pass
    if not proj_id:
        proj_id = str(uuid.uuid4()).upper()

    video_mat_id = str(uuid.uuid4()).upper()
    speed_mat_id = str(uuid.uuid4()).upper()
    canvas_mat_id = str(uuid.uuid4()).upper()
    sound_mat_id = str(uuid.uuid4()).upper()

    # 55 danh mục vật liệu chuẩn của CapCut 9.x
    cat_names = [
        'flowers', 'videos', 'tail_leaders', 'audios', 'images', 'texts', 'effects', 'stickers', 
        'canvases', 'transitions', 'audio_effects', 'audio_fades', 'beats', 'material_animations', 
        'placeholders', 'placeholder_infos', 'speeds', 'common_mask', 'chromas', 'text_templates', 
        'realtime_denoises', 'audio_pannings', 'audio_pitch_shifts', 'video_trackings', 'hsl', 
        'drafts', 'color_curves', 'hsl_curves', 'primary_color_wheels', 'log_color_wheels', 
        'video_effects', 'ai_text_effects', 'audio_balances', 'handwrites', 'manual_deformations', 
        'manual_beautys', 'plugin_effects', 'sound_channel_mappings', 'green_screens', 'shapes', 
        'material_colors', 'digital_humans', 'digital_human_model_dressing', 'smart_crops', 
        'ai_translates', 'audio_track_indexes', 'loudnesses', 'vocal_beautifys', 'vocal_separations', 
        'smart_relights', 'time_marks', 'multi_language_refs', 'video_shadows', 'video_strokes', 'video_radius'
    ]
    materials = {k: [] for k in cat_names}

    materials['videos'].append({
        "audio_fade": None,
        "cartoon_path": "",
        "category_id": "",
        "category_name": "local",
        "check_flag": 63487,
        "crop": {"lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0, "upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0},
        "crop_ratio": "free",
        "crop_scale": 1.0,
        "duration": duration_us,
        "extra_type_option": 0,
        "formula_id": "",
        "freeze": None,
        "has_audio": True,
        "height": height,
        "id": video_mat_id,
        "intensifies_audio_path": "",
        "intensifies_path": "",
        "is_clould": False,
        "is_copyright": False,
        "is_text_edit_overdub": False,
        "is_unified_beauty_mode": False,
        "local_id": "",
        "local_material_id": str(uuid.uuid4()),
        "material_id": "",
        "material_name": file_name,
        "material_url": "",
        "matting": {"enable_matting_stroke": False, "expansion": 0, "feather": 0, "flag": 0, "has_use_quick_brush": False, "has_use_quick_eraser": False, "interactiveTime": [], "is_clould": False, "mask_video_path": "", "path": "", "reverse": False, "strokes": []},
        "media_path": "",
        "object_locked": None,
        "origin_material_id": "",
        "path": video_url,
        "picture_from": "none",
        "picture_set_category_id": "",
        "picture_set_category_name": "",
        "request_id": "",
        "reverse_intensifies_path": "",
        "reverse_path": "",
        "smart_motion": None,
        "source": 0,
        "source_platform": 0,
        "stable": {"matrix_path": "", "stable_level": 0, "time_range": {"duration": 0, "start": 0}},
        "team_id": "",
        "type": "video",
        "video_algorithm": {"ai_background_configs": [], "ai_expression_driven": None, "ai_in_painting_config": [], "ai_motion_driven": None, "aigc_generate": None, "aigc_generate_list": [], "algorithms": [], "complement_frame_config": None, "deflicker": None, "gameplay_configs": [], "motion_blur_config": None, "mouth_shape_driver": None, "noise_reduction": None, "path": "", "quality_enhance": None, "skip_algorithm_index": [], "smart_complement_frame": None, "super_resolution": None, "time_range": None},
        "width": width
    })

    materials['speeds'].append({
        "curve_speed": None,
        "id": speed_mat_id,
        "mode": 0,
        "speed": 1.0,
        "type": "speed"
    })
    materials['canvases'].append({
        "album_image": "",
        "blur": 0.0,
        "color": "",
        "id": canvas_mat_id,
        "image": "",
        "image_id": "",
        "image_name": "",
        "source_platform": 0,
        "team_id": "",
        "type": "canvas_color"
    })
    materials['sound_channel_mappings'].append({
        "audio_channel_mapping": 0,
        "id": sound_mat_id,
        "is_config_open": False,
        "type": "none"
    })

    segments_main = []
    total_target_us = 0

    for seg in keep_segments:
        s_us = int(round(float(seg['start']) * 1000000))
        e_us = int(round(float(seg['end']) * 1000000))
        d_us = e_us - s_us
        if d_us <= 0:
            continue

        segments_main.append({
            "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False}, "rotation": 0.0, "scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
            "common_keyframes": [],
            "enable_adjust": True,
            "enable_color_curves": True,
            "enable_color_match_adjust": False,
            "enable_color_wheels": True,
            "enable_hsl": True,
            "enable_hsl_curves": True,
            "enable_lut": True,
            "enable_smart_color_adjust": False,
            "extra_material_refs": [speed_mat_id, canvas_mat_id, sound_mat_id],
            "group_id": "",
            "hdr_settings": None,
            "id": str(uuid.uuid4()).upper(),
            "intensifies_audio": False,
            "is_loop": False,
            "is_placeholder": False,
            "is_tone_modify": False,
            "keyframe_refs": [],
            "last_nonzero_volume": 1.0,
            "material_id": video_mat_id,
            "render_index": 0,
            "responsive_layout": {"enable": False, "horizontal_pos_layout": 0, "target_follow": "", "vertical_pos_layout": 0},
            "reverse": False,
            "source_timerange": {"duration": d_us, "start": s_us},
            "speed": 1.0,
            "state": 0,
            "target_timerange": {"duration": d_us, "start": total_target_us},
            "template_id": "",
            "template_scene": "default",
            "track_attribute": 0,
            "track_render_index": 0,
            "uniform_scale": {"on": True, "value": 1.0},
            "visible": True,
            "volume": 1.0
        })
        total_target_us += d_us

    tracks = [
        {
            "attribute": 0,
            "flag": 0,
            "id": str(uuid.uuid4()).upper(),
            "is_default_name": True,
            "name": "",
            "segments": segments_main,
            "type": "video"
        }
    ]

    # B-Roll Tracks
    broll_materials_created = {}
    broll_material_durs_us = {}
    if broll_segments:
        prepared_brolls = _prepare_mapped_brolls(
            broll_segments,
            keep_segments,
            total_target_us / 1000000.0,
            is_audio_full=is_audio_full,
            probe_cache=broll_probe_cache,
        )
        broll_segments_capcut = []
        prev_end_us = 0
        n_pb = len(prepared_brolls)
        for b_idx, b in enumerate(prepared_brolls):
            b_path = b["path"]
            b_url = os.path.abspath(b_path).replace("\\", "/")
            b_name = os.path.basename(b_path)
            b_mat_id = broll_materials_created.get(b_path)
            file_dur_us = broll_material_durs_us.get(b_path)
            if not b_mat_id:
                b_mat_id = str(uuid.uuid4()).upper()
                broll_materials_created[b_path] = b_mat_id
                file_dur_us = max(100000, int(round(float(b.get("file_dur", 10.0)) * 1000000)))
                broll_material_durs_us[b_path] = file_dur_us

                materials['videos'].append({
                    "audio_fade": None,
                    "cartoon_path": "",
                    "category_id": "",
                    "category_name": "local",
                    "check_flag": 63487,
                    "crop": {"lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0, "upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0},
                    "crop_ratio": "free",
                    "crop_scale": 1.0,
                    "duration": file_dur_us,
                    "extra_type_option": 0,
                    "formula_id": "",
                    "freeze": None,
                    "has_audio": False,
                    "height": height,
                    "id": b_mat_id,
                    "intensifies_audio_path": "",
                    "intensifies_path": "",
                    "is_clould": False,
                    "is_copyright": False,
                    "is_text_edit_overdub": False,
                    "is_unified_beauty_mode": False,
                    "local_id": "",
                    "local_material_id": str(uuid.uuid4()),
                    "material_id": "",
                    "material_name": b_name,
                    "material_url": "",
                    "matting": {"enable_matting_stroke": False, "expansion": 0, "feather": 0, "flag": 0, "has_use_quick_brush": False, "has_use_quick_eraser": False, "interactiveTime": [], "is_clould": False, "mask_video_path": "", "path": "", "reverse": False, "strokes": []},
                    "media_path": "",
                    "object_locked": None,
                    "origin_material_id": "",
                    "path": b_url,
                    "picture_from": "none",
                    "picture_set_category_id": "",
                    "picture_set_category_name": "",
                    "request_id": "",
                    "reverse_intensifies_path": "",
                    "reverse_path": "",
                    "smart_motion": None,
                    "source": 0,
                    "source_platform": 0,
                    "stable": {"matrix_path": "", "stable_level": 0, "time_range": {"duration": 0, "start": 0}},
                    "team_id": "",
                    "type": "video",
                    "video_algorithm": {"ai_background_configs": [], "ai_expression_driven": None, "ai_in_painting_config": [], "ai_motion_driven": None, "aigc_generate": None, "aigc_generate_list": [], "algorithms": [], "complement_frame_config": None, "deflicker": None, "gameplay_configs": [], "motion_blur_config": None, "mouth_shape_driver": None, "noise_reduction": None, "path": "", "quality_enhance": None, "skip_algorithm_index": [], "smart_complement_frame": None, "super_resolution": None, "time_range": None},
                    "width": width
                })

            if is_audio_full:
                b_start_us = prev_end_us
                if b_idx == n_pb - 1:
                    b_end_us = max(b_start_us + 1000, total_target_us)
                else:
                    b_end_us = int(round(b["seq_end"] * 1000000))
                b_dur_us_target = b_end_us - b_start_us
                if b_dur_us_target <= 0:
                    continue
                prev_end_us = b_end_us
            else:
                b_start_us = int(round(b["seq_start"] * 1000000))
                b_dur_us_target = int(round((b["seq_end"] - b["seq_start"]) * 1000000))
                if b_dur_us_target <= 50000:
                    continue

            if b_dur_us_target > file_dur_us:
                b_dur_us_target = file_dur_us
            src_start_us = int(round(float(b.get("src_start", 0.0)) * 1000000))
            src_start_us = max(0, min(src_start_us, max(0, file_dur_us - b_dur_us_target)))

            broll_segments_capcut.append({
                "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False}, "rotation": 0.0, "scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}},
                "common_keyframes": [],
                "enable_adjust": True,
                "enable_color_curves": True,
                "enable_color_match_adjust": False,
                "enable_color_wheels": True,
                "enable_hsl": True,
                "enable_hsl_curves": True,
                "enable_lut": True,
                "enable_smart_color_adjust": False,
                "extra_material_refs": [speed_mat_id, canvas_mat_id, sound_mat_id],
                "group_id": "",
                "hdr_settings": None,
                "id": str(uuid.uuid4()).upper(),
                "intensifies_audio": False,
                "is_loop": False,
                "is_placeholder": False,
                "is_tone_modify": False,
                "keyframe_refs": [],
                "last_nonzero_volume": 0.0,
                "material_id": b_mat_id,
                "render_index": 0,
                "responsive_layout": {"enable": False, "horizontal_pos_layout": 0, "target_follow": "", "vertical_pos_layout": 0},
                "reverse": False,
                "source_timerange": {"duration": b_dur_us_target, "start": src_start_us},
                "speed": 1.0,
                "state": 0,
                "target_timerange": {"duration": b_dur_us_target, "start": b_start_us},
                "template_id": "",
                "template_scene": "default",
                "track_attribute": 0,
                "track_render_index": 0,
                "uniform_scale": {"on": True, "value": 1.0},
                "visible": True,
                "volume": 0.0
            })

        if broll_segments_capcut:
            tracks.append({
                "attribute": 0,
                "flag": 0,
                "id": str(uuid.uuid4()).upper(),
                "is_default_name": True,
                "name": "",
                "segments": broll_segments_capcut,
                "type": "video"
            })

    # Đảm bảo TOÀN BỘ 100% video B-roll trong kho media (kể cả chưa chèn vào timeline) đều có mặt trong Media Bin của CapCut
    if broll_clips:
        for bc in broll_clips:
            bc_path = bc.get("path") if isinstance(bc, dict) else str(bc)
            if not bc_path or not os.path.exists(bc_path):
                continue
            if bc_path in broll_materials_created:
                continue
            bc_url = os.path.abspath(bc_path).replace("\\", "/")
            bc_name = os.path.basename(bc_path)
            bc_mat_id = str(uuid.uuid4()).upper()
            broll_materials_created[bc_path] = bc_mat_id
            bc_dur_sec = float(bc.get("duration", 10.0) if isinstance(bc, dict) else 10.0)
            bc_dur_us = int(round(bc_dur_sec * 1000000))

            materials['videos'].append({
                "audio_fade": None,
                "cartoon_path": "",
                "category_id": "",
                "category_name": "local",
                "check_flag": 63487,
                "crop": {"lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0, "upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0},
                "crop_ratio": "free",
                "crop_scale": 1.0,
                "duration": bc_dur_us,
                "extra_type_option": 0,
                "formula_id": "",
                "freeze": None,
                "has_audio": False,
                "height": height,
                "id": bc_mat_id,
                "intensifies_audio_path": "",
                "intensifies_path": "",
                "is_clould": False,
                "is_copyright": False,
                "is_text_edit_overdub": False,
                "is_unified_beauty_mode": False,
                "local_id": "",
                "local_material_id": str(uuid.uuid4()),
                "material_id": "",
                "material_name": bc_name,
                "material_url": "",
                "matting": {"enable_matting_stroke": False, "expansion": 0, "feather": 0, "flag": 0, "has_use_quick_brush": False, "has_use_quick_eraser": False, "interactiveTime": [], "is_clould": False, "mask_video_path": "", "path": "", "reverse": False, "strokes": []},
                "media_path": "",
                "object_locked": None,
                "origin_material_id": "",
                "path": bc_url,
                "picture_from": "none",
                "picture_set_category_id": "",
                "picture_set_category_name": "",
                "request_id": "",
                "reverse_intensifies_path": "",
                "reverse_path": "",
                "smart_motion": None,
                "source": 0,
                "source_platform": 0,
                "stable": {"matrix_path": "", "stable_level": 0, "time_range": {"duration": 0, "start": 0}},
                "team_id": "",
                "type": "video",
                "video_algorithm": {"ai_background_configs": [], "ai_expression_driven": None, "ai_in_painting_config": [], "ai_motion_driven": None, "aigc_generate": None, "aigc_generate_list": [], "algorithms": [], "complement_frame_config": None, "deflicker": None, "gameplay_configs": [], "motion_blur_config": None, "mouth_shape_driver": None, "noise_reduction": None, "path": "", "quality_enhance": None, "skip_algorithm_index": [], "smart_complement_frame": None, "super_resolution": None, "time_range": None},
                "width": width
            })



    draft_content = {
        "canvas_config": {"background": None, "height": height, "ratio": "original", "width": width},
        "color_space": 0,
        "config": {
            "adjust_max_index": 1,
            "attachment_info": [],
            "combination_max_index": 1,
            "export_range": None,
            "extract_audio_last_index": 1,
            "hdr_vivid": False,
            "lyrics_recognition_id": "",
            "lyrics_sync": True,
            "lyrics_taskinfo": [],
            "maintrack_adsorb": True,
            "material_save_mode": 0,
            "multi_language_current": "none",
            "multi_language_list": [],
            "multi_language_main": "none",
            "multi_language_mode": "none",
            "original_sound_last_index": 1,
            "record_audio_last_index": 1,
            "sticker_max_index": 1,
            "subtitle_keywords_config": None,
            "subtitle_recognition_id": "",
            "subtitle_sync": True,
            "subtitle_taskinfo": [],
            "system_font_list": [],
            "use_float_render": False,
            "video_mute": False,
            "voice_change_sync": False,
            "zoom_info_params": None
        },
        "cover": None,
        "create_time": int(time.time()),
        "draft_type": "video",
        "duration": total_target_us,
        "extra_info": None,
        "fps": fps,
        "free_render_index_mode_on": False,
        "function_assistant_info": None,
        "group_container": None,
        "id": proj_id,
        "is_drop_frame_timecode": False,
        "keyframe_graph_list": [],
        "keyframes": {"adjusts": [], "audios": [], "effects": [], "filters": [], "handwrites": [], "stickers": [], "texts": [], "videos": []},
        "last_modified_platform": {"app_id": 359289, "app_source": "cc", "app_version": "9.6.0", "device_id": "d88bb28ed684c7dde61739b4a8c719c2", "hard_disk_id": "", "mac_address": "5d2546071db39cc9445405efebe9e4a8", "os": "windows", "os_version": "10.0.26300"},
        "lyrics_effects": None,
        "materials": materials,
        "mixed_track_mode_on": False,
        "mutable_config": None,
        "name": os.path.basename(draft_folder),
        "new_version": "189.0.0",
        "platform": {"app_id": 359289, "app_source": "cc", "app_version": "9.6.0", "device_id": "d88bb28ed684c7dde61739b4a8c719c2", "hard_disk_id": "", "mac_address": "5d2546071db39cc9445405efebe9e4a8", "os": "windows", "os_version": "10.0.26300"},
        "relationships": [],
        "render_index_track_mode_on": True,
        "retouch_cover": None,
        "smart_ads_info": None,
        "source": "default",
        "static_cover_image_path": "",
        "time_marks": None,
        "tracks": tracks,
        "uneven_animation_template_info": None,
        "update_time": int(time.time()),
        "version": 360000
    }

    with open(os.path.join(draft_folder, "draft_content.json"), "w", encoding="utf-8") as f:
        json.dump(draft_content, f, ensure_ascii=False, indent=2)

    # 1. timeline_layout.json
    timeline_layout = {
        "dockItems": [
            {
                "dockIndex": 0,
                "ratio": 1,
                "timelineIds": [proj_id],
                "timelineNames": ["Dòng thời gian 01"]
            }
        ],
        "layoutOrientation": 1
    }
    with open(os.path.join(draft_folder, "timeline_layout.json"), "w", encoding="utf-8") as f:
        json.dump(timeline_layout, f, ensure_ascii=False)

    # 2. draft_settings
    draft_settings = f"""[General]
draft_create_time={int(time.time())}
draft_last_edit_time={int(time.time())}
real_edit_seconds=0
real_edit_keys=0
cloud_last_modify_platform=windows
"""
    with open(os.path.join(draft_folder, "draft_settings"), "w", encoding="utf-8") as f:
        f.write(draft_settings)

    # 3. Trích xuất thumbnail video làm draft_cover.jpg
    cover_path = os.path.join(draft_folder, "draft_cover.jpg")
    cover_src = video_path
    if is_audio_only and broll_segments:
        first_b = next((b.get("path") for b in broll_segments if b.get("path") and os.path.exists(b.get("path"))), None)
        if first_b:
            cover_src = first_b
    try:
        subprocess.run([
            "ffmpeg", "-y", "-ss", "1.0", "-i", cover_src, "-frames:v", "1", "-q:v", "2", cover_path
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

    # 4. draft_meta_info.json với đầy đủ draft_materials (bắt buộc cho CapCut 9.x / 10.x)
    meta_materials = [
        {
            "type": 0,
            "value": [
                {
                    "ai_group_type": "",
                    "create_time": int(time.time()),
                    "duration": duration_us,
                    "enter_from": 0,
                    "extra_info": file_name,
                    "file_Path": video_url,
                    "height": height,
                    "id": video_mat_id,
                    "import_time": int(time.time()),
                    "import_time_ms": now_us,
                    "item_source": 1,
                    "material_color_tag": "",
                    "md5": "",
                    "metetype": "video",
                    "roughcut_time_range": {"duration": duration_us, "start": 0},
                    "sub_time_range": {"duration": -1, "start": -1},
                    "type": 0,
                    "width": width
                }
            ]
        },
        {"type": 1, "value": []},
        {"type": 2, "value": []},
        {"type": 3, "value": []},
        {"type": 6, "value": []},
        {"type": 7, "value": []},
        {"type": 8, "value": []}
    ]

    if broll_segments:
        meta_broll_added = set()
        for b in broll_segments:
            b_p = b.get("path")
            if b_p and b_p not in meta_broll_added and os.path.exists(b_p):
                meta_broll_added.add(b_p)
                b_url = os.path.abspath(b_p).replace("\\", "/")
                b_name = os.path.basename(b_p)
                b_mat_id = broll_materials_created.get(b_p, str(uuid.uuid4()).upper())
                b_dur = broll_material_durs_us.get(b_p) or int(round(float(b.get("file_duration") or b.get("duration") or 10.0) * 1000000))
                meta_materials[0]["value"].append({
                    "ai_group_type": "",
                    "create_time": int(time.time()),
                    "duration": b_dur,
                    "enter_from": 0,
                    "extra_info": b_name,
                    "file_Path": b_url,
                    "height": height,
                    "id": b_mat_id,
                    "import_time": int(time.time()),
                    "import_time_ms": now_us,
                    "item_source": 1,
                    "material_color_tag": "",
                    "md5": "",
                    "metetype": "video",
                    "roughcut_time_range": {"duration": b_dur, "start": 0},
                    "sub_time_range": {"duration": -1, "start": -1},
                    "type": 0,
                    "width": width
                })

    # Đưa TOÀN BỘ 100% video B-roll trong kho media vào meta_materials của CapCut (Media Bin)
    if broll_clips:
        for bc in broll_clips:
            bc_path = bc.get("path") if isinstance(bc, dict) else str(bc)
            if not bc_path or not os.path.exists(bc_path):
                continue
            if bc_path in [b.get("path") for b in (broll_segments or [])]:
                continue
            bc_url = os.path.abspath(bc_path).replace("\\", "/")
            bc_name = os.path.basename(bc_path)
            bc_mat_id = broll_materials_created.get(bc_path, str(uuid.uuid4()).upper())
            bc_dur_sec = float(bc.get("duration", 10.0) if isinstance(bc, dict) else 10.0)
            bc_dur_us = int(round(bc_dur_sec * 1000000))

            meta_materials[0]["value"].append({
                "ai_group_type": "",
                "create_time": int(time.time()),
                "duration": bc_dur_us,
                "enter_from": 0,
                "extra_info": bc_name,
                "file_Path": bc_url,
                "height": height,
                "id": bc_mat_id,
                "import_time": int(time.time()),
                "import_time_ms": now_us,
                "item_source": 1,
                "material_color_tag": "",
                "md5": "",
                "metetype": "video",
                "roughcut_time_range": {"duration": bc_dur_us, "start": 0},
                "sub_time_range": {"duration": -1, "start": -1},
                "type": 0,
                "width": width
            })

    clean_draft_folder_fwd = draft_folder.replace("\\", "/")
    draft_drive = os.path.splitdrive(draft_folder)[0]
    removable_device = draft_drive if draft_drive and draft_drive.upper() != "C:" else ""
    norm_draft_root = os.path.normpath(os.path.dirname(draft_folder))

    # Cấu trúc Timelines chuẩn CapCut Desktop 9.6: project.json + <proj_id>/draft_content.json
    tl_dir = os.path.join(draft_folder, "Timelines")
    os.makedirs(tl_dir, exist_ok=True)
    project_json_data = {
        "config": {
            "color_space": 0,
            "hdr_vivid": False,
            "mixed_track_mode_on": False,
            "render_index_track_mode_on": True,
            "use_float_render": False
        },
        "create_time": now_us,
        "id": proj_id,
        "main_timeline_id": proj_id,
        "timelines": [
            {
                "create_time": now_us,
                "id": proj_id,
                "is_marked_delete": False,
                "name": "Dòng thời gian 01",
                "update_time": now_us
            }
        ],
        "update_time": now_us,
        "version": 0
    }
    with open(os.path.join(tl_dir, "project.json"), "w", encoding="utf-8") as f:
        json.dump(project_json_data, f, ensure_ascii=False, indent=2)

    tl_proj_dir = os.path.join(tl_dir, proj_id)
    os.makedirs(tl_proj_dir, exist_ok=True)
    with open(os.path.join(tl_proj_dir, "draft_content.json"), "w", encoding="utf-8") as f:
        json.dump(draft_content, f, ensure_ascii=False, indent=2)

    # Tính tổng dung lượng tài nguyên cho draft_timeline_materials_size
    total_materials_size = 0
    try:
        if os.path.exists(video_path):
            total_materials_size += os.path.getsize(video_path)
        if broll_segments:
            for b in broll_segments:
                bp = b.get("path")
                if bp and os.path.exists(bp):
                    total_materials_size += os.path.getsize(bp)
        if broll_clips:
            for bc in broll_clips:
                bcp = bc.get("path") if isinstance(bc, dict) else str(bc)
                if bcp and os.path.exists(bcp) and bcp not in [b.get("path") for b in (broll_segments or [])]:
                    total_materials_size += os.path.getsize(bcp)
    except Exception:
        pass

    draft_meta_info = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "cloud_package_completed_time": "",
        "draft_cloud_capcut_purchase_info": "",
        "draft_cloud_last_action_download": False,
        "draft_cloud_package_type": "",
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": "draft_cover.jpg",
        "draft_deeplink_url": "",
        "draft_enterprise_info": {
            "draft_enterprise_extra": "",
            "draft_enterprise_id": "",
            "draft_enterprise_name": "",
            "enterprise_material": []
        },
        "draft_fold_path": clean_draft_folder_fwd,
        "draft_has_unfinished_aigc_video_effect": False,
        "draft_id": proj_id,
        "draft_is_ae_produce": False,
        "draft_is_ai_packaging_used": False,
        "draft_is_ai_shorts": False,
        "draft_is_ai_translate": False,
        "draft_is_article_video_draft": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_from_deeplink": "false",
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_materials": meta_materials,
        "draft_materials_copied_info": [],
        "draft_name": os.path.basename(draft_folder),
        "draft_need_rename_folder": False,
        "draft_new_version": "",
        "draft_removable_storage_device": removable_device,
        "draft_root_path": norm_draft_root,
        "draft_segment_extra_info": [],
        "draft_timeline_materials_size_": int(total_materials_size),
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        "tm_duration": total_target_us
    }
    with open(os.path.join(draft_folder, "draft_meta_info.json"), "w", encoding="utf-8") as f:
        json.dump(draft_meta_info, f, ensure_ascii=False, indent=2)

    # 5. Đồng bộ vào root_meta_info.json của CapCut để hiển thị ngay trên Home screen
    clean_dir_fwd = draft_folder.replace("\\", "/")
    draft_root_dir = os.path.dirname(draft_folder).replace("\\", "/")
    cover_clean = cover_path.replace("\\", "/") if os.path.exists(cover_path) else ""
    store_entry = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "draft_cloud_last_action_download": False,
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": cover_clean,
        "draft_fold_path": clean_dir_fwd,
        "draft_id": proj_id,
        "draft_is_ai_shorts": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_json_file": f"{clean_dir_fwd}\\draft_content.json",
        "draft_name": os.path.basename(draft_folder),
        "draft_new_version": "",
        "draft_removable_storage_device": removable_device,
        "draft_root_path": norm_draft_root,
        "draft_source_platform": 0,
        "draft_timeline_materials_size": int(total_materials_size),
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "streaming_edit_draft_ready": True,
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        "tm_duration": total_target_us
    }

    # Đồng bộ vào cả thư mục custom và thư mục mặc định của CapCut
    sync_targets = set()
    sync_targets.add(os.path.join(base_dir, "root_meta_info.json"))
    sync_targets.add(os.path.join(local_app_data, r"CapCut\User Data\Projects\com.lveditor.draft\root_meta_info.json"))
    if custom_from_setting and os.path.isdir(custom_from_setting):
        sync_targets.add(os.path.join(custom_from_setting, "root_meta_info.json"))

    for target_meta in sync_targets:
        try:
            target_root_dir = os.path.dirname(target_meta).replace("\\", "/")
            r_data = {"all_draft_store": [], "draft_root_path": target_root_dir, "root_path": target_root_dir}
            if os.path.exists(target_meta):
                try:
                    with open(target_meta, "r", encoding="utf-8") as f:
                        r_data = json.load(f)
                except Exception:
                    pass
            r_data["all_draft_store"] = [x for x in r_data.get("all_draft_store", []) if x.get("draft_fold_path", "").replace("\\", "/") != clean_dir_fwd and x.get("draft_name") != os.path.basename(draft_folder)]
            r_data.setdefault("all_draft_store", []).insert(0, dict(store_entry))
            r_data["draft_root_path"] = target_root_dir
            r_data["root_path"] = target_root_dir
            with open(target_meta, "w", encoding="utf-8") as f:
                json.dump(r_data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    return draft_folder


def probe_filmora_media(fp, def_w=1920, def_h=1080, def_fps=30):
    w, h, fps, dur = def_w, def_h, def_fps, 10.0
    v_codec = "h264"
    a_rate = 48000
    a_channels = 2
    has_video = False
    is_audio_ext = str(fp or "").lower().endswith(_AUDIO_EXTENSIONS)
    if os.path.exists(fp):
        try:
            cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", fp]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            data = json.loads(res.stdout)
            dur = float(data.get("format", {}).get("duration") or dur)
            if not is_audio_ext:
                for s in data.get("streams", []):
                    if s.get("codec_type") == "video":
                        disp = s.get("disposition") or {}
                        if disp.get("attached_pic") == 1:
                            continue
                        cname = s.get("codec_name", "").lower()
                        if cname in ("mjpeg", "png", "bmp", "webp", "gif") and int(s.get("nb_frames") or 1) <= 1:
                            continue
                        sw = int(s.get("width") or 0)
                        sh = int(s.get("height") or 0)
                        if sw <= 0 or sh <= 0:
                            continue
                        rot = 0
                        tags = s.get("tags") or {}
                        if "rotate" in tags:
                            try: rot = int(float(tags["rotate"]))
                            except Exception: rot = 0
                        if rot == 0:
                            for sd in s.get("side_data_list") or []:
                                if "rotation" in sd:
                                    try: rot = int(float(sd["rotation"])); break
                                    except Exception: pass
                        if abs(rot) in (90, 270):
                            sw, sh = sh, sw
                        w, h = sw, sh
                        v_codec = cname
                        has_video = True
                        fr = s.get("avg_frame_rate", f"{def_fps}/1")
                        if "/" in fr:
                            num, den = fr.split("/")
                            fps = float(num) / float(den) if float(den) > 0 else float(def_fps)
                        else:
                            fps = float(fr)
                        break
            for s in data.get("streams", []):
                if s.get("codec_type") == "audio":
                    a_rate = int(s.get("sample_rate") or 48000)
                    a_channels = int(s.get("channels") or 2)
                    break
        except Exception:
            pass

    if v_codec in ["hevc", "h265"] or "hvc" in v_codec:
        vid_fourcc = 1129727304  # 'HEVC'
    elif v_codec in ["vp9"]:
        vid_fourcc = 540627030   # 'VP9 '
    elif v_codec in ["av1", "av01"]:
        vid_fourcc = 540104257   # 'AV1 '
    else:
        vid_fourcc = 875967048   # 'H264'

    ext = os.path.splitext(fp)[1].lower()
    container_fourcc = 538997873 if ext == ".mov" else 540299341

    return {
        "width": w, "height": h, "fps": fps, "duration": dur,
        "has_video": has_video,
        "codec": v_codec, "vid_fourcc": vid_fourcc,
        "container_fourcc": container_fourcc,
        "sample_rate": a_rate, "channels": a_channels
    }

def build_filmora_media_json(file_path, info):
    dur_100ns = int(round(info["duration"] * 10000000))
    total_frames = int(round(info["duration"] * info["fps"]))
    clean_p = file_path.replace("\\", "/")
    fps_int = int(round(info["fps"])) if info["fps"] > 0 else 30
    return {
        "version": "1.1.7",
        "file_name": clean_p,
        "sourceInfo": {
            "basicInfo": {
                "streamType": 2,
                "fourCC": info.get("container_fourcc", 540299341),
                "mediaLength": dur_100ns,
                "programCount": 1,
                "videoStreamCount": 1,
                "audioStreamCount": 1,
                "subPicStreamCount": 0,
                "bitRate": 20000000,
                "createDate": 1788511316
            },
            "vidStreamInfos": [
                {
                    "vidStreamId": 0,
                    "fourCC": info.get("vid_fourcc", 875967048),
                    "streamLength": dur_100ns,
                    "bitRate": 18000000,
                    "startTimestamp": 0,
                    "timestampOffset": 0,
                    "videoScanType": 2,
                    "width": info["width"],
                    "height": info["height"],
                    "frameRate": {"den": 1001 if abs(info["fps"] - 29.97) < 0.1 else 1, "num": 30000 if abs(info["fps"] - 29.97) < 0.1 else fps_int},
                    "maxFrameRate": {"den": 1000, "num": int(round(info["fps"] * 1000))},
                    "totalFrames": total_frames,
                    "xRatio": info["width"],
                    "yRatio": info["height"],
                    "rotation": 0,
                    "flipType": 0,
                    "gpsLatitude": 0.0,
                    "gpsLongitude": 0.0,
                    "cameraMaker": "None",
                    "cameraModel": "None",
                    "exposureTime": 0.0,
                    "premultiAlphaTypePhoto": -1,
                    "transferCharacteristics": 0,
                    "maxGopSize": fps_int,
                    "lastframeRate": {"den": 1, "num": fps_int},
                    "alphaChannel": 0,
                    "isDolbyVision": 0,
                    "colorSpaceSource": 0
                }
            ],
            "audStreamInfos": [
                {
                    "audStreamId": 1,
                    "fourCC": 541278529,
                    "streamLength": dur_100ns,
                    "sampleRate": info.get("sample_rate", 48000),
                    "channels": info.get("channels", 2),
                    "layout": 0,
                    "duration": info["duration"],
                    "bytesPerSecond": 24000,
                    "bitRate": 192000,
                    "bitDepth": 16,
                    "description": "Advanced Audio Codec"
                }
            ],
            "recordInfos": {}
        }
    }

def generate_filmora_project(video_path, metadata, keep_segments, output_wfp_path, broll_segments=None, is_cut_preview=True, broll_clips=None):
    """
    Tự động xuất dự án Wondershare Filmora (.wfp) chuẩn 100% tương thích Filmora 11, 12, 13, 14, 15.
    Hỗ trợ đầy đủ A-Roll (Video + Audio) và B-Roll Overlay (Video).
    Mở trực tiếp trên Filmora không bao giờ báo 'incompatible and cannot be opened'.
    Đầy đủ video thumbnail và hiển thị danh sách video trong Media Bin.
    """
    import zipfile, uuid, time, base64, subprocess

    video_path = os.path.abspath(video_path)
    clean_main_video = video_path.replace("\\", "/")
    file_name = os.path.basename(video_path)
    output_wfp_path = os.path.abspath(output_wfp_path)
    clean_out = output_wfp_path.replace("\\", "/")
    now_sec = int(time.time())
    proj_name = os.path.splitext(os.path.basename(output_wfp_path))[0]

    # Helper to probe video metadata
    def probe_media(fp):
        cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", fp]
    main_info = probe_filmora_media(video_path)
    main_w = main_info["width"]
    main_h = main_info["height"]
    main_fps = main_info["fps"]
    main_dur = main_info["duration"]
    main_dur_100ns = int(round(main_dur * 10000000))
    main_total_frames = int(round(main_dur * main_fps))

    def extract_thumb(fp):
        tmp_png = os.path.join(os.path.dirname(output_wfp_path), f"thumb_{uuid.uuid4().hex[:8]}.png")
        try:
            subprocess.run(["ffmpeg", "-y", "-ss", "1.0", "-i", fp, "-frames:v", "1", "-s", "320x180", tmp_png],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if os.path.exists(tmp_png):
                with open(tmp_png, "rb") as f_in:
                    d = f_in.read()
                os.remove(tmp_png)
                return d
        except Exception:
            pass
        if os.path.exists(tmp_png):
            try: os.remove(tmp_png)
            except Exception: pass
        return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"

    main_thumb_bytes = extract_thumb(video_path)

    main_dur = float(main_info["duration"])
    # Nếu người dùng TẮT 'Preview Cắt' (is_cut_preview is False):
    # Giữ nguyên 100% video gốc A-roll không cắt lát
    if not is_cut_preview:
        keep_segments = [{"start": 0.0, "end": main_dur}]

    broll_info_cache = {}
    if broll_segments:
        for b in broll_segments:
            bp = b.get("path")
            if bp and bp not in broll_info_cache and os.path.exists(bp):
                b_info = probe_filmora_media(bp)
                bthumb = extract_thumb(bp)
                b_info["thumb"] = bthumb
                b_info["guid"] = "{" + str(uuid.uuid4()).upper() + "}"
                b_info["res_uuid"] = str(uuid.uuid4())
                broll_info_cache[bp] = b_info

    # Đảm bảo TOÀN BỘ 100% video B-roll trong kho media được nạp cache và đưa vào Media Library của Filmora
    if broll_clips:
        for bc in broll_clips:
            bcp = bc.get("path") if isinstance(bc, dict) else str(bc)
            if bcp and bcp not in broll_info_cache and os.path.exists(bcp):
                bc_info = probe_filmora_media(bcp)
                bcthumb = extract_thumb(bcp)
                bc_info["thumb"] = bcthumb
                bc_info["guid"] = "{" + str(uuid.uuid4()).upper() + "}"
                bc_info["res_uuid"] = str(uuid.uuid4())
                broll_info_cache[bcp] = bc_info

    is_audio_full = any(bool(b.get("full_cover")) for b in (broll_segments or []))
    if not main_info.get("has_video"):
        meta_w = int((metadata or {}).get("width") or 0)
        meta_h = int((metadata or {}).get("height") or 0)
        meta_fps = float((metadata or {}).get("fps") or 0.0)
        if (metadata or {}).get("resolution_source") == "broll" and meta_w > 0 and meta_h > 0:
            main_w = meta_w
            main_h = meta_h
            if meta_fps > 0:
                main_fps = meta_fps
        elif broll_info_cache:
            main_w, main_h, main_fps = _pick_dominant_canvas_from_infos(
                list(broll_info_cache.values()), def_w=main_w, def_h=main_h, def_fps=main_fps
            )
        if broll_info_cache:
            main_thumb_bytes = next((bi["thumb"] for bi in broll_info_cache.values() if bi.get("thumb")), main_thumb_bytes)

    template_candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "filmora_template.wfp"),
        r"C:\Program Files\Auto Cut Video AI\resources\src\backend\filmora_template.wfp",
        r"F:\Work\2024\Youtube\Redmi Note 17 4G\Test_Filmora_LenTest.wfp",
        r"F:\Work\2024\Youtube\iPhone 20\iPhone 20.wfp"
    ]
    template_wfp = None
    for cand in template_candidates:
        if cand and os.path.exists(cand):
            template_wfp = cand
            break

    if not template_wfp:
        raise FileNotFoundError("Không tìm thấy file template Filmora (.wfp) để khởi tạo dự án.")

    with zipfile.ZipFile(template_wfp, "r") as zin, zipfile.ZipFile(output_wfp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        p_info = json.loads(zin.read("ProjectFolder/project_info.json"))
        tl_media_id = p_info["timeline_mediaId"]
        m_info = json.loads(zin.read("ProjectFolder/Medias/medias_info.json"))
        tl_wes = json.loads(zin.read(f"ProjectFolder/Medias/{tl_media_id}/timeline.wesproj"))

        p_info["project_file_name"] = proj_name
        p_info["proj_zip_save_path"] = clean_out
        p_info["project_timeline_resolution"] = [main_w, main_h]
        p_info["project_timeline_framerate"] = [int(round(main_fps)), 1]
        # Bắt buộc cho Filmora 11-15: project_date_modify và project_source là cặp hash toàn vẹn trong DataModel.dll
        # Giữ nguyên cặp date & source của template để không bị lỗi 600009 ("project not available")
        if "project_date_modify" not in p_info or "project_source" not in p_info:
            p_info["project_date_modify"] = 1788542698
            p_info["project_source"] = "defccd31826c75f89b723a3fd13a1279"

        ti = tl_wes["timelineInfos"][0]
        ti["resolutionWidth"] = main_w
        ti["resolutionHeight"] = main_h
        ti["frameRate"] = {"den": 1001 if abs(main_fps - 29.97) < 0.1 else 1, "num": 30000 if abs(main_fps - 29.97) < 0.1 else int(round(main_fps))}

        audio_trk = ti["trackInfos"][2]
        video_trk = ti["trackInfos"][3]
        broll_trk = ti["trackInfos"][5] if len(ti["trackInfos"]) > 5 else None

        sample_v = video_trk["clipList"][0]
        sample_a = audio_trk["clipList"][0]
        main_res_uuid = sample_v["sourceUuid"]

        for r in tl_wes.get("resources", []):
            if r.get("sourceUuid") == main_res_uuid:
                r["filename"] = f"file:/{clean_main_video}"
                r["fourCC"] = main_info.get("container_fourcc", 540299341)
                r["mediaLength"] = main_dur_100ns
                r["modifyDate"] = 1788511316
                for vs in r.get("vidStreamInfo", []):
                    vs["fourCC"] = main_info.get("vid_fourcc", 875967048)
                    vs["width"] = main_w
                    vs["height"] = main_h
                    vs["frameRate"] = ti["frameRate"]
                    vs["maxFrameRate"] = {"den": 1000, "num": int(round(main_fps * 1000))}
                    vs["streamLength"] = main_dur_100ns
                    vs["totalFrames"] = main_total_frames
                for aus in r.get("audStreamInfo", []):
                    aus["streamLength"] = main_dur_100ns
                    aus["duration"] = main_dur
                    aus["sampleRate"] = main_info.get("sample_rate", 48000)
                    aus["channels"] = main_info.get("channels", 2)
                break

        main_media_guid = "{E2480B98-1969-45bf-AC5F-74AAF0272288}"
        main_base_name = os.path.basename(video_path)
        main_name_b64 = base64.b64encode(os.path.splitext(main_base_name)[0].encode("utf-8")).decode("ascii")
        main_guid_b64 = base64.b64encode(main_media_guid.encode("utf-8")).decode("ascii")

        clean_media_items = {
            tl_media_id: m_info["media_items"].get(tl_media_id, {
                "download_url": "",
                "duration": 0,
                "id": tl_media_id,
                "media_type": 1048576,
                "name": "Untitle",
                "timeline_uuid": "{" + str(uuid.uuid4()).upper() + "}"
            }),
            main_media_guid: {
                "download_url": clean_main_video,
                "id": main_media_guid,
                "media_type": 8,
                "media_length": main_dur_100ns,
                "name": main_base_name,
                "mediaCreationInfo": '{"creationType":0}',
                "import_time": now_sec,
                "src_md5": "",
                "stream_idx": 0,
                "mark_info_list": [{"mark_in": -1, "mark_out": -1}],
                "scence_info": []
            }
        }

        # Đưa TẤT CẢ video B-roll trong kho media vào Media Bin của Filmora
        for bp, b_meta in broll_info_cache.items():
            b_abs = bp.replace("\\", "/")
            b_name = os.path.basename(bp)
            b_guid = b_meta["guid"]
            b_dur_100ns = int(round(b_meta["duration"] * 10000000))
            if b_guid not in clean_media_items:
                clean_media_items[b_guid] = {
                    "download_url": b_abs,
                    "id": b_guid,
                    "media_type": 8,
                    "media_length": b_dur_100ns,
                    "name": b_name,
                    "mediaCreationInfo": '{"creationType":0}',
                    "import_time": now_sec,
                    "src_md5": "",
                    "stream_idx": 0,
                    "mark_info_list": [{"mark_in": -1, "mark_out": -1}],
                    "scence_info": []
                }

        mediaClipsMapInfo = {}
        new_v_clips = []
        new_a_clips = []
        cur_tl = 0

        speed_main_param = json.dumps({
            "Version": 3,
            "ParameterType": 0,
            "keyframeSets": [
                {"_time": 0.0, "Interpolation": 6, "_value": 1.0},
                {"_time": main_dur, "Interpolation": 6, "_value": 1.0}
            ],
            "MD5": "a57ec05bf0a6295ad5a62dbc9e28e50e",
            "_totalTime": main_dur
        })

        for seg in keep_segments:
            s, e = float(seg["start"]), float(seg["end"])
            in_100ns = int(round(s * 10000000))
            out_100ns = int(round(e * 10000000))
            dur_100ns = out_100ns - in_100ns
            if dur_100ns <= 0: continue
            in_sec = in_100ns / 10000000.0
            out_sec = out_100ns / 10000000.0
            tl_begin = cur_tl
            tl_end = cur_tl + dur_100ns
            cur_tl = tl_end

            clip_v_guid = "{" + str(uuid.uuid4()).upper() + "}"
            clip_v_guid_bytes = (clip_v_guid + "\x00" * (64 - len(clip_v_guid))).encode("ascii")
            clip_v_guid_b64 = base64.b64encode(clip_v_guid_bytes).decode("ascii")

            v_clip = dict(sample_v)
            v_clip.pop("proxyFilename", None)
            v_clip["thisUId"] = str(uuid.uuid4()).lower()
            v_clip["filename"] = f"file:/{clean_main_video}"
            v_clip["sourceUuid"] = main_res_uuid
            v_clip["streamId"] = 0
            v_clip["inPoint"] = in_100ns
            v_clip["outPoint"] = out_100ns
            v_clip["tlBegin"] = tl_begin
            v_clip["tlEnd"] = tl_end
            v_clip["speed"] = {
                "offset": in_sec,
                "offsetEnd": out_sec,
                "reverse": False,
                "speedParam": speed_main_param
            }
            v_clip["userData"] = [
                {"data": "AAAAAA==", "key": 102, "size": 4},
                {"data": "AgAAAA==", "key": 103, "size": 4},
                {"data": "AQAAAA==", "key": 1, "size": 4},
                {"data": main_name_b64, "key": 50, "size": len(main_name_b64)},
                {"data": "AAAAAA==", "key": 2, "size": 4},
                {"data": main_guid_b64, "key": 10, "size": len(main_guid_b64)},
                {"data": clip_v_guid_b64, "key": 3, "size": 64},
                {"data": "AwAAAA==", "key": 6, "size": 4}
            ]
            new_v_clips.append(v_clip)
            mediaClipsMapInfo[clip_v_guid] = {"mediaId": main_media_guid, "subClips": {}}

            a_clip = dict(sample_a)
            a_clip.pop("proxyFilename", None)
            a_clip["thisUId"] = str(uuid.uuid4()).lower()
            a_clip["filename"] = f"file:/{clean_main_video}"
            a_clip["sourceUuid"] = main_res_uuid
            a_clip["streamId"] = 1
            a_clip["inPoint"] = in_100ns
            a_clip["outPoint"] = out_100ns
            a_clip["tlBegin"] = tl_begin
            a_clip["tlEnd"] = tl_end
            a_clip["speed"] = {
                "offset": in_sec,
                "offsetEnd": out_sec,
                "reverse": False,
                "speedParam": speed_main_param
            }
            a_clip["userData"] = [
                {"data": main_name_b64, "key": 50, "size": len(main_name_b64)},
                {"data": main_guid_b64, "key": 10, "size": len(main_guid_b64)},
                {"data": clip_v_guid_b64, "key": 3, "size": 64}
            ]
            new_a_clips.append(a_clip)

        video_trk["clipList"] = [] if not main_info.get("has_video") else new_v_clips
        audio_trk["clipList"] = new_a_clips

        if broll_segments and broll_trk is not None:
            filmora_probe_cache = {p: {"duration": bi["duration"]} for p, bi in broll_info_cache.items()}
            prepared_brolls = _prepare_mapped_brolls(
                broll_segments,
                keep_segments,
                cur_tl / 10000000.0,
                is_audio_full=is_audio_full,
                probe_cache=filmora_probe_cache,
            )
            new_b_clips = []
            prev_tl_end = 0
            n_pb = len(prepared_brolls)
            for b_idx, b in enumerate(prepared_brolls):
                bp = b["path"]
                if not bp or bp not in broll_info_cache:
                    continue
                b_meta = broll_info_cache[bp]
                b_abs = bp.replace("\\", "/")
                b_name = os.path.basename(bp)
                b_guid = b_meta["guid"]
                b_res_uuid = b_meta["res_uuid"]
                bw, bh, bfps, bdur = b_meta["width"], b_meta["height"], b_meta["fps"], b_meta["duration"]
                b_dur_100ns = int(round(bdur * 10000000))
                b_total_frames = int(round(bdur * bfps))

                clean_media_items[b_guid] = {
                    "download_url": b_abs,
                    "id": b_guid,
                    "media_type": 8,
                    "media_length": b_dur_100ns,
                    "name": b_name,
                    "mediaCreationInfo": '{"creationType":0}',
                    "import_time": now_sec,
                    "src_md5": "",
                    "stream_idx": 0,
                    "mark_info_list": [{"mark_in": -1, "mark_out": -1}],
                    "scence_info": []
                }

                if not any(r.get("sourceUuid") == b_res_uuid for r in tl_wes.get("resources", [])):
                    tl_wes["resources"].append({
                        "AIGCMeta": {"data": "", "size": 0},
                        "alphaPremultiply": 0,
                        "audStreamInfo": [],
                        "audioStreamCount": 0,
                        "bitRate": 20000000,
                        "createDate": -1,
                        "filename": f"file:/{b_abs}",
                        "fourCC": b_meta.get("container_fourcc", 540299341),
                        "mediaLength": b_dur_100ns,
                        "modifyDate": now_sec,
                        "programCount": 1,
                        "sourceUuid": b_res_uuid,
                        "streamType": 2,
                        "subPicStreamCount": 0,
                        "vidStreamInfo": [{
                            "ViewsCount": 1,
                            "alphaChannel": 0,
                            "bitRate": 18000000,
                            "bitsDepth": 24,
                            "cameraMaker": "",
                            "cameraModel": "",
                            "exposureTime": 0.0,
                            "flipType": 0,
                            "fourCC": b_meta.get("vid_fourcc", 875967048),
                            "frameRate": {"den": 1, "num": int(round(bfps))},
                            "height": bh,
                            "isDolbyVision": 0,
                            "matrixCoefficients": 0,
                            "maxFrameRate": {"den": 1000, "num": int(round(bfps * 1000))},
                            "maxGopSize": int(round(bfps)),
                            "rotation": 0,
                            "startTimestamp": 0,
                            "streamLength": b_dur_100ns,
                            "timestampOffset": 0,
                            "totalFrames": b_total_frames,
                            "vidStreamId": 0,
                            "videoScanType": 2,
                            "width": bw,
                            "xRatio": bw,
                            "yRatio": bh
                        }],
                        "videoStreamCount": 1
                    })

                if is_audio_full:
                    b_tl_begin = prev_tl_end
                    if b_idx == n_pb - 1:
                        b_tl_end = max(b_tl_begin + 1000, cur_tl)
                    else:
                        b_tl_end = int(round(b["seq_end"] * 10000000))
                    if b_tl_end <= b_tl_begin:
                        continue
                    prev_tl_end = b_tl_end
                else:
                    b_tl_begin = int(round(b["seq_start"] * 10000000))
                    b_tl_end = int(round(b["seq_end"] * 10000000))
                    if b_tl_end <= b_tl_begin:
                        continue

                dur_100ns = b_tl_end - b_tl_begin
                b_src_in = int(round(float(b.get("src_start", 0.0)) * 10000000))
                b_src_in = max(0, min(b_src_in, max(0, b_dur_100ns - dur_100ns)))
                b_src_out = b_src_in + dur_100ns
                b_in_sec = b_src_in / 10000000.0
                b_out_sec = b_src_out / 10000000.0

                speed_b = json.dumps({
                    "Version": 3,
                    "ParameterType": 0,
                    "keyframeSets": [
                        {"_time": 0.0, "Interpolation": 6, "_value": 1.0},
                        {"_time": bdur, "Interpolation": 6, "_value": 1.0}
                    ],
                    "MD5": "a57ec05bf0a6295ad5a62dbc9e28e50e",
                    "_totalTime": bdur
                })

                clip_b_guid = "{" + str(uuid.uuid4()).upper() + "}"
                clip_b_guid_bytes = (clip_b_guid + "\x00" * (64 - len(clip_b_guid))).encode("ascii")
                clip_b_guid_b64 = base64.b64encode(clip_b_guid_bytes).decode("ascii")
                b_name_b64 = base64.b64encode(os.path.splitext(b_name)[0].encode("utf-8")).decode("ascii")
                b_guid_b64 = base64.b64encode(b_guid.encode("utf-8")).decode("ascii")

                b_clip = dict(sample_v)
                b_clip.pop("proxyFilename", None)
                b_clip["thisUId"] = str(uuid.uuid4()).lower()
                b_clip["filename"] = f"file:/{b_abs}"
                b_clip["sourceUuid"] = b_res_uuid
                b_clip["streamId"] = 0
                b_clip["inPoint"] = b_src_in
                b_clip["outPoint"] = b_src_out
                b_clip["tlBegin"] = b_tl_begin
                b_clip["tlEnd"] = b_tl_end
                b_clip["speed"] = {
                    "offset": b_in_sec,
                    "offsetEnd": b_out_sec,
                    "reverse": False,
                    "speedParam": speed_b
                }
                b_clip["userData"] = [
                    {"data": "AAAAAA==", "key": 102, "size": 4},
                    {"data": "AgAAAA==", "key": 103, "size": 4},
                    {"data": "AQAAAA==", "key": 1, "size": 4},
                    {"data": b_name_b64, "key": 50, "size": len(b_name_b64)},
                    {"data": "AAAAAA==", "key": 2, "size": 4},
                    {"data": b_guid_b64, "key": 10, "size": len(b_guid_b64)},
                    {"data": clip_b_guid_b64, "key": 3, "size": 64},
                    {"data": "AwAAAA==", "key": 6, "size": 4}
                ]
                new_b_clips.append(b_clip)
                mediaClipsMapInfo[clip_b_guid] = {"mediaId": b_guid, "subClips": {}}

            broll_trk["clipList"] = new_b_clips

        ti["trackInfos"][0]["clipList"] = []
        ti["trackInfos"][1]["clipList"] = []
        if len(ti["trackInfos"]) > 4:
            ti["trackInfos"][4]["clipList"] = []
        for trk_idx in range(6, len(ti["trackInfos"])):
            ti["trackInfos"][trk_idx]["clipList"] = []

        p_info["project_timeline_duration"] = cur_tl
        clean_media_items[tl_media_id]["duration"] = cur_tl
        m_info["media_items"] = clean_media_items

        extra_data = {
            "allMarkersInfo": [],
            "fontNameInfo": [],
            "highlightInfo": [],
            "mediaClipsMapInfo": mediaClipsMapInfo,
            "pendingMarkersInfo": [],
            "usedBizFont": [],
            "usedTemplateResInfo": []
        }

        written_files = set()
        zout.writestr("ProjectFolder/project_info.json", json.dumps(p_info, ensure_ascii=False, indent=2))
        written_files.add("ProjectFolder/project_info.json")

        folder_items = []
        for k, v in clean_media_items.items():
            if v.get("media_type") != 1048576:
                folder_items.append(f'"media_item":"{k}"')
        folder_inner = ",".join(folder_items)
        media_struct_str = f'"media_structure":{{"visible":"true","SerializeDataOnlyProjectUsered":"false","Folder":{{"visible":"true","SerializeDataOnlyProjectUsered":"false",{folder_inner}}},"media_item":"{tl_media_id}"}}'
        media_items_str = '"media_items":' + json.dumps(clean_media_items, ensure_ascii=False)
        raw_medias_info = "{" + media_struct_str + "," + media_items_str + "}"

        zout.writestr("ProjectFolder/Medias/medias_info.json", raw_medias_info)
        written_files.add("ProjectFolder/Medias/medias_info.json")

        zout.writestr(f"ProjectFolder/Medias/{tl_media_id}/timeline.wesproj", json.dumps(tl_wes, ensure_ascii=False, indent=2))
        written_files.add(f"ProjectFolder/Medias/{tl_media_id}/timeline.wesproj")

        zout.writestr(f"ProjectFolder/Medias/{tl_media_id}/extra.json", json.dumps(extra_data, ensure_ascii=False, indent=2))
        written_files.add(f"ProjectFolder/Medias/{tl_media_id}/extra.json")

        # Ghi media.json và thumbnail.png cho Main video và từng B-roll video vào zip
        main_mjson = build_filmora_media_json(clean_main_video, main_info)
        zout.writestr(f"ProjectFolder/Medias/{main_media_guid}/media.json", json.dumps(main_mjson, ensure_ascii=False, indent=2))
        zout.writestr(f"ProjectFolder/Medias/{main_media_guid}/thumbnail.png", main_thumb_bytes)
        written_files.add(f"ProjectFolder/Medias/{main_media_guid}/media.json")
        written_files.add(f"ProjectFolder/Medias/{main_media_guid}/thumbnail.png")

        if broll_segments:
            for bp, bmeta in broll_info_cache.items():
                bg = bmeta["guid"]
                bmj = build_filmora_media_json(bp, bmeta)
                zout.writestr(f"ProjectFolder/Medias/{bg}/media.json", json.dumps(bmj, ensure_ascii=False, indent=2))
                zout.writestr(f"ProjectFolder/Medias/{bg}/thumbnail.png", bmeta["thumb"])
                written_files.add(f"ProjectFolder/Medias/{bg}/media.json")
                written_files.add(f"ProjectFolder/Medias/{bg}/thumbnail.png")

        for item in zin.infolist():
            if item.filename not in written_files and not item.filename.startswith("ProjectFolder/Medias/{"):
                zout.writestr(item.filename, zin.read(item.filename))
                written_files.add(item.filename)

    return output_wfp_path


