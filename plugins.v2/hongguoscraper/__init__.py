"""
红果短剧刮削器 (HongguoScraper)

MoviePilot V2 插件。交互流程：
  1. 在插件设置里填写「搜索关键词」和「目标文件夹」（也可用 API 动态选择）
  2. 打开插件详情页 → 点击「搜索红果」→ 展示候选短剧（标题/海报/集数/年份）
  3. 点选某个候选 → 确认刮削 → 在目标文件夹生成 tvshow.nfo + poster.jpg + fanart.jpg

数据源：红果官网公开搜索接口（见 hongguo.py）。
"""
from typing import List, Dict, Any, Tuple
from pathlib import Path
import os

from app.log import logger
from app.plugins import _PluginBase

from . import hongguo
from . import scraper as hg_scraper


class HongguoScraper(_PluginBase):
    # ===== 插件元信息 =====
    plugin_name = "红果短剧刮削器"
    plugin_desc = "搜索红果短剧，选剧确认后生成 NFO 并下载海报，一站式短剧刮削"
    plugin_icon = "https://raw.githubusercontent.com/7tnv8n8nb7-beep/moviepilot-hongguoscraper/main/icons/HongguoScraper.png"
    plugin_version = "1.0.2"
    plugin_author = "WorkBuddy"
    author_url = "https://github.com/7tnv8n8nb7-beep/moviepilot-hongguoscraper"
    plugin_config_prefix = "hongguoscraper_"
    plugin_order = 90
    auth_level = 1

    # ===== 配置字段 =====
    _enabled = False
    _keyword = ""          # 当前搜索关键词
    _folder = ""           # 目标文件夹
    _selected: Dict = {}   # 当前选中的剧
    _results: List[Dict] = []  # 当前搜索结果（仅内存，重启后需重新搜索）
    _last_message = ""

    def init_plugin(self, config: dict = None):
        if config:
            self._enabled = bool(config.get("enabled"))
            self._keyword = config.get("keyword") or ""
            self._folder = config.get("folder") or ""
            self._last_message = config.get("last_message") or ""
        logger.info(f"红果短剧刮削器 使能={self._enabled} folder={self._folder}")

    def get_state(self) -> bool:
        return self._enabled

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """插件设置表单：填关键词和目标文件夹。"""
        form = [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {"model": "enabled", "label": "启用插件"},
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "folder",
                                        "label": "目标文件夹",
                                        "hint": "一部短剧一个文件夹，NFO 和海报写进这里",
                                        "persistent-hint": True,
                                        "placeholder": "/media/短剧/重生高三",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "keyword",
                                        "label": "搜索关键词",
                                        "hint": "详情页点「搜索红果」时使用",
                                        "persistent-hint": True,
                                        "placeholder": "重生、闪婚、末世",
                                    },
                                }],
                            },
                        ],
                    }
                ],
            }
        ]
        conf = {
            "enabled": self._enabled,
            "folder": self._folder,
            "keyword": self._keyword,
            "last_message": self._last_message,
        }
        return form, conf

    def update_config(self, config: dict, plugin_id: str = None) -> bool:
        """保存配置：先持久化，再刷新内存状态。"""
        result = super().update_config(config, plugin_id)
        self._enabled = bool(config.get("enabled"))
        self._folder = config.get("folder") or ""
        self._keyword = config.get("keyword") or ""
        self._last_message = config.get("last_message") or ""
        return result

    # ===== 后端 API =====
    def get_api(self) -> List[Dict[str, Any]]:
        # path 为相对路径，MP 会自动注册为 /api/v1/plugin/HongguoScraper/<path>
        # auth="bear"：详情页按钮点击时前端带的是登录 JWT，必须声明 bear 鉴权，
        # 否则 MP 默认用 apikey 鉴权，前端请求会 401（日志里看不到搜索、也没有结果）。
        return [
            {"path": "/search", "endpoint": self.api_search, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "搜索红果短剧"},
            {"path": "/select", "endpoint": self.api_select, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "选择一部剧"},
            {"path": "/scrape", "endpoint": self.api_scrape, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "确认刮削到文件夹"},
            {"path": "/folders", "endpoint": self.api_folders, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "浏览服务器文件夹"},
            {"path": "/reset", "endpoint": self.api_reset, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "重置选择"},
        ]

    def _persist(self):
        """把当前状态写回配置，保证页面刷新后仍在。"""
        conf = self.get_config() or {}
        conf.update({
            "enabled": self._enabled,
            "folder": self._folder,
            "keyword": self._keyword,
            "last_message": self._last_message,
        })
        self.update_config(conf)

    def api_search(self, keyword: str = None, query: str = None) -> Dict:
        """搜索红果短剧，结果保存在插件状态中。"""
        kw = (keyword or query or self._keyword or "").strip()
        if not kw:
            return {"success": False, "message": "请先填写搜索关键词"}
        self._keyword = kw
        try:
            results = hongguo.search(kw, limit=20)
        except Exception as e:
            self._last_message = f"搜索失败：{e}"
            self._persist()
            return {"success": False, "message": self._last_message}
        self._results = results
        self._selected = {}
        self._last_message = f"搜索「{kw}」找到 {len(results)} 部短剧"
        self._persist()
        return {"success": True, "count": len(results), "message": self._last_message}

    def api_select(self, series_id: str = None) -> Dict:
        """按 series_id 从当前结果里选中一部剧。"""
        sid = str(series_id or "")
        if not sid:
            return {"success": False, "message": "缺少 series_id"}
        found = next((r for r in self._results if r.get("series_id") == sid), None)
        if not found:
            return {"success": False, "message": "未找到该剧，请重新搜索"}
        self._selected = found
        self._last_message = f"已选择：{found.get('title')}（{found.get('episode_text')}）"
        self._persist()
        return {"success": True, "message": self._last_message, "item": found}

    def api_scrape(self, folder: str = None) -> Dict:
        """把选中的剧刮削到目标文件夹。"""
        if not self._selected:
            return {"success": False, "message": "请先在搜索结果中选择一部剧"}
        target = (folder or self._folder or "").strip()
        if not target:
            return {"success": False, "message": "请先填写目标文件夹"}
        self._folder = target
        try:
            res = hg_scraper.scrape(
                target, self._selected,
                episode_count=self._selected.get("episode_count", 0),
            )
        except Exception as e:
            self._last_message = f"刮削失败：{e}"
            self._persist()
            return {"success": False, "message": self._last_message}
        if res.get("success"):
            self._last_message = (
                f"刮削完成：{self._selected.get('title')} → {target} "
                f"(NFO {'✓' if res['nfo'] else '✗'}, 海报 {'✓' if res['poster'] else '✗'})"
            )
        else:
            self._last_message = "刮削未完全成功：" + "；".join(res.get("errors") or [])
        self._persist()
        return {"success": res.get("success"), "message": self._last_message, "detail": res}

    def api_folders(self, path: str = None) -> Dict:
        """浏览服务器目录，供前端选择文件夹。"""
        p = (path or self._folder or "/").strip() or "/"
        try:
            p = os.path.expanduser(p)
            if not os.path.isdir(p):
                parent = os.path.dirname(p)
                if os.path.isdir(parent):
                    p = parent
                else:
                    return {"success": False, "message": "目录不存在", "path": p}
            dirs = []
            for name in sorted(os.listdir(p)):
                full = os.path.join(p, name)
                if os.path.isdir(full) and not name.startswith("."):
                    dirs.append({"name": name, "path": full})
            return {"success": True, "path": p, "parent": os.path.dirname(p), "dirs": dirs}
        except Exception as e:
            return {"success": False, "message": str(e), "path": p}

    def api_reset(self) -> Dict:
        self._results = []
        self._selected = {}
        self._last_message = ""
        self._persist()
        return {"success": True, "message": "已重置"}

    # ===== 详情页（vuetify JSON）=====
    def get_page(self) -> List[dict]:
        """生成交互页面：搜索框 → 结果列表 → 选择 → 确认刮削。"""
        C = "color='primary'"
        page: List[dict] = []

        import urllib.parse
        page.append({"component": "h2", "text": "红果短剧刮削器",
                     "props": {"class": "mb-2"}})
        page.append({"component": "div", "text": self._last_message or "搜索红果短剧 → 选剧 → 确认刮削",
                     "props": {"class": "mb-3 text-caption"}})

        # 当前关键词 + 重新搜索（关键词在插件设置里修改）
        page.append({
            "component": "div",
            "text": f"当前关键词：{self._keyword or '（未设置）'}",
            "props": {"class": "mb-2 text-caption"},
        })
        page.append({
            "component": "VBtn",
            "text": "搜索红果",
            "props": {"color": "primary", "class": "mb-3", "prepend-icon": "mdi-magnify",
                      "disabled": not bool(self._keyword)},
            "events": {"click": {"api": f"plugin/HongguoScraper/search?keyword={urllib.parse.quote(self._keyword or '')}",
                                 "method": "post"}},
        })

        # 热门关键词快捷搜索
        hot_words = ["重生", "闪婚", "逆袭", "末世", "穿越", "总裁", "复仇", "修仙"]
        page.append({"component": "div", "text": "快捷搜索：",
                     "props": {"class": "mb-1 text-caption"}})
        chips = []
        for w in hot_words:
            chips.append({
                "component": "VChip",
                "text": w,
                "props": {"size": "small", "class": "mr-1 mb-1",
                          "color": "primary" if w == self._keyword else None,
                          "variant": "outlined"},
                "events": {"click": {"api": f"plugin/HongguoScraper/search?keyword={urllib.parse.quote(w)}",
                                     "method": "post"}},
            })
        page.append({"component": "div", "props": {"class": "mb-3"}, "content": chips})

        # 当前选中
        if self._selected:
            page.append({
                "component": "div",
                "props": {"class": "pa-3 mb-4 rounded", "style": "background:rgba(0,0,0,.06)"},
                "content": [
                    {"component": "strong", "text": f"已选：{self._selected.get('title')}"},
                    {"component": "div", "text": f"{self._selected.get('episode_text')} · "
                                                  f"{self._selected.get('year') or ''} · "
                                                  f"评分 {self._selected.get('rating') or '暂无'}",
                     "props": {"class": "text-caption"}},
                ],
            })

        # 搜索结果列表
        if self._results:
            page.append({"component": "div", "text": f"搜索结果（{len(self._results)}）：",
                         "props": {"class": "font-weight-medium mb-2"}})
            for item in self._results:
                sid = item.get("series_id")
                is_sel = self._selected and self._selected.get("series_id") == sid
                title = item.get("title") or ""
                meta = f"{item.get('episode_text')} · {item.get('year') or ''} · {item.get('hot_text') or ''}"
                page.append({
                    "component": "div",
                    "props": {
                        "class": "d-flex align-center pa-2 mb-1 rounded clickable",
                        "style": ("border:1px solid " + ("#C49A5C" if is_sel else "rgba(128,128,128,.25)") +
                                  ";cursor:pointer"),
                    },
                    "content": [
                        {"component": "img", "props": {
                            "src": item.get("poster") or "", "width": "40", "height": "56",
                            "style": "object-fit:cover;border-radius:4px;margin-right:12px"}},
                        {"component": "div", "content": [
                            {"component": "div", "text": ("★ " if is_sel else "") + title,
                             "props": {"class": "font-weight-medium"}},
                            {"component": "div", "text": meta, "props": {"class": "text-caption"}},
                        ]},
                    ],
                    "events": {"click": {"api": f"plugin/HongguoScraper/select?series_id={sid}",
                                         "method": "post"}},
                })

        # 目标文件夹 + 确认刮削
        page.append({"component": "div", "text": f"目标文件夹：{self._folder or '（请在设置中填写）'}",
                     "props": {"class": "mt-4 mb-2 text-caption"}})
        page.append({
            "component": "VBtn",
            "text": "确认刮削",
            "props": {"color": "success", "class": "mt-2", "prepend-icon": "mdi-check",
                      "disabled": not bool(self._selected)},
            "events": {"click": {"api": "plugin/HongguoScraper/scrape", "method": "post"}},
        })
        page.append({
            "component": "VBtn",
            "text": "重置",
            "props": {"class": "mt-2 ml-2", "variant": "text", "prepend-icon": "mdi-refresh"},
            "events": {"click": {"api": "plugin/HongguoScraper/reset", "method": "post"}},
        })
        return page

    def stop_service(self):
        pass
