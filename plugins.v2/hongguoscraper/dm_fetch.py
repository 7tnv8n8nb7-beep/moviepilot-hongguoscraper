"""
红果弹幕抓取模块：从 series_id 拿完整数字 VID 目录，逐集抓官方弹幕，输出 ASS 字幕。

链路（全部复用 dm_sign 的客户端签名，零外部依赖）：
  1. preload : POST /novel/player/multi_video_detail/preload/v1
               -> data[series_id].video_data.video_list[{vid, vid_index, duration, ...}]
  2. danmaku : POST /novel/commentapi/comment/list/{vid}/v1/
               按 30 秒窗口分页，返回带 offset_time 的弹幕
  3. 转 ASS  : 标准 ASS 字幕，玩家播放器（PotPlayer/VLC/Infuse/MPV）自动加载

参考：jackotom/hongguo-drama src/native/danmaku.js + aston314/hongguo-tv series_directory.go。
上游为非公开接口，随时可能变化；所有失败都返回结构化结果，不抛异常到界面。
"""
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

from . import dm_sign

API_BASE = "https://api5-normal-sinfonlineb.fqnovel.com"
UA = ("com.phoenix.read/73532 (Linux; U; Android 16; zh_CN; 25053RT47C; "
      "Build/BP2A.250605.031.A3; Cronet/TTNetVersion:04657795 2026-01-23 "
      "QuicVersion:c67e9834 2025-09-08")

# 匿名设备指纹：持久化到文件，保证跨重启上游分配同一弹幕子集
DEVICE_ID = "1000000000000000001"
INSTALL_ID = "1000000000000000002"

PRELOAD_PATH = "/novel/player/multi_video_detail/preload/v1"
COMMENT_PATH = "/novel/commentapi/comment/list/{vid}/v1/"

PAGE_COUNT = 90
MAX_PAGES = 40
MAX_ITEMS = 3000
MAX_TEXT_LEN = 200
MAX_TIME_SECONDS = 604800
EFFECTIVE_DURATION_MS = 3600000
MAX_DURATION_MS = 24 * 60 * 60 * 1000
MAX_EMPTY_PAGES = 2
REQUEST_TIMEOUT = 20


def _ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _signed_post(path: str, body: dict, timeout: int = REQUEST_TIMEOUT) -> dict:
    """带官方签名的 POST，返回解析后的 JSON；失败抛 RuntimeError。"""
    import random
    stamp_ms = int(time.time() * 1000)
    nonce = bytes(random.getrandbits(8) for _ in range(11))
    query, headers = dm_sign.build_sign(stamp_ms, DEVICE_ID, INSTALL_ID, nonce)
    headers.update({
        "User-Agent": UA,
        "Accept": "application/json",
        "X-XS-From-Web": "0",
        "Sdk-Version": "2",
        "Content-Type": "application/json; charset=utf-8",
    })
    url = f"{API_BASE}{path}?{query}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    last = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as resp:
                raw = resp.read().decode("utf-8", "ignore")
            if not raw.strip():
                raise RuntimeError("接口返回空响应")
            return json.loads(raw)
        except Exception as e:
            last = e
            if attempt == 0:
                time.sleep(0.6)
    raise RuntimeError(f"请求失败: {last}")


# ---------- 1. 完整 VID 目录 ----------

def fetch_episodes(series_id: str) -> Tuple[bool, List[Dict], str]:
    """
    取剧集完整数字 VID 目录。
    返回 (success, episodes, error)。episodes: [{index, vid, duration, title}]
    """
    series_id = str(series_id or "").strip()
    if not re.match(r"^\d{6,30}$", series_id):
        return False, [], "剧集 ID 无效"
    body = {
        "dr_scene": "preload",
        "series_id": series_id,
        "biz_param": {
            "detail_page_version": 0,
            "disable_digg_stat": False,
            "disable_video_relate_book": False,
            "need_all_video_definition": False,
            "need_mp4_align": False,
            "source": 7,
            "use_os_player": False,
            "use_server_dns": False,
        },
    }
    try:
        payload = _signed_post(PRELOAD_PATH, body)
    except Exception as e:
        return False, [], f"剧集目录请求失败: {str(e)[:120]}"
    if str(payload.get("code")) != "0":
        return False, [], f"剧集目录返回错误: {payload.get('message', '')[:80]}"
    data = payload.get("data") or {}
    node = data.get(series_id) or {}
    vd = node.get("video_data") or {}
    video_list = vd.get("video_list") or []
    if not video_list:
        return False, [], "上游未返回分集列表"
    episodes = []
    for item in video_list:
        vid = str(item.get("vid") or "").strip()
        if not re.match(r"^[1-9]\d{0,29}$", vid):
            continue
        try:
            idx = int(item.get("vid_index") or 0)
        except (TypeError, ValueError):
            idx = 0
        try:
            duration = int(item.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        episodes.append({
            "index": idx,
            "vid": vid,
            "duration": duration,
            "title": str(item.get("title") or ""),
            "disable_play": bool(item.get("disable_play")),
        })
    episodes.sort(key=lambda e: e["index"])
    if not episodes:
        return False, [], "未解析到有效的分集 ID"
    return True, episodes, ""


# ---------- 2. 弹幕解析 ----------

def _as_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def _normalize_color(v) -> str:
    try:
        if isinstance(v, bool) or v is None:
            return "FFFFFF"
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return "FFFFFF"
            if re.match(r"^#[0-9a-fA-F]{6}$", s):
                return s[1:].upper()
            if re.match(r"^#[0-9a-fA-F]{3}$", s):
                return "".join(c * 2 for c in s[1:]).upper()
            n = int(s, 16) if s.lower().startswith("0x") else int(s)
        else:
            n = int(v)
        if n < 0:
            return "FFFFFF"
        return f"{n & 0xFFFFFF:06X}"
    except Exception:
        return "FFFFFF"


def _clean_text(text: str) -> str:
    out = []
    for ch in str(text):
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in "\u2028\u2029":
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out).strip()


def _parse_page(payload: dict, vid: str) -> Tuple[List[Dict], Optional[int], Optional[bool]]:
    """解析一页弹幕，返回 (items, next_ms, has_more)。"""
    data = payload.get("data") or {}
    rows = data.get("data_list") or []
    next_ms = None
    has_more = None
    extra = data.get("extra") or {}
    raw_next = _as_text(extra.get("next_query_danmaku_list_time")).strip()
    if raw_next:
        try:
            next_ms = int(raw_next)
        except ValueError:
            pass
    info = data.get("common_list_info") or {}
    flag = info.get("has_more")
    if isinstance(flag, bool):
        has_more = flag
    elif isinstance(flag, str):
        has_more = flag.strip().lower() in ("1", "true", "yes")
    cursor = info.get("cursor")
    if isinstance(cursor, str) and cursor.strip().startswith("{"):
        try:
            cursor = json.loads(cursor)
        except Exception:
            cursor = None
    if isinstance(cursor, dict):
        for key in ("end_offset_time", "next_offset_time", "offset"):
            try:
                cand = int(cursor[key])
            except (KeyError, TypeError, ValueError):
                continue
            if next_ms is None or cand > next_ms:
                next_ms = cand
            break
    if has_more is False:
        next_ms = None

    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        comment = row.get("comment") or {}
        if not isinstance(comment, dict):
            continue
        common = comment.get("common") or {}
        group_id = _as_text(common.get("group_id"))
        if group_id and group_id != vid:
            continue
        if _as_text(common.get("status")) != "1":
            continue
        content = common.get("content") or {}
        text = _as_text(content.get("text") if isinstance(content, dict) else None)
        expand = comment.get("expand") or {}
        time_raw = expand.get("offset_time")
        if time_raw is None:
            time_raw = comment.get("offset_time")
        color_raw = None
        for holder in (content, common, expand, comment):
            if not isinstance(holder, dict):
                continue
            for key in ("color", "font_color", "text_color", "col"):
                if holder.get(key) is not None:
                    color_raw = holder.get(key)
                    break
            if color_raw is not None:
                break
        items.append({
            "text": text,
            "time_raw": time_raw,
            "color": _normalize_color(color_raw),
        })
    if next_ms is not None and next_ms <= 0:
        next_ms = None
    return items, next_ms, has_more


def fetch_danmaku(series_id: str, vid: str, max_items: int = MAX_ITEMS) -> Tuple[List[Dict], str]:
    """
    抓一集弹幕。返回 (items, error)。items: [{time(秒), text, color}]
    """
    series_id = str(series_id or "").strip()
    vid = str(vid or "").strip()
    if not re.match(r"^\d{6,30}$", series_id) or not re.match(r"^\d{6,30}$", vid):
        return [], "剧集或分集 ID 无效"
    collected: List[Dict] = []
    seen = set()
    start = 0
    duration = EFFECTIVE_DURATION_MS
    empty_pages = 0
    failure = ""
    for page in range(MAX_PAGES):
        if page > 0:
            time.sleep(0.12)
        body = {
            "comment_source": 601,
            "server_channel": 1000,
            "group_id": vid,
            "group_type": 30,
            "comment_type": 20,
            "sort": 1,
            "count": PAGE_COUNT,
            "cursor": "",
            "aid": 8662,
            "compliance_status": 0,
            "business_param": {
                "book_id": series_id,
                "start_offset_time": start,
                "playlet_item_duration": duration,
                "need_danmaku_guide_type": [1, 3, 4, 2],
            },
        }
        try:
            payload = _signed_post(COMMENT_PATH.format(vid=vid), body)
        except Exception as e:
            failure = ("弹幕接口暂不可用" if not collected else "后续弹幕加载中断，已保留已获取部分")
            break
        if str(payload.get("code")) != "0" or not isinstance((payload.get("data") or {}).get("data_list"), list):
            failure = "弹幕接口响应无效"
            break
        page_items, next_ms, has_more = _parse_page(payload, vid)
        empty_pages = 0 if page_items else empty_pages + 1
        for item in page_items:
            try:
                raw = item["time_raw"]
                seconds = float(raw) / 1000.0 if raw is not None else None
            except (TypeError, ValueError):
                seconds = None
            if seconds is None or seconds < 0 or seconds > MAX_TIME_SECONDS:
                continue
            text = _clean_text(item["text"])
            if not text or len(text) > MAX_TEXT_LEN:
                continue
            key = f"{seconds:.3f}|{text}"
            if key in seen:
                continue
            seen.add(key)
            collected.append({"time": seconds, "text": text, "color": item["color"]})
            if len(collected) >= max_items:
                break
        if len(collected) >= max_items:
            break
        if next_ms is None:
            break
        if next_ms <= start or next_ms > MAX_TIME_SECONDS * 1000 or empty_pages >= MAX_EMPTY_PAGES:
            break
        start = next_ms
        duration = min(max(duration, start + EFFECTIVE_DURATION_MS), MAX_DURATION_MS)
    collected.sort(key=lambda it: it["time"])
    return collected, failure


# ---------- 3. ASS 字幕 ----------

ASS_HEADER = """[Script Info]
Title: {title}
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
Scroll Position: 0
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Microsoft YaHei,48,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,2,0,2,20,20,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ass_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


def _ass_color(rgb: str) -> str:
    """ASS 用 &HAABBGGRR（AA=透明度）。弹幕不透明。"""
    rgb = (rgb or "FFFFFF").upper()
    if len(rgb) != 6:
        rgb = "FFFFFF"
    rr, gg, bb = rgb[0:2], rgb[2:4], rgb[4:6]
    return f"&H00{bb}{gg}{rr}"


def _escape_ass(text: str) -> str:
    # ASS 特效行需转义花括号，反斜杠与换行也要处理
    return (text.replace("\\", r"\\")
                .replace("{", r"\{")
                .replace("}", r"\}")
                .replace("\n", " ")
                .replace("\r", " "))


def items_to_ass(items: List[Dict], title: str, default_duration: float = 5.0,
                 max_ei: int = 8, markers: Optional[List[Tuple[float, str]]] = None) -> str:
    """把弹幕列表转成 ASS 文本。同屏密集弹幕用简单分槽减少重叠。

    markers: [(秒, 文字)]，写成 ASS Comment 行，播放器忽略，方便核对每集起始时间。
    """
    lines = [ASS_HEADER.format(title=_escape_ass(title or "红果弹幕"))]
    if markers:
        for t, label in sorted(markers, key=lambda x: float(x[0])):
            stamp = _ass_time(float(t))
            lines.append(
                f"Comment: 0,{stamp},{stamp},Default,,0,0,0,,{_escape_ass(str(label))}\n"
            )
    # 按 0.5 秒粒度分槽，轮转 vertical margin 减少堆叠
    lane = 0
    prev_time = -10.0
    for it in items:
        t = float(it.get("time") or 0)
        text = _escape_ass(str(it.get("text") or ""))
        if not text:
            continue
        if t - prev_time > 1.2:
            lane = 0
        else:
            lane = (lane + 1) % max(1, max_ei)
        prev_time = t
        margin_v = 80 + lane * 62
        dur = default_duration
        color = _ass_color(it.get("color"))
        lines.append(
            f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + dur)},Default,,0,0,{margin_v},,"
            f"{{\\c{color}}}" + text + "\n"
        )
    return "".join(lines)


# ---------- 4. 下载整剧 ----------

VIDEO_EXTS = (".mp4", ".mkv", ".ts", ".avi", ".mov", ".flv", ".webm", ".m4v", ".rmvb", ".wmv")


def _detect_video_stem(folder: str, safe_title: str) -> str:
    """优先找目录（含 Season 01 子目录）里的 S01E01 视频，用它的文件名做合并字幕名。"""
    candidates = []
    for base in (folder, os.path.join(folder, "Season 01"), os.path.join(folder, "season 01")):
        if not os.path.isdir(base):
            continue
        try:
            names = sorted(os.listdir(base))
        except Exception:
            continue
        for name in names:
            if name.lower().endswith(VIDEO_EXTS):
                candidates.append(os.path.splitext(name)[0])
    if candidates:
        for stem in candidates:
            if re.search(r"(?i)s0*1\s*e0*1", stem):
                return stem
        for stem in candidates:
            if re.search(r"(?i)e0*1\b", stem):
                return stem
        return candidates[0]
    return f"{safe_title} - S01E01"


def download_series_danmaku(series_id: str, folder: str, title: str = "",
                            max_episodes: int = 0, max_items: int = MAX_ITEMS,
                            progress=None, should_stop=None,
                            merge: bool = False, keep_episode_files: bool = False,
                            duration_scale: float = 1.0, output_name: str = "",
                            default_duration: float = 5.0) -> Dict:
    """
    下载整剧弹幕到 folder。

    默认每集一个 ASS：{剧名} - E{集数}.ass
    merge=True 时：按每集时长顺延时间轴，把所有集弹幕合并成一个 ASS，文件名自动匹配
    目录里的 S01E01 视频（找不到则用 {剧名} - S01E01.ass）。
    keep_episode_files=True 可在合并模式下同时保留每集 ASS。
    duration_scale 用于微调偏移（用户合并视频时长与上游不一致时，例如 1.02）。
    progress: 可选回调 (done, total, current_index, ok, msg)
    should_stop: 可选回调 () -> bool
    返回汇总 dict。
    """
    result = {
        "success": False, "series_id": series_id, "folder": folder,
        "total": 0, "done": 0, "files": 0, "danmaku_count": 0,
        "errors": [], "written": [],
        "merged": False, "merged_file": "", "merged_count": 0,
        "total_duration": 0.0,
    }
    ok, episodes, err = fetch_episodes(series_id)
    if not ok:
        result["errors"].append(err)
        return result
    if max_episodes > 0:
        episodes = episodes[:max_episodes]
    result["total"] = len(episodes)
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception as e:
        result["errors"].append(f"无法创建目录: {str(e)[:100]}")
        return result
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", (title or "").strip()) or "红果短剧"

    collected_by_episode: List[Tuple[int, List[Dict], float]] = []
    valid_durations = [int(ep.get("duration") or 0) for ep in episodes
                       if int(ep.get("duration") or 0) > 0]
    fallback_duration = (sum(valid_durations) / len(valid_durations)) if valid_durations else 90.0

    for ep in episodes:
        if should_stop and should_stop():
            result["errors"].append("已停止")
            break
        idx = ep.get("index") or 0
        vid = ep.get("vid") or ""
        duration = int(ep.get("duration") or 0) or fallback_duration
        items, dm_err = fetch_danmaku(series_id, vid, max_items=max_items)
        file_ok = False
        if items:
            collected_by_episode.append((idx, items, float(duration)))
            if not merge or keep_episode_files:
                dest = os.path.join(folder, f"{safe_title} - E{idx:03d}.ass")
                try:
                    ass = items_to_ass(items, f"{safe_title} 第{idx}集",
                                       default_duration=default_duration)
                    with open(dest, "w", encoding="utf-8-sig") as f:
                        f.write(ass)
                    file_ok = True
                    result["files"] += 1
                    result["written"].append({"index": idx, "file": dest, "count": len(items)})
                except Exception as e:
                    result["errors"].append(f"E{idx:03d} 写入失败: {str(e)[:80]}")
        else:
            result["errors"].append(f"E{idx:03d} 无弹幕" + (f"（{dm_err}）" if dm_err else ""))
        result["done"] += 1
        if progress:
            try:
                progress(result["done"], result["total"], idx,
                         file_ok or (merge and bool(items)), dm_err)
            except Exception:
                pass

    result["danmaku_count"] = sum(len(items) for _, items, _ in collected_by_episode)

    if merge and collected_by_episode:
        try:
            scale = float(duration_scale or 1.0)
            if scale <= 0:
                scale = 1.0
        except (TypeError, ValueError):
            scale = 1.0
        offset = 0.0
        merged_items: List[Dict] = []
        markers: List[Tuple[float, str]] = []
        for idx, items, duration in collected_by_episode:
            markers.append((offset, f"第{idx}集 起（{offset:.1f}s，本集 {duration:.0f}s）"))
            for it in items:
                merged_items.append({
                    "time": float(it.get("time") or 0) + offset,
                    "text": it.get("text") or "",
                    "color": it.get("color") or "FFFFFF",
                })
            offset += duration * scale
        merged_items.sort(key=lambda it: it["time"])
        stem = (output_name or "").strip() or _detect_video_stem(folder, safe_title)
        stem = re.sub(r'[\\/:*?"<>|]', "_", stem)
        dest = os.path.join(folder, f"{stem}.ass")
        try:
            ass = items_to_ass(merged_items, f"{safe_title} 全季弹幕（合并）",
                               default_duration=default_duration, markers=markers)
            with open(dest, "w", encoding="utf-8-sig") as f:
                f.write(ass)
            result["merged"] = True
            result["merged_file"] = dest
            result["merged_count"] = len(merged_items)
            result["total_duration"] = offset
            result["files"] += 1
            result["written"].append({
                "index": 0, "file": dest, "count": len(merged_items),
                "merged": True,
            })
        except Exception as e:
            result["errors"].append(f"合并字幕写入失败: {str(e)[:100]}")

    result["success"] = result["files"] > 0
    return result


if __name__ == "__main__":
    import sys
    sid = sys.argv[1] if len(sys.argv) > 1 else "7687919221593885758"
    ok, eps, err = fetch_episodes(sid)
    print("episodes:", ok, len(eps), err)
    if ok:
        items, e = fetch_danmaku(sid, eps[0]["vid"])
        print("ep1 danmaku:", len(items), e)
        for it in items[:5]:
            print(f"  {it['time']:.3f}s [{it['color']}] {it['text']}")
