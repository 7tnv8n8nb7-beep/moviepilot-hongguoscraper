"""
批量刮削辅助模块：目录扫描、剧名清洗、最佳匹配。

设计目标：短剧文件夹名往往带各种噪声（分辨率、集数、年份、发布组等），
需要先清洗再与红果搜索结果做模糊匹配，取相似度最高且过阈值的结果。
"""
import difflib
import os
import re
from typing import List, Dict, Optional, Tuple

# 常见噪声：季/集、分辨率、编码、字幕、版本标记
_NOISE_RE = re.compile(
    r"(?:"
    r"S\d{1,3}|E\d{1,4}(?:[-\~～]\d{1,4})?|"
    r"第\s*\d+(?:[-\~～]\d+)*\s*集|全\s*\d+(?:[-\~～]\d+)*\s*集|"
    r"\d+(?:[-\~～]\d+)*\s*集全?|"
    r"1080[Pp]|720[Pp]|2160[Pp]|4[Kk]|8[Kk]|WEB-?DL|WEB-?Rip|"
    r"H\.?264|H\.?265|HEVC|x264|x265|10bit|HDR|DV|DDP?\d?\.?\d?|"
    r"国语|中字|简中|繁中|字幕|清晰版|修复版|完整版|"
    r"VIP|独家|正版|高清|超清|蓝光|封面|海报"
    r")",
    re.I,
)
# 括号内容（年份、发布组、备注）
_BRACKET_RE = re.compile(r"[（(\[【][^)）\]】]*[)）\]】]")
# 文件扩展名
_EXT_RE = re.compile(r"\.(mp4|mkv|avi|mov|ts|rmvb|flv|wmv|m4v)$", re.I)


def normalize_name(name: str) -> str:
    """清洗剧名：去括号内容、去噪声词、去标点空白，返回小写。"""
    if not name:
        return ""
    s = str(name)
    s = _EXT_RE.sub("", s)
    s = _BRACKET_RE.sub("", s)
    s = _NOISE_RE.sub("", s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s.lower().strip()


def match_score(folder_name: str, title: str) -> float:
    """计算文件夹名与剧名的匹配分（0~1）。"""
    a = normalize_name(folder_name)
    b = normalize_name(title)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        return 0.85 + 0.14 * (len(shorter) / max(len(longer), 1))
    return difflib.SequenceMatcher(None, a, b).ratio()


def pick_best(folder_name: str, results: List[Dict],
              threshold: float = 0.5) -> Optional[Tuple[Dict, float]]:
    """从搜索结果中挑出与文件夹名最匹配的一条，低于阈值则返回 None。"""
    best: Optional[Dict] = None
    best_score = 0.0
    for r in results or []:
        sc = match_score(folder_name, r.get("title") or "")
        if sc > best_score:
            best, best_score = r, sc
    if best is not None and best_score >= threshold:
        return best, best_score
    return None


def search_keyword(folder_name: str) -> str:
    """生成用于搜索的关键词：优先用清洗后的名字。"""
    cleaned = normalize_name(folder_name)
    return cleaned if len(cleaned) >= 2 else (folder_name or "").strip()


def keyword_candidates(folder_name: str) -> List[str]:
    """
    生成搜索关键词候选（按优先级）：
    1. 完整清洗名
    2. 按标点/逗号切分的第一段
    3. 前若干字符的短词（红果对短词召回更好）
    去重后返回。
    """
    cleaned = normalize_name(folder_name)
    if not cleaned:
        return []
    cands = [cleaned]
    # 逗号/顿号/空格切分取首段
    parts = re.split(r"[,，、\s]+", cleaned)
    for p in parts:
        if len(p) >= 2 and p not in cands:
            cands.append(p)
    # 前缀降级：4 字、2 字（中文短剧名核心通常是开头几个字）
    for n in (6, 4, 2):
        if len(cleaned) > n:
            pre = cleaned[:n]
            if pre not in cands:
                cands.append(pre)
    return cands[:5]


def scan_subdirs(path: str, max_items: int = 20) -> List[Dict]:
    """扫描目录下的直接子文件夹（跳过隐藏目录），返回 name/path 列表。"""
    if not path or not os.path.isdir(path):
        return []
    out: List[Dict] = []
    try:
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            if os.path.isdir(full) and not name.startswith("."):
                out.append({"name": name, "path": full})
            if max_items and len(out) >= max_items:
                break
    except Exception:
        pass
    return out
