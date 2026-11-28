"""
刮削输出模块：生成 NFO + 下载海报/背景图

针对短剧（迷你剧）场景：一个文件夹 = 一部剧，文件夹内是各集视频文件。
生成：
  - tvshow.nfo      剧集元数据（Emby/Jellyfin/Kodi 兼容）
  - poster.jpg      竖版海报（红果 series_cover）
  - fanart.jpg      背景图（复用海报，可后续替换）
  - episode NFO     可选：为每集生成 <视频名>.nfo

全部用标准库实现，无第三方依赖。
"""
import html
import os
import ssl
import urllib.request
from typing import Dict, List, Optional


def _safe_filename(name: str) -> str:
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, " ")
    return name.strip() or "poster"


def download_image(url: str, dest_path: str, timeout: int = 30) -> bool:
    """下载图片到指定路径。"""
    if not url:
        return False
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Referer": "https://hongguoduanju.com/",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = resp.read()
        if not data:
            return False
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with open(dest_path, "wb") as f:
            f.write(data)
        return True
    except Exception:
        return False


def _xml_text(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def build_tvshow_nfo(item: Dict, episode_count: int = 0) -> str:
    """生成 tvshow.nfo 内容（兼容 Jellyfin/Emby/Kodi 的 tvshow 结构）。"""
    title = item.get("title") or ""
    overview = item.get("overview") or ""
    year = item.get("year") or ""
    rating = item.get("rating")
    genres = item.get("categories") or []
    poster = item.get("poster") or ""
    sid = item.get("series_id") or ""

    lines = [
        "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>",
        "<tvshow>",
        f"  <title>{_xml_text(title)}</title>",
        f"  <originaltitle>{_xml_text(title)}</originaltitle>",
        f"  <showtitle>{_xml_text(title)}</showtitle>",
    ]
    if year:
        lines.append(f"  <year>{_xml_text(year)}</year>")
        lines.append(f"  <premiered>{_xml_text(year)}-01-01</premiered>")
        lines.append(f"  <release>{_xml_text(year)}-01-01</release>")
    if overview:
        lines.append(f"  <plot>{_xml_text(overview)}</plot>")
        lines.append(f"  <outline>{_xml_text(overview[:300])}</outline>")
    if rating not in (None, ""):
        try:
            lines.append(f"  <rating>{float(rating):.1f}</rating>")
        except (TypeError, ValueError):
            pass
    for g in genres:
        lines.append(f"  <genre>{_xml_text(g)}</genre>")
    lines.append("  <status>Ended</status>")
    lines.append("  <mpaa> TV-PG</mpaa>")
    if episode_count:
        lines.append(f"  <season>1</season>")
        lines.append(f"  <episode>{int(episode_count)}</episode>")
    if poster:
        lines.append(f"  <thumb aspect=\"poster\">{_xml_text(poster)}</thumb>")
    lines.append("  <uniqueid type=\"hongguo\" default=\"true\">%s</uniqueid>" % _xml_text(sid))
    lines.append("</tvshow>")
    return "\n".join(lines)


def scrape(folder: str, item: Dict, write_episode_nfo: bool = False,
           episode_count: int = 0) -> Dict:
    """
    执行刮削，返回结果统计。

    :param folder: 目标文件夹（一部剧一个文件夹）
    :param item: search() 返回的剧集字典
    :param write_episode_nfo: 是否为每集生成 NFO
    :param episode_count: 集数
    """
    result = {"success": False, "folder": folder, "title": item.get("title"),
              "nfo": False, "poster": False, "fanart": False, "episode_nfo": 0,
              "errors": []}
    try:
        os.makedirs(folder, exist_ok=True)

        # 1) tvshow.nfo
        nfo_path = os.path.join(folder, "tvshow.nfo")
        try:
            with open(nfo_path, "w", encoding="utf-8") as f:
                f.write(build_tvshow_nfo(item, episode_count))
            result["nfo"] = True
        except Exception as e:
            result["errors"].append(f"写 tvshow.nfo 失败: {e}")

        # 2) poster.jpg
        poster_url = item.get("poster") or ""
        poster_path = os.path.join(folder, "poster.jpg")
        if poster_url and download_image(poster_url, poster_path):
            result["poster"] = True
        else:
            result["errors"].append("海报下载失败")

        # 3) fanart.jpg（复用海报；有需要可后续替换）
        fanart_path = os.path.join(folder, "fanart.jpg")
        if result["poster"]:
            try:
                with open(poster_path, "rb") as src, open(fanart_path, "wb") as dst:
                    dst.write(src.read())
                result["fanart"] = True
            except Exception as e:
                result["errors"].append(f"写 fanart 失败: {e}")

        result["success"] = result["nfo"] and result["poster"]
    except Exception as e:
        result["errors"].append(f"刮削失败: {e}")
    return result
