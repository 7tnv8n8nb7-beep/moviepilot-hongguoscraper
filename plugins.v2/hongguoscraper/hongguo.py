"""
红果短剧数据源模块

通过红果官网 (hongguoduanju.com) 的公开搜索接口获取短剧元数据。
- 搜索: GET /api/search/result/?query=<关键词>
- 海报: series_cover 字段，字节 CDN 直链，可直接下载

无需签名、无需 Cookie、无需第三方依赖（仅用 Python 标准库）。
返回字段：series_id / 标题 / 海报 / 简介 / 集数 / 年份 / 评分 / 分类标签。
"""
import json
import ssl
import time
import urllib.parse
import urllib.request
from typing import List, Dict, Optional

API_BASE = "https://hongguoduanju.com/api/search/result/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _http_get_json(url: str, timeout: int = 20, retries: int = 3) -> Optional[dict]:
    """标准库 GET，返回解析后的 JSON；网络抖动/限流时自动重试。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://hongguoduanju.com/",
        "Accept": "application/json, text/plain, */*",
    })
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", "ignore")
            # 截取到最后一个 } 之前的完整 JSON（应对尾部追加数据）
            end = raw.rfind("}")
            if end < 0:
                raise RuntimeError("红果接口返回内容不是 JSON")
            try:
                return json.loads(raw[:end + 1])
            except json.JSONDecodeError:
                start = raw.find("{")
                return json.loads(raw[start:end + 1])
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"请求红果接口失败（重试 {retries} 次）: {last_err}")


def _year_from_ts(ts) -> Optional[str]:
    try:
        return time.strftime("%Y", time.localtime(int(ts)))
    except Exception:
        return None


def search(keyword: str, limit: int = 20) -> List[Dict]:
    """
    搜索红果短剧。

    :param keyword: 剧名关键词
    :param limit: 最多返回条数
    :return: 统一结构的字典列表
    """
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    if len(keyword) > 30:
        keyword = keyword[:30]

    url = API_BASE + "?query=" + urllib.parse.quote(keyword)
    data = _http_get_json(url)
    items = data.get("searchList") or []

    results: List[Dict] = []
    for it in items:
        vd = it.get("video_data") or {}
        series_id = str(vd.get("series_id") or it.get("keyword") or "")
        title = vd.get("series_title") or it.get("name") or ""
        results.append({
            "series_id": series_id,
            "title": title,
            "poster": vd.get("series_cover") or "",
            "overview": vd.get("series_intro") or "",
            "episode_count": vd.get("episode_cnt") or 0,
            "episode_text": vd.get("episode_right_text") or "",
            "rating": vd.get("rating"),
            "year": _year_from_ts(vd.get("create_time")),
            "categories": [c.get("name") for c in (vd.get("category_list") or []) if c.get("name")],
            "favorite_text": vd.get("favorite_text") or "",
            "like_text": vd.get("like_text") or "",
            "hot_text": (vd.get("hot_score_data") or {}).get("text") or "",
        })
        if len(results) >= limit:
            break
    return results


def get_detail(series_id: str) -> Optional[Dict]:
    """
    按 series_id 取详情。搜索结果已含核心字段，此方法作为补充：
    详情页 SSR 数据与搜索接口一致时直接返回 None 让调用方用搜索结果即可。
    """
    return None


if __name__ == "__main__":
    import sys
    kw = sys.argv[1] if len(sys.argv) > 1 else "重生"
    rs = search(kw)
    print(f"找到 {len(rs)} 条")
    for r in rs[:5]:
        print(f"- {r['title']} | {r['episode_text']} | {r['year']} | {r['rating']}")
        print(f"  {r['poster']}")
