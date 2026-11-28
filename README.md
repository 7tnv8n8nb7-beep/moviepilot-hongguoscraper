# 红果短剧刮削器 (HongguoScraper)

MoviePilot V2 插件。搜索红果短剧，选剧确认后自动生成 NFO 并下载海报/背景图。

## 功能

- 数据源：红果官网公开搜索接口（`hongguoduanju.com`），无需签名、无需 Cookie、无需第三方依赖
- 交互流程：设置关键词/文件夹 → 详情页搜索 → 点选候选短剧 → 确认刮削
- 刮削输出：`tvshow.nfo`（Emby/Jellyfin/Kodi 兼容）+ `poster.jpg` + `fanart.jpg`

## 安装

1. 复制本仓库地址：`https://github.com/7tnv8n8nb7-beep/moviepilot-hongguoscraper`
2. 在 MoviePilot「插件」→「插件市场设置」中，把该地址加入自定义插件仓库列表
3. 回到插件市场，找到「红果短剧刮削器」并安装
4. 启用插件，在设置中填写目标文件夹和搜索关键词

## 使用

1. **设置**：目标文件夹填一部短剧的目录（如 `/media/短剧/重生高三`），搜索关键词填剧名片段
2. **详情页**：打开插件详情页，点「搜索红果」（或用快捷词），在结果中点选目标短剧
3. **刮削**：确认选中后点「确认刮削」，NFO 和海报会写入目标文件夹
4. 刷新媒体服务器元数据即可看到新封面和简介

## 目录结构

```
.
├── package.v2.json                 # MoviePilot V2 插件市场清单
├── icons/HongguoScraper.png        # 插件图标
└── plugins.v2/hongguoscraper/
    ├── __init__.py                 # 插件主体：表单、API、详情页
    ├── hongguo.py                  # 红果官网搜索接口封装
    └── scraper.py                  # NFO 生成与海报下载
```

## 说明

- 一部短剧对应一个文件夹；海报来自红果官网竖版封面
- 短剧在 TMDB/豆瓣里通常没有条目，本插件直接使用红果官网的中文标题与元数据
- 数据源为公开网页接口，红果官网改版时可能需要更新 `hongguo.py` 中的解析逻辑
