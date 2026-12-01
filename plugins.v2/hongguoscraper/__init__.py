"""
红果短剧刮削器 (HongguoScraper)

MoviePilot V2 插件。两种使用方式：
  A. 单部刮削：设置关键词/文件夹 → 详情页搜索 → 选剧 → 确认刮削
  B. 批量刮削：选择父目录 → 自动扫描子文件夹名作为剧名 → 自动搜索匹配 → 批量刮削

数据源：红果官网公开搜索接口（见 hongguo.py）。
"""
from typing import List, Dict, Any, Tuple
from pathlib import Path
import os
import re
import time
import threading
import urllib.parse

from app.log import logger
from app.plugins import _PluginBase

from . import hongguo
from . import scraper as hg_scraper
from . import batch as hg_batch
from . import dm_fetch as hg_dm

# ===== 批量任务运行状态（模块级，避免实例重建丢失）=====
_batch_lock = threading.Lock()
_batch_state: Dict[str, Any] = {
    "running": False,
    "total": 0, "done": 0, "success": 0, "failed": 0, "skipped": 0,
    "items": [], "started": "", "finished": "", "root": "",
}
_batch_stop = threading.Event()
_batch_thread: Any = None

# ===== 弹幕下载任务状态（模块级）=====
_dm_lock = threading.Lock()
_dm_state: Dict[str, Any] = {
    "running": False, "total": 0, "done": 0, "files": 0, "danmaku": 0,
    "items": [], "started": "", "finished": "", "title": "", "folder": "",
}
_dm_stop = threading.Event()
_dm_thread: Any = None


class HongguoScraper(_PluginBase):
    # ===== 插件元信息 =====
    plugin_name = "红果短剧刮削器"
    plugin_desc = "搜索红果短剧刮削 NFO/海报；按目录批量刮削；弹幕下载可合并为 S01E01 单集 ASS"
    plugin_icon = "https://raw.githubusercontent.com/7tnv8n8nb7-beep/moviepilot-hongguoscraper/main/icons/HongguoScraper.png"
    plugin_version = "1.3.0"
    plugin_author = "WorkBuddy"
    author_url = "https://github.com/7tnv8n8nb7-beep/moviepilot-hongguoscraper"
    plugin_config_prefix = "hongguoscraper_"
    plugin_order = 90
    auth_level = 1

    # ===== 配置字段 =====
    _enabled = False
    _keyword = ""          # 当前搜索关键词
    _folder = ""           # 单部刮削目标文件夹
    _selected: Dict = {}   # 当前选中的剧
    _results: List[Dict] = []  # 当前搜索结果
    _last_message = ""

    # 批量配置
    _batch_root = ""       # 批量根目录
    _batch_max = 30        # 最多处理多少个目录
    _batch_threshold = 0.5  # 匹配相似度阈值
    _batch_skip_existing = True  # 跳过已有 tvshow.nfo 的目录
    _batch_delay = 0.5     # 每个目录之间的延时（秒），避免请求过快

    # 弹幕配置
    _dm_folder = ""        # 弹幕下载目标文件夹
    _dm_max_items = 1000   # 每集最多抓多少条弹幕
    _dm_duration = 5.0     # 单条弹幕展示时长（秒）
    _dm_merge = True       # 合并全季弹幕为一个 S01E01 字幕
    _dm_keep_episodes = False  # 合并时是否同时保留每集字幕
    _dm_scale = 1.0        # 合并时间轴时长倍率（微调用）
    _dm_selected: Dict = {}  # 弹幕选中的剧

    # ===== 生命周期 =====
    def init_plugin(self, config: dict = None):
        if config:
            self._enabled = bool(config.get("enabled"))
            self._keyword = config.get("keyword") or ""
            self._folder = config.get("folder") or ""
            self._last_message = config.get("last_message") or ""
            self._batch_root = config.get("batch_root") or ""
            self._batch_skip_existing = bool(config.get("batch_skip_existing", True))
            try:
                self._batch_max = max(1, int(config.get("batch_max") or 30))
            except (TypeError, ValueError):
                self._batch_max = 30
            try:
                self._batch_threshold = float(config.get("batch_threshold") or 0.5)
            except (TypeError, ValueError):
                self._batch_threshold = 0.5
            try:
                self._batch_delay = float(config.get("batch_delay", 0.5))
            except (TypeError, ValueError):
                self._batch_delay = 0.5
            self._dm_folder = config.get("dm_folder") or ""
            try:
                self._dm_max_items = max(1, int(config.get("dm_max_items") or 1000))
            except (TypeError, ValueError):
                self._dm_max_items = 1000
            try:
                self._dm_duration = float(config.get("dm_duration") or 5.0)
            except (TypeError, ValueError):
                self._dm_duration = 5.0
            self._dm_merge = bool(config.get("dm_merge", True))
            self._dm_keep_episodes = bool(config.get("dm_keep_episodes", False))
            try:
                self._dm_scale = float(config.get("dm_scale") or 1.0)
            except (TypeError, ValueError):
                self._dm_scale = 1.0
            if self._dm_scale <= 0:
                self._dm_scale = 1.0
        logger.info(f"红果短剧刮削器 使能={self._enabled} folder={self._folder} batch_root={self._batch_root}")

    def get_state(self) -> bool:
        return self._enabled

    def stop_service(self):
        _batch_stop.set()
        _dm_stop.set()

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """插件设置表单。"""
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
                                        "label": "单部刮削 - 目标文件夹",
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
                                        "label": "单部刮削 - 搜索关键词",
                                        "hint": "详情页点「搜索红果」时使用",
                                        "persistent-hint": True,
                                        "placeholder": "重生、闪婚、末世",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "batch_root",
                                        "label": "批量刮削 - 父目录",
                                        "hint": "该目录下每个子文件夹名会被当作短剧名自动搜索刮削；也可在详情页点选",
                                        "persistent-hint": True,
                                        "placeholder": "/media/短剧",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "batch_max",
                                        "label": "批量处理上限",
                                        "hint": "一次最多处理多少个子文件夹",
                                        "persistent-hint": True,
                                        "type": "number",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "batch_threshold",
                                        "label": "匹配阈值",
                                        "hint": "0.3 宽松 / 0.5 适中 / 0.7 严格",
                                        "persistent-hint": True,
                                        "type": "number",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {
                                        "model": "batch_skip_existing",
                                        "label": "跳过已有 tvshow.nfo 的目录",
                                        "hint": "避免重复刮削；关掉则会覆盖重写",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "dm_folder",
                                        "label": "弹幕 - 下载目标文件夹",
                                        "hint": "整剧弹幕 ASS 文件写到这里；文件名与集数对应",
                                        "persistent-hint": True,
                                        "placeholder": "/media/短剧/重生高三",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "dm_max_items",
                                        "label": "弹幕 - 每集上限",
                                        "hint": "每集最多抓多少条，默认 1000",
                                        "persistent-hint": True,
                                        "type": "number",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "dm_duration",
                                        "label": "弹幕 - 显示时长(秒)",
                                        "hint": "单条弹幕在屏幕上停留的秒数",
                                        "persistent-hint": True,
                                        "type": "number",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {
                                        "model": "dm_merge",
                                        "label": "合并全季弹幕为单集字幕（S01E01）",
                                        "hint": "适合一部短剧只有 S01E01 一个视频、里面含全部集数的情况；按每集时长顺延时间轴，输出一个 ASS",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "dm_scale",
                                        "label": "合并 - 时长倍率",
                                        "hint": "合并视频与红果时长不一致时微调，如 1.02；默认 1.0",
                                        "persistent-hint": True,
                                        "type": "number",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 6},
                                "content": [{
                                    "component": "VSwitch",
                                    "props": {
                                        "model": "dm_keep_episodes",
                                        "label": "合并时保留每集 ASS",
                                        "hint": "调试用，默认关闭",
                                        "persistent-hint": True,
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
            "batch_root": self._batch_root,
            "batch_max": self._batch_max,
            "batch_threshold": self._batch_threshold,
            "batch_skip_existing": self._batch_skip_existing,
            "batch_delay": self._batch_delay,
            "dm_folder": self._dm_folder,
            "dm_max_items": self._dm_max_items,
            "dm_duration": self._dm_duration,
            "dm_merge": self._dm_merge,
            "dm_scale": self._dm_scale,
            "dm_keep_episodes": self._dm_keep_episodes,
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
        self._batch_root = config.get("batch_root") or ""
        self._batch_skip_existing = bool(config.get("batch_skip_existing", True))
        try:
            self._batch_max = max(1, int(config.get("batch_max") or 30))
        except (TypeError, ValueError):
            self._batch_max = 30
        try:
            self._batch_threshold = float(config.get("batch_threshold") or 0.5)
        except (TypeError, ValueError):
            self._batch_threshold = 0.5
        self._dm_folder = config.get("dm_folder") or ""
        try:
            self._dm_max_items = max(1, int(config.get("dm_max_items") or 1000))
        except (TypeError, ValueError):
            self._dm_max_items = 1000
        try:
            self._dm_duration = float(config.get("dm_duration") or 5.0)
        except (TypeError, ValueError):
            self._dm_duration = 5.0
        self._dm_merge = bool(config.get("dm_merge", True))
        self._dm_keep_episodes = bool(config.get("dm_keep_episodes", False))
        try:
            self._dm_scale = float(config.get("dm_scale") or 1.0)
        except (TypeError, ValueError):
            self._dm_scale = 1.0
        if self._dm_scale <= 0:
            self._dm_scale = 1.0
        return result

    # ===== 后端 API =====
    def get_api(self) -> List[Dict[str, Any]]:
        # auth="bear"：详情页按钮点击时前端带的是登录 JWT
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
            {"path": "/batch_setroot", "endpoint": self.api_batch_setroot, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "设置批量根目录"},
            {"path": "/batch_run", "endpoint": self.api_batch_run, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "启动批量刮削"},
            {"path": "/batch_status", "endpoint": self.api_batch_status, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "查询批量进度"},
            {"path": "/batch_stop", "endpoint": self.api_batch_stop, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "停止批量刮削"},
            {"path": "/dm_setfolder", "endpoint": self.api_dm_setfolder, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "设置弹幕下载目录"},
            {"path": "/dm_select", "endpoint": self.api_dm_select, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "选择弹幕下载剧目"},
            {"path": "/dm_download", "endpoint": self.api_dm_download, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "下载整剧弹幕"},
            {"path": "/dm_status", "endpoint": self.api_dm_status, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "查询弹幕下载进度"},
            {"path": "/dm_stop", "endpoint": self.api_dm_stop, "methods": ["POST", "GET"],
             "auth": "bear", "summary": "停止弹幕下载"},
        ]

    def _persist(self):
        """把当前状态写回配置。"""
        conf = self.get_config() or {}
        conf.update({
            "enabled": self._enabled,
            "folder": self._folder,
            "keyword": self._keyword,
            "batch_root": self._batch_root,
            "batch_max": self._batch_max,
            "batch_threshold": self._batch_threshold,
            "batch_skip_existing": self._batch_skip_existing,
            "batch_delay": self._batch_delay,
            "dm_folder": self._dm_folder,
            "dm_max_items": self._dm_max_items,
            "dm_duration": self._dm_duration,
            "dm_merge": self._dm_merge,
            "dm_scale": self._dm_scale,
            "dm_keep_episodes": self._dm_keep_episodes,
            "last_message": self._last_message,
        })
        self.update_config(conf)

    # ---------- 单部刮削 ----------
    def api_search(self, keyword: str = None, query: str = None) -> Dict:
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

    def api_reset(self) -> Dict:
        self._results = []
        self._selected = {}
        self._last_message = ""
        self._persist()
        return {"success": True, "message": "已重置"}

    def api_folders(self, path: str = None) -> Dict:
        """浏览服务器目录。"""
        p = (path or self._folder or self._batch_root or "/").strip() or "/"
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

    # ---------- 批量刮削 ----------
    def api_batch_setroot(self, path: str = None) -> Dict:
        """设置批量根目录；path 为空表示回退到上级目录。"""
        p = (path or "").strip()
        if not p:
            p = os.path.dirname(self._batch_root or "")
        p = os.path.expanduser(p)
        if not p or not os.path.isdir(p):
            return {"success": False, "message": f"目录不存在：{p or '(空)'}"}
        self._batch_root = p
        self._last_message = f"批量根目录：{p}"
        self._persist()
        return {"success": True, "message": self._last_message, "path": p}

    def api_batch_run(self) -> Dict:
        """启动后台批量刮削任务。"""
        root = (self._batch_root or "").strip()
        if not root or not os.path.isdir(root):
            return {"success": False, "message": "请先在设置或详情页选择批量根目录"}
        with _batch_lock:
            if _batch_state.get("running"):
                return {"success": False, "message": "批量任务正在进行中"}
            dirs = hg_batch.scan_subdirs(root, self._batch_max)
            if not dirs:
                return {"success": False, "message": "该目录下没有可处理的子文件夹"}
            _batch_stop.clear()
            _batch_state.update({
                "running": True, "total": len(dirs), "done": 0,
                "success": 0, "failed": 0, "skipped": 0,
                "items": [], "started": time.strftime("%H:%M:%S"),
                "finished": "", "root": root,
            })
        self._last_message = f"批量刮削已启动：{len(dirs)} 个目录"
        self._persist()
        t = threading.Thread(target=self._batch_worker,
                             args=(root, dirs, self._batch_threshold,
                                   self._batch_skip_existing, self._batch_delay),
                             daemon=True)
        t.start()
        return {"success": True, "message": self._last_message, "total": len(dirs)}

    def _batch_worker(self, root: str, dirs: List[Dict], threshold: float,
                      skip_existing: bool, delay: float):
        """后台逐目录搜索+匹配+刮削。"""
        logger.info(f"红果批量刮削开始：{root}，共 {len(dirs)} 个目录")
        for d in dirs:
            if _batch_stop.is_set():
                break
            name = d.get("name") or ""
            folder = d.get("path") or ""
            status, matched, score, detail = "失败", "", 0.0, ""
            try:
                nfo_path = os.path.join(folder, "tvshow.nfo")
                if skip_existing and os.path.exists(nfo_path):
                    status, detail = "跳过", "已有 tvshow.nfo"
                else:
                    keywords = hg_batch.keyword_candidates(name)
                    if not keywords:
                        status, detail = "失败", "文件夹名无法提取剧名"
                    else:
                        # 依次尝试多个关键词，汇总所有候选后取全局最高分
                        all_results: Dict[str, Dict] = {}
                        total_found = 0
                        last_err = None
                        for kw in keywords:
                            try:
                                rs = hongguo.search(kw, limit=20)
                                total_found += len(rs)
                                for r in rs:
                                    sid = r.get("series_id") or r.get("title")
                                    if sid:
                                        all_results[str(sid)] = r
                            except Exception as e:
                                last_err = str(e)[:120]
                            if _batch_stop.is_set():
                                break
                        best = hg_batch.pick_best(name, list(all_results.values()), threshold)
                        if not best:
                            status = "未匹配"
                            detail = (f"搜索 {len(keywords)} 个词，共 {total_found} 条候选，"
                                      f"最高分低于阈值 {threshold}")
                            if last_err:
                                detail += f"；末次错误：{last_err}"
                        else:
                            item, score = best
                            matched = item.get("title") or ""
                            res = hg_scraper.scrape(
                                folder, item,
                                episode_count=item.get("episode_count", 0),
                            )
                            if res.get("success"):
                                status = "成功"
                                detail = f"写入 NFO+海报，匹配度 {score:.0%}"
                            else:
                                status = "失败"
                                detail = "；".join(res.get("errors") or []) or "刮削未成功"
            except Exception as e:
                status, detail = "失败", str(e)[:200]

            with _batch_lock:
                _batch_state["items"].append({
                    "name": name, "folder": folder, "status": status,
                    "matched": matched, "score": round(score, 2), "detail": detail,
                })
                _batch_state["done"] += 1
                if status == "成功":
                    _batch_state["success"] += 1
                elif status == "跳过":
                    _batch_state["skipped"] += 1
                else:
                    _batch_state["failed"] += 1
            if delay and delay > 0:
                _batch_stop.wait(delay)

        with _batch_lock:
            _batch_state["running"] = False
            _batch_state["finished"] = time.strftime("%H:%M:%S")
            summary = (f"批量刮削完成：成功 {_batch_state['success']} / "
                       f"共 {_batch_state['total']}，跳过 {_batch_state['skipped']}，"
                       f"失败 {_batch_state['failed']}")
        self._last_message = summary
        self._persist()
        logger.info(summary)

    def api_batch_status(self) -> Dict:
        with _batch_lock:
            return {"success": True, **dict(_batch_state)}

    def api_batch_stop(self) -> Dict:
        with _batch_lock:
            running = _batch_state.get("running")
        if running:
            _batch_stop.set()
            return {"success": True, "message": "已发出停止指令，将在当前目录处理完后停止"}
        return {"success": False, "message": "当前没有运行中的批量任务"}

    # ---------- 弹幕下载 ----------
    def api_dm_setfolder(self, path: str = None) -> Dict:
        """设置弹幕下载目录；path 为空表示回退到上级。"""
        p = (path or "").strip()
        if not p:
            p = os.path.dirname(self._dm_folder or "") or "/"
        p = os.path.expanduser(p)
        if not p or not os.path.isdir(p):
            return {"success": False, "message": f"目录不存在：{p or '(空)'}"}
        self._dm_folder = p
        self._last_message = f"弹幕下载目录：{p}"
        self._persist()
        return {"success": True, "message": self._last_message, "path": p}

    def api_dm_select(self, series_id: str = None, title: str = None) -> Dict:
        """选一部剧作为弹幕下载目标（可复用搜索结果，或按 ID 直接指定）。"""
        sid = str(series_id or "").strip()
        found = next((r for r in self._results if r.get("series_id") == sid), None)
        if found:
            self._dm_selected = dict(found)
        elif re.match(r"^\d{6,30}$", sid):
            self._dm_selected = {"series_id": sid, "title": (title or "").strip() or sid}
        else:
            return {"success": False, "message": "请先搜索并选择一部剧，或提供有效的 series_id"}
        self._last_message = f"弹幕目标：{self._dm_selected.get('title')}"
        self._persist()
        return {"success": True, "message": self._last_message, "item": self._dm_selected}

    def api_dm_download(self, folder: str = None, max_episodes: int = 0) -> Dict:
        """启动整剧弹幕下载（后台线程）。"""
        target = (folder or self._dm_folder or "").strip()
        sel = self._dm_selected or {}
        sid = str(sel.get("series_id") or "")
        if not re.match(r"^\d{6,30}$", sid):
            return {"success": False, "message": "请先在弹幕区搜索并选择一部剧"}
        if not target:
            return {"success": False, "message": "请先设置弹幕下载目录"}
        with _dm_lock:
            if _dm_state.get("running"):
                return {"success": False, "message": "弹幕下载正在进行中"}
            _dm_stop.clear()
            _dm_state.update({
                "running": True, "total": 0, "done": 0, "files": 0, "danmaku": 0,
                "items": [], "started": time.strftime("%H:%M:%S"), "finished": "",
                "title": sel.get("title") or sid, "folder": target,
                "merged": False, "merged_file": "", "merged_count": 0,
                "duration": 0.0,
            })
        self._dm_folder = target
        self._last_message = f"弹幕下载已启动：{sel.get('title') or sid} → {target}"
        self._persist()

        def progress(done, total, idx, ok, msg):
            with _dm_lock:
                _dm_state["done"] = done
                _dm_state["total"] = total
                _dm_state["items"].append({"index": idx, "ok": ok, "msg": msg})

        def worker():
            try:
                res = hg_dm.download_series_danmaku(
                    sid, target, sel.get("title") or "",
                    max_episodes=max(0, int(max_episodes or 0)),
                    max_items=self._dm_max_items,
                    progress=progress,
                    should_stop=_dm_stop.is_set,
                    merge=self._dm_merge,
                    keep_episode_files=self._dm_keep_episodes,
                    duration_scale=self._dm_scale,
                    default_duration=self._dm_duration,
                )
                with _dm_lock:
                    _dm_state["files"] = res.get("files", 0)
                    _dm_state["danmaku"] = res.get("danmaku_count", 0)
                    _dm_state["merged"] = res.get("merged", False)
                    _dm_state["merged_file"] = res.get("merged_file", "")
                    _dm_state["merged_count"] = res.get("merged_count", 0)
                    _dm_state["duration"] = res.get("total_duration", 0.0)
                    _dm_state["running"] = False
                    _dm_state["finished"] = time.strftime("%H:%M:%S")
                    if res.get("merged"):
                        summary = (f"弹幕完成：已合并 {res.get('merged_count', 0)} 条 / "
                                   f"{res.get('total_duration', 0) / 60:.1f} 分钟 → "
                                   f"{res.get('merged_file', '')}")
                    else:
                        summary = (f"弹幕完成：{res.get('files', 0)} 集，"
                                   f"共 {res.get('danmaku_count', 0)} 条 → {target}")
                self._last_message = summary
            except Exception as e:
                with _dm_lock:
                    _dm_state["running"] = False
                    _dm_state["finished"] = time.strftime("%H:%M:%S")
                self._last_message = f"弹幕下载失败：{str(e)[:120]}"
            self._persist()
            logger.info(self._last_message)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        return {"success": True, "message": self._last_message}

    def api_dm_status(self) -> Dict:
        with _dm_lock:
            return {"success": True, **dict(_dm_state)}

    def api_dm_stop(self) -> Dict:
        with _dm_lock:
            running = _dm_state.get("running")
        if running:
            _dm_stop.set()
            return {"success": True, "message": "已发出停止指令，将在当前集处理后停止"}
        return {"success": False, "message": "当前没有运行中的弹幕任务"}

    # ===== 详情页（vuetify JSON）=====
    def get_page(self) -> List[dict]:
        page: List[dict] = []
        import urllib.parse as up

        page.append({"component": "h2", "text": "红果短剧刮削器",
                     "props": {"class": "mb-2"}})
        page.append({"component": "div", "text": self._last_message or "搜索红果短剧 → 选剧 → 确认刮削",
                     "props": {"class": "mb-3 text-caption"}})

        # ============ 批量自动刮削区 ============
        page.append({"component": "h3", "text": "批量自动刮削",
                     "props": {"class": "mt-2 mb-2"}})
        page.append({
            "component": "div",
            "text": "选择父目录 → 按每个子文件夹名自动搜索匹配并刮削（跳过已刮削的目录）",
            "props": {"class": "mb-2 text-caption"},
        })
        root = self._batch_root or ""
        page.append({"component": "div", "text": f"批量根目录：{root or '（未选择）'}",
                     "props": {"class": "mb-2 font-weight-medium"}})

        # 目录浏览：上一级 + 子目录 chips（点击即设为根目录）
        if root and os.path.isdir(root):
            parent = os.path.dirname(root)
            if parent and parent != root:
                page.append({
                    "component": "VBtn", "text": "← 上一级",
                    "props": {"size": "small", "variant": "text", "class": "mb-2",
                              "prepend-icon": "mdi-arrow-up"},
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/batch_setroot?path=" + up.quote(parent),
                        "method": "post"}},
                })
            try:
                subs = []
                for n in sorted(os.listdir(root)):
                    full = os.path.join(root, n)
                    if os.path.isdir(full) and not n.startswith("."):
                        subs.append({"name": n, "path": full})
            except Exception:
                subs = []
            if subs:
                page.append({"component": "div", "text": "点选子目录进入/作为根目录：",
                             "props": {"class": "mb-1 text-caption"}})
                chips = []
                for s in subs[:60]:
                    chips.append({
                        "component": "VChip",
                        "text": s["name"],
                        "props": {"size": "small", "class": "mr-1 mb-1", "variant": "outlined",
                                  "prepend-icon": "mdi-folder"},
                        "events": {"click": {
                            "api": "plugin/HongguoScraper/batch_setroot?path=" + up.quote(s["path"]),
                            "method": "post"}},
                    })
                page.append({"component": "div", "props": {"class": "mb-2"}, "content": chips})

        # 快捷设置常用根目录
        for preset in ["/media", "/media/短剧", "/mnt"]:
            if os.path.isdir(preset) and preset != root:
                page.append({
                    "component": "VChip", "text": "设为 " + preset,
                    "props": {"size": "small", "class": "mr-1 mb-1", "color": "primary",
                              "variant": "outlined"},
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/batch_setroot?path=" + up.quote(preset),
                        "method": "post"}},
                })

        # 状态
        with _batch_lock:
            st = dict(_batch_state)
            st_items = list(reversed(_batch_state["items"]))
        page.append({
            "component": "div",
            "text": (f"进度：{st['done']}/{st['total']} · 成功 {st['success']} · "
                     f"跳过 {st['skipped']} · 失败 {st['failed']} "
                     f"[{'运行中' if st['running'] else '已停止/完成'}]"),
            "props": {"class": "mb-2 text-caption"},
        })
        page.append({
            "component": "VBtn", "text": "扫描并批量刮削",
            "props": {"color": "primary", "class": "mr-2 mb-2",
                      "prepend-icon": "mdi-auto-fix",
                      "disabled": not bool(root and os.path.isdir(root)) or st["running"]},
            "events": {"click": {"api": "plugin/HongguoScraper/batch_run", "method": "post"}},
        })
        page.append({
            "component": "VBtn", "text": "刷新状态",
            "props": {"class": "mr-2 mb-2", "variant": "text",
                      "prepend-icon": "mdi-refresh"},
            "events": {"click": {"api": "plugin/HongguoScraper/batch_status", "method": "post"}},
        })
        if st["running"]:
            page.append({
                "component": "VBtn", "text": "停止",
                "props": {"color": "error", "class": "mb-2", "variant": "outlined",
                          "prepend-icon": "mdi-stop"},
                "events": {"click": {"api": "plugin/HongguoScraper/batch_stop", "method": "post"}},
            })

        # 结果明细
        if st_items:
            page.append({"component": "div", "text": "处理结果：",
                         "props": {"class": "font-weight-medium mb-1"}})
            color_map = {"成功": "green", "跳过": "grey", "未匹配": "orange", "失败": "red"}
            for r in st_items[:40]:
                label = f"[{r['status']}] {r['name']}"
                if r.get("matched"):
                    label += f" → {r['matched']} ({r.get('score', 0):.0%})"
                label += f" — {r.get('detail', '')}"
                page.append({
                    "component": "div", "text": label,
                    "props": {"class": "text-caption mb-1",
                              "style": f"color:{color_map.get(r['status'], 'inherit')}"},
                })

        page.append({"component": "VDivider", "props": {"class": "my-4"}})

        # ============ 单部刮削区 ============
        page.append({"component": "h3", "text": "单部刮削",
                     "props": {"class": "mb-2"}})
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
            "events": {"click": {
                "api": "plugin/HongguoScraper/search?keyword=" + up.quote(self._keyword or ""),
                "method": "post"}},
        })
        hot_words = ["重生", "闪婚", "逆袭", "末世", "穿越", "总裁", "复仇", "修仙"]
        page.append({"component": "div", "text": "快捷搜索：",
                     "props": {"class": "mb-1 text-caption"}})
        chips = []
        for w in hot_words:
            chips.append({
                "component": "VChip", "text": w,
                "props": {"size": "small", "class": "mr-1 mb-1",
                          "color": "primary" if w == self._keyword else None,
                          "variant": "outlined"},
                "events": {"click": {
                    "api": "plugin/HongguoScraper/search?keyword=" + up.quote(w),
                    "method": "post"}},
            })
        page.append({"component": "div", "props": {"class": "mb-3"}, "content": chips})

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
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/select?series_id=" + up.quote(str(sid or "")),
                        "method": "post"}},
                })

        page.append({"component": "div", "text": f"目标文件夹：{self._folder or '（请在设置中填写）'}",
                     "props": {"class": "mt-4 mb-2 text-caption"}})
        page.append({
            "component": "VBtn", "text": "确认刮削",
            "props": {"color": "success", "class": "mt-2", "prepend-icon": "mdi-check",
                      "disabled": not bool(self._selected)},
            "events": {"click": {"api": "plugin/HongguoScraper/scrape", "method": "post"}},
        })
        page.append({
            "component": "VBtn", "text": "重置",
            "props": {"class": "mt-2 ml-2", "variant": "text", "prepend-icon": "mdi-refresh"},
            "events": {"click": {"api": "plugin/HongguoScraper/reset", "method": "post"}},
        })

        # ============ 弹幕下载区 ============
        page.append({"component": "VDivider", "props": {"class": "my-4"}})
        page.append({"component": "h3", "text": "弹幕下载（ASS 字幕）",
                     "props": {"class": "mb-2"}})
        page.append({
            "component": "div",
            "text": ("搜索剧 → 点结果「弹幕」→ 下载。当前："
                     + ("合并模式：全季弹幕按每集时长顺延，输出 1 个 S01E01 字幕"
                        if self._dm_merge else "分集模式：每集一个 .ass")
                     + "（设置页可切换）"),
            "props": {"class": "mb-2 text-caption"},
        })
        dm_folder = self._dm_folder or ""
        with _dm_lock:
            dm_st = dict(_dm_state)
            dm_items = list(reversed(_dm_state["items"]))
        page.append({"component": "div",
                     "text": f"弹幕目录：{dm_folder or '（未选择）'}",
                     "props": {"class": "mb-2 font-weight-medium"}})

        # 弹幕目录导航
        if dm_folder and os.path.isdir(dm_folder):
            parent = os.path.dirname(dm_folder)
            if parent and parent != dm_folder:
                page.append({
                    "component": "VBtn", "text": "← 上一级",
                    "props": {"size": "small", "variant": "text", "class": "mb-2",
                              "prepend-icon": "mdi-arrow-up"},
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/dm_setfolder?path=" + up.quote(parent),
                        "method": "post"}},
                })
            try:
                dm_subs = [{"name": n, "path": os.path.join(dm_folder, n)}
                           for n in sorted(os.listdir(dm_folder))
                           if os.path.isdir(os.path.join(dm_folder, n)) and not n.startswith(".")]
            except Exception:
                dm_subs = []
            if dm_subs:
                chips = []
                for s in dm_subs[:60]:
                    chips.append({
                        "component": "VChip", "text": s["name"],
                        "props": {"size": "small", "class": "mr-1 mb-1", "variant": "outlined",
                                  "prepend-icon": "mdi-folder"},
                        "events": {"click": {
                            "api": "plugin/HongguoScraper/dm_setfolder?path=" + up.quote(s["path"]),
                            "method": "post"}},
                    })
                page.append({"component": "div", "props": {"class": "mb-2"}, "content": chips})
        for preset in ["/media", "/media/短剧", "/mnt"]:
            if os.path.isdir(preset) and preset != dm_folder:
                page.append({
                    "component": "VChip", "text": "设为 " + preset,
                    "props": {"size": "small", "class": "mr-1 mb-1", "color": "primary",
                              "variant": "outlined"},
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/dm_setfolder?path=" + up.quote(preset),
                        "method": "post"}},
                })

        # 已选弹幕剧
        dm_sel = self._dm_selected or {}
        if dm_sel:
            page.append({
                "component": "div",
                "props": {"class": "pa-3 mb-3 rounded", "style": "background:rgba(0,0,0,.06)"},
                "content": [
                    {"component": "strong", "text": "弹幕目标：" + (dm_sel.get("title") or "")},
                    {"component": "div", "text": "ID：" + str(dm_sel.get("series_id") or ""),
                     "props": {"class": "text-caption"}},
                ],
            })

        # 若当前有搜索结果，每条后面加「弹幕」按钮
        if self._results:
            page.append({"component": "div", "text": "选为弹幕目标：",
                         "props": {"class": "mb-1 text-caption"}})
            dm_chips = []
            for item in self._results[:20]:
                sid = str(item.get("series_id") or "")
                t = (item.get("title") or "")[:16]
                dm_chips.append({
                    "component": "VChip", "text": "弹幕 · " + t,
                    "props": {"size": "small", "class": "mr-1 mb-1", "color": "deep-orange",
                              "variant": "outlined", "prepend-icon": "mdi-comment-text-multiple"},
                    "events": {"click": {
                        "api": "plugin/HongguoScraper/dm_select?series_id=" + up.quote(sid)
                              + "&title=" + up.quote(item.get("title") or ""),
                        "method": "post"}},
                })
            page.append({"component": "div", "props": {"class": "mb-3"}, "content": dm_chips})

        progress_line = (f"进度：{dm_st['done']}/{dm_st['total']} · 文件 {dm_st['files']} · "
                         f"弹幕 {dm_st['danmaku']} 条 "
                         f"[{'运行中' if dm_st['running'] else '已停止/完成'}]")
        page.append({
            "component": "div", "text": progress_line,
            "props": {"class": "mb-1 text-caption"},
        })
        if dm_st.get("merged_file"):
            page.append({
                "component": "div",
                "text": (f"合并字幕：{dm_st['merged_file']} · {dm_st.get('merged_count', 0)} 条 · "
                         f"时间轴 {dm_st.get('duration', 0) / 60:.1f} 分钟"),
                "props": {"class": "mb-2 text-caption", "style": "color:green"},
            })
        page.append({
            "component": "VBtn", "text": ("下载并合并全季弹幕" if self._dm_merge else "下载整剧弹幕"),
            "props": {"color": "deep-orange", "class": "mr-2 mb-2",
                      "prepend-icon": "mdi-download",
                      "disabled": not bool(dm_sel.get("series_id") and dm_folder) or dm_st["running"]},
            "events": {"click": {"api": "plugin/HongguoScraper/dm_download", "method": "post"}},
        })
        page.append({
            "component": "VBtn", "text": "刷新状态",
            "props": {"class": "mr-2 mb-2", "variant": "text",
                      "prepend-icon": "mdi-refresh"},
            "events": {"click": {"api": "plugin/HongguoScraper/dm_status", "method": "post"}},
        })
        if dm_st["running"]:
            page.append({
                "component": "VBtn", "text": "停止",
                "props": {"color": "error", "class": "mb-2", "variant": "outlined",
                          "prepend-icon": "mdi-stop"},
                "events": {"click": {"api": "plugin/HongguoScraper/dm_stop", "method": "post"}},
            })
        if dm_items:
            page.append({"component": "div", "text": "下载明细：",
                         "props": {"class": "font-weight-medium mb-1"}})
            for r in dm_items[:30]:
                label = f"[{'✓' if r.get('ok') else '✗'}] 第 {r.get('index')} 集"
                if r.get("msg"):
                    label += f" — {r['msg']}"
                page.append({
                    "component": "div", "text": label,
                    "props": {"class": "text-caption mb-1",
                              "style": "color:" + ("green" if r.get("ok") else "orange")},
                })
        return page
