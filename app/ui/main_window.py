"""主窗口：浏览器接管、资源列表、参数面板与任务队列。"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QSize, Qt, QTimer, Signal, QItemSelectionModel
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..browser import launcher
from ..browser.discover import BrowserInfo, discover_browsers, default_browser_key
from ..browser.session import BrowserSession, PageInfo
from ..browser.bridge import BridgeServer
from ..capture.images import download_images
from ..capture.page_record import record_page
from ..capture.text import save_markdown
from ..config import (
    APP_TITLE,
    APP_VERSION,
    app_data_dir,
    default_output_dir,
    load_settings,
    profile_dir,
    save_settings,
)
from ..download.cookies import write_netscape
from ..download.errors import UA
from ..download.http_dl import download_file, guess_extension
from ..download.m3u8_dl import download_stream
from ..download.tasks import Task, TaskEngine
from ..download.history import load_history, save_history
from ..download.ytdlp_dl import download as ytdlp_download, probe as ytdlp_probe
from ..library.export import pack_zip, write_edl, write_fcpxml
from ..library.store import VIDEO_SUFFIXES, LibraryStore
from ..capture.preview import fetch_image_preview
from .image_picker import ImagePicker
from .library_details import LibraryDetailsDialog
from .automation_panel import AutomationPanel, HumanAuditFilter
from ..automation.audit import AuditStore
from ..automation.server import AutomationService
from ..automation.security import CookieVault, scrub
from ..media.processing import ProcessingOptions, process_media
from ..media.audio import extract_audio
from ..media.scenes import split_scenes
from ..rules import RULE_ACTION_LABEL, RULE_KIND_LABEL, Rule, RuleStore
from ..sniff.collector import Collector, Resource
from ..sniff.hook_script import HOOK_JS
from ..sniff.visual import VISUAL_JS
from ..special.bilibili import fetch_danmaku, is_bilibili
from ..utils import human_size, parse_timecode, safe_filename, site_name
from .theme import apply_theme, placeholder_colors

logger = logging.getLogger(__name__)

KIND_LABEL = {"video": "视频", "audio": "音频", "image": "图片"}
TASK_KIND_LABEL = {
    "video": "视频",
    "audio": "音频",
    "image": "图片",
    "images": "批量图片",
    "page": "页面解析",
    "text": "正文",
    "record": "录制",
    "scene": "镜头切分",
    "danmaku": "弹幕",
    "export": "导出",
    "pack": "打包",
}


class MainWindow(QMainWindow):
    api_human = Signal(object)
    api_connected = Signal(object)
    api_job = Signal(object)
    resource_added = Signal(object)
    task_updated = Signal(object)
    session_connected = Signal(object)
    session_closed = Signal(object)
    visual_request = Signal(object)
    bridge_connected=Signal(object)
    capture_detached=Signal(object)
    background_result = Signal(object)
    session_failed = Signal(str)
    pages_listed = Signal(object)
    library_changed = Signal()
    registration_finished = Signal()
    notice = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._closing = False
        self._library_pending = 0
        self._library_page = 0
        self._thumb_attempted = set()
        self._library_checked = {}
        self._resource_thumb_seen=set()
        self._parse_after_attach=False
        self._visual_after_attach=False
        self._visual_nonce=""
        self._launch_pending=False
        self._auto_attach_next=False
        self._pages_error=""
        self._page_failures=0
        self._auto_bridge=True
        self.bridge=None
        self._preview_cache = {}
        self._preview_url = ""
        self._busy_operations = set()
        self.settings = load_settings()
        self.audit = AuditStore(app_data_dir()/"operations.sqlite3")
        self.automation = None
        self._api_pending = None
        self._api_output_root = Path(self.settings.get("output_dir") or default_output_dir())
        self._audit_task_status = {}
        self.browsers: list[BrowserInfo] = []
        self.session: BrowserSession | None = None
        self.page_session_id: str | None = None
        self.collector: Collector | None = None
        self.pages: list[PageInfo] = []
        self.resources: dict[str, Resource] = {}
        self.task_rows: dict[int, int] = {}
        self.task_objects: dict[int, Task] = {}
        self._active_info: BrowserInfo | None = None
        self.library = LibraryStore()
        self.rules = RuleStore()
        self.library_rows: dict[str, int] = {}
        self.task_bars: dict[int, QProgressBar] = {}
        self.registered_tasks: set[int] = set()

        self.tasks = TaskEngine(
            workers=int(self.settings.get("workers", 3)),
            on_update=self.task_updated.emit,
        )

        apply_theme(QApplication.instance(), str(self.settings.get("theme", "dark")))
        self.setWindowTitle(f"{APP_TITLE} {APP_VERSION} · 网页素材捕捉")
        self.resize(1240, 800)
        self._build_ui()
        self._wire_signals()
        self.resource_thumb_timer=QTimer(self)
        self.resource_thumb_timer.setSingleShot(True)
        self.resource_thumb_timer.setInterval(400)
        self.resource_thumb_timer.timeout.connect(self._load_table_thumbnails)
        self.human_audit_filter = HumanAuditFilter(self.audit,self)
        QApplication.instance().installEventFilter(self.human_audit_filter)
        self.api_human.connect(self._api_human_required)
        self.api_connected.connect(self._api_browser_connected)
        self.api_job.connect(self._api_job_changed)
        self.visual_request.connect(self._visual_download)
        self.bridge_connected.connect(self._bridge_ready)
        self.capture_detached.connect(self._capture_lost)
        try:
            self.bridge=BridgeServer(app_data_dir(),self.bridge_connected.emit)
            self.bridge.start()
        except Exception as exc:self.notice.emit("日常浏览器桥接启动失败："+str(scrub(str(exc))))
        self.cookie_timer = QTimer(self)
        self.cookie_timer.setInterval(30000)
        self.cookie_timer.timeout.connect(self._save_login_state)
        self.cookie_timer.start()
        self.output_edit.textChanged.connect(lambda text:setattr(self,"_api_output_root",Path(text.strip() or default_output_dir())))
        self.library_filter_timer = QTimer(self)
        self.library_filter_timer.setSingleShot(True)
        self.library_filter_timer.setInterval(250)
        self.library_filter_timer.timeout.connect(self._refresh_library)
        self.history_timer = QTimer(self)
        self.history_timer.setSingleShot(True)
        self.history_timer.setInterval(500)
        self.history_timer.timeout.connect(self._save_task_history)
        self.history_path = app_data_dir() / "task_history.json"
        for task in load_history(self.history_path):
            self.registered_tasks.add(task.id)
            self._on_task_update(task)
            self.tasks._next_id = max(self.tasks._next_id, task.id)

        self.page_timer = QTimer(self)
        self.page_timer.setInterval(2000)
        self.page_timer.timeout.connect(self._refresh_pages)

        self.hook_timer = QTimer(self)
        self.hook_timer.setInterval(2000)
        self.hook_timer.timeout.connect(self._poll_hook)

        self.notice.emit("正在后台查找浏览器，也可以手动指定浏览器程序。")
        self._background("browser-scan", discover_browsers, self._set_browser_choices)

        self._refresh_library()
        self._refresh_rules()
        self._sync_actions()
        QTimer.singleShot(0,self._auto_connect_existing)


    # ---------------- 界面 ----------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("浏览器"))
        self.browser_combo = QComboBox()
        for info in self.browsers:
            self.browser_combo.addItem(info.name, info.key)
        if not self.browsers:
            self.browser_combo.addItem("未检测到浏览器", None)
        saved_key = self.settings.get("browser_key", "")
        for index in range(self.browser_combo.count()):
            if self.browser_combo.itemData(index) == saved_key:
                self.browser_combo.setCurrentIndex(index)
                break
        top.addWidget(self.browser_combo, 1)
        custom_browser = QPushButton("指定浏览器")
        custom_browser.clicked.connect(self._choose_browser)
        top.addWidget(custom_browser)

        self.launch_btn = QPushButton("启动并连接")
        self.launch_btn.clicked.connect(self._on_launch)
        top.addWidget(self.launch_btn)
        self.existing_btn=QPushButton("连接已打开")
        self.existing_btn.setToolTip("发现已启用调试的现有窗口和页面，也可手动输入本机调试端口；普通窗口需先以工作区方式启动。")
        self.existing_btn.clicked.connect(self._connect_existing)
        top.addWidget(self.existing_btn)
        top.addSpacing(12)

        top.addWidget(QLabel("标签页"))
        self.page_combo = QComboBox()
        self.page_combo.setMinimumWidth(180)
        self.page_combo.currentIndexChanged.connect(self._on_page_changed)
        top.addWidget(self.page_combo, 2)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(lambda: self._refresh_pages())
        top.addWidget(self.refresh_btn)

        self.catch_btn = QPushButton("开始捕捉")
        self.catch_btn.setCheckable(True)
        self.catch_btn.clicked.connect(self._toggle_capture)
        top.addWidget(self.catch_btn)

        top.addSpacing(12)
        self.theme_btn = QPushButton()
        self.theme_btn.clicked.connect(self._toggle_theme)
        top.addWidget(self.theme_btn)
        self._update_theme_button()
        root.addLayout(top)
        mode_row=QHBoxLayout()
        self.daily_mode=QCheckBox("使用日常浏览器（保留原书签、历史和登录）")
        self.daily_mode.setChecked(bool(self.settings.get("daily_browser",True)))
        self.daily_mode.setToolTip("通过一次安装配对的扩展连接当前浏览器；关闭此项才使用独立调试工作区。")
        mode_row.addWidget(self.daily_mode)
        self.pair_btn=QPushButton("日常浏览器配对 / 安装说明")
        self.pair_btn.clicked.connect(self._show_bridge_pairing)
        mode_row.addWidget(self.pair_btn)
        mode_row.addStretch(1)
        root.addLayout(mode_row)
        address_row = QHBoxLayout()
        self.address_edit = QLineEdit()
        self.address_edit.setPlaceholderText("输入网页地址，在已连接浏览器中打开")
        self.open_url_btn = QPushButton("打开网页")
        self.open_url_btn.clicked.connect(self._open_url)
        self.address_edit.returnPressed.connect(self._open_url)
        address_row.addWidget(self.address_edit, 1)
        address_row.addWidget(self.open_url_btn)
        root.addLayout(address_row)
        self.connection_label = QLabel("1 连接浏览器  →  2 选择网页并捕捉  →  3 选择素材并下载")
        self.connection_label.setWordWrap(True)
        root.addWidget(self.connection_label)
        self.feedback_label = QLabel("准备就绪。同名素材会自动编号保留。")
        self.feedback_label.setWordWrap(True)
        root.addWidget(self.feedback_label)
        self.api_human_label=QLabel()
        self.api_human_label.setTextFormat(Qt.TextFormat.PlainText)
        self.api_human_label.setWordWrap(True)
        self.api_human_label.setVisible(False)
        root.addWidget(self.api_human_label)

        vertical = QSplitter(Qt.Orientation.Vertical)

        horizontal = QSplitter(Qt.Orientation.Horizontal)
        self.discovery_panel = horizontal
        horizontal.addWidget(self._build_resource_panel())
        horizontal.addWidget(self._build_param_panel())
        horizontal.setSizes([850, 350])
        horizontal.setStretchFactor(0, 4)
        horizontal.setStretchFactor(1, 1)
        vertical.addWidget(horizontal)
        vertical.addWidget(self._build_task_panel())
        vertical.setStretchFactor(0, 4)
        vertical.setStretchFactor(1, 1)
        root.addWidget(vertical, 1)

    def _build_resource_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("筛选"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(["全部", "视频", "音频", "图片"])
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)
        filter_row.addWidget(self.filter_combo)
        self.resource_search = QLineEdit()
        self.resource_search.setPlaceholderText("搜索资源名称或地址…")
        self.resource_search.setClearButtonEnabled(True)
        self.resource_search.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.resource_search, 1)
        self.count_label = QLabel("0 项")
        filter_row.addWidget(self.count_label)
        self.thumbnails_btn=QPushButton("加载更多图片预览")
        self.thumbnails_btn.setToolTip("自动预览首批图片；每次再加载最多 24 张当前筛选下的图片。预览失败可悬停查看原因。")
        self.thumbnails_btn.clicked.connect(self._load_table_thumbnails)
        filter_row.addWidget(self.thumbnails_btn)
        layout.addLayout(filter_row)
        help_label=QLabel("重要资源优先：主视频 → 视频轨道 → 音频 → 图片。B站推荐使用下方“下载当前网页的视频 / 音频”，无需先找直链。")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)

        self.resource_table = QTableWidget(0, 5)
        self.resource_table.setHorizontalHeaderLabels(["类型 / 可用方式", "素材名称", "大小", "发现方式", "规则"])
        self.resource_table.verticalHeader().setVisible(False)
        self.resource_table.verticalHeader().setDefaultSectionSize(30)
        self.resource_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.resource_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.resource_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.resource_table.setIconSize(QSize(76,52))
        self.resource_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.resource_table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.resource_table, 1)
        self.resource_detail = QLabel("尚未发现素材：开始捕捉后，播放视频、音乐或滚动网页。也可使用页面解析、抓取图片和保存正文。")
        self.resource_detail.setWordWrap(True)
        self.resource_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.resource_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        detail_row = QHBoxLayout()
        self.resource_preview = QLabel("选择图片查看预览")
        self.resource_preview.setFixedSize(180, 105)
        self.resource_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.resource_preview.setWordWrap(True)
        detail_row.addWidget(self.resource_preview)
        detail_row.addWidget(self.resource_detail, 1)
        layout.addLayout(detail_row)

        actions = QHBoxLayout()
        self.download_btn = QPushButton("下载选中")
        self.download_btn.clicked.connect(self._download_selected)
        self.page_btn = QPushButton("下载当前网页的视频 / 音频")
        self.page_btn.clicked.connect(self._download_page)
        self.record_btn = QPushButton("设置页面录制")
        self.record_btn.clicked.connect(self._record_page)
        self.images_btn = QPushButton("抓取页面图片")
        self.images_btn.clicked.connect(self._scan_images)
        self.text_btn = QPushButton("保存正文")
        self.text_btn.clicked.connect(self._save_text)
        self.visual_btn=QPushButton("网页内点选下载")
        self.visual_btn.setCheckable(True)
        self.visual_btn.toggled.connect(self._toggle_visual)
        self.clear_btn = QPushButton("清空列表")
        self.clear_btn.clicked.connect(self._clear_resources)
        for button in (
            self.page_btn,
            self.visual_btn,
            self.download_btn,
            self.record_btn,
            self.images_btn,
            self.text_btn,
            self.clear_btn,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        return panel

    def _build_param_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMaximumWidth(360)
        panel.setMinimumWidth(310)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(4)

        basic_group = QGroupBox("保存与站点解析")
        form = QFormLayout(basic_group)

        output_row = QWidget()
        output_layout = QHBoxLayout(output_row)
        output_layout.setContentsMargins(0, 0, 0, 0)
        self.output_edit = QLineEdit(self.settings.get("output_dir") or default_output_dir())
        output_layout.addWidget(self.output_edit, 1)
        browse = QPushButton("…")
        browse.setFixedWidth(32)
        browse.clicked.connect(self._choose_output)
        output_layout.addWidget(browse)
        form.addRow("输出目录", output_row)

        self.quality_combo = QComboBox()
        for label, value in [
            ("最佳可用", "best"),
            ("最高 2160p", "2160"),
            ("最高 1440p", "1440"),
            ("最高 1080p", "1080"),
            ("最高 720p", "720"),
            ("最高 480p", "480"),
        ]:
            self.quality_combo.addItem(label, value)
        form.addRow("视频画质", self.quality_combo)

        self.audio_combo = QComboBox()
        for label, value in [("保持原始", "original"), ("mp3", "mp3"), ("m4a", "m4a")]:
            self.audio_combo.addItem(label, value)
        form.addRow("页面解析输出", self.audio_combo)
        self.audio_combo.setItemText(0, "音视频 · 原始格式")
        self.audio_combo.setItemText(1, "仅音频 · MP3")
        self.audio_combo.setItemText(2, "仅音频 · M4A")

        self.codec_combo = QComboBox()
        for label, value in [
            ("H.264 兼容（推荐）", True),
            ("最高画质 AV1/HEVC", False),
        ]:
            self.codec_combo.addItem(label, value)
        form.addRow("编码偏好", self.codec_combo)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 8)
        self.workers_spin.setValue(int(self.settings.get("workers", 3)))
        form.addRow("并发任务", self.workers_spin)
        layout.addWidget(basic_group)

        image_group = QGroupBox("批量图片 · 尺寸过滤与格式")
        image_form = QFormLayout(image_group)
        self.min_w_spin = QSpinBox()
        self.min_w_spin.setRange(0, 20000)
        self.min_w_spin.setSpecialValueText("不限")
        image_form.addRow("图片最小宽", self.min_w_spin)

        self.min_h_spin = QSpinBox()
        self.min_h_spin.setRange(0, 20000)
        self.min_h_spin.setSpecialValueText("不限")
        image_form.addRow("图片最小高", self.min_h_spin)

        self.image_format_combo = QComboBox()
        for label, value in [("保持原格式", "original"), ("jpg", "jpg"), ("png", "png"), ("webp", "webp")]:
            self.image_format_combo.addItem(label, value)
        image_form.addRow("图片输出", self.image_format_combo)
        self.resize_w_spin, self.resize_h_spin = QSpinBox(), QSpinBox()
        for spin,key,label in ((self.resize_w_spin,"image_resize_width","输出最大宽"),(self.resize_h_spin,"image_resize_height","输出最大高")):
            spin.setRange(0,20000)
            spin.setSpecialValueText("不限制")
            spin.setValue(int(self.settings.get(key,0)))
            spin.setToolTip("等比例缩小，不放大原图；0 表示该方向不限制。")
            image_form.addRow(label,spin)
        layout.addWidget(image_group)

        record_group = QGroupBox("音视频裁切与输出")
        record_form = QFormLayout(record_group)
        self.media_format_combo = QComboBox()
        for label,value in (("保持原文件","original"),("兼容视频 MP4","mp4"),("视频 WebM","webm"),("视频 MKV","mkv"),("仅音频 MP3","mp3"),("仅音频 M4A","m4a")):
            self.media_format_combo.addItem(label,value)
        self.media_format_combo.setCurrentIndex(max(0,self.media_format_combo.findData(self.settings.get("media_output_format","original"))))
        record_form.addRow("音视频输出",self.media_format_combo)
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("如 1:30，留空为开头")
        record_form.addRow("时间起点", self.start_edit)

        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("如 3:00，留空为结尾")
        record_form.addRow("时间终点", self.end_edit)

        self.fps_combo = QComboBox()
        for label, value in [
            ("保持原始", 0),
            ("60 fps", 60),
            ("30 fps", 30),
            ("25 fps", 25),
            ("24 fps", 24),
            ("15 fps", 15),
        ]:
            self.fps_combo.addItem(label, value)
        record_form.addRow("输出帧率", self.fps_combo)
        self.fps_combo.setToolTip("输出时转码为目标帧率，不增加原始画面的真实帧数。")

        self.record_spin = QSpinBox()
        self.record_spin.setRange(0, 7200)
        self.record_spin.setSpecialValueText("手动停止")
        self.record_spin.setSuffix(" 秒")
        self.record_spin.setValue(int(self.settings.get("record_seconds", 0)))
        record_form.addRow("录制时长", self.record_spin)
        layout.addWidget(record_group)

        advanced_group = QGroupBox("高级")
        advanced_form = QFormLayout(advanced_group)
        self.scene_spin = QDoubleSpinBox()
        self.scene_spin.setRange(0.10, 0.90)
        self.scene_spin.setSingleStep(0.05)
        self.scene_spin.setDecimals(2)
        self.scene_spin.setValue(float(self.settings.get("scene_threshold", 0.32)))
        advanced_form.addRow("镜头灵敏度", self.scene_spin)
        self.timeline_fps = QComboBox()
        for fps in (24, 25, 30, 50, 60):
            self.timeline_fps.addItem(f"{fps} fps", fps)
        self.timeline_fps.setCurrentIndex(max(0, self.timeline_fps.findData(self.settings.get("timeline_fps", 30))))
        advanced_form.addRow("导出时间线帧率", self.timeline_fps)

        self.subtitle_check = QCheckBox("同时下载字幕（站点支持时）")
        self.subtitle_check.setChecked(bool(self.settings.get("download_subtitles", False)))
        advanced_form.addRow(self.subtitle_check)

        self.danmaku_check = QCheckBox("B站弹幕转 .ass")
        self.danmaku_check.setChecked(bool(self.settings.get("bilibili_danmaku", False)))
        advanced_form.addRow(self.danmaku_check)

        for combo, key, default in (
            (self.quality_combo, "video_quality", "best"),
            (self.audio_combo, "audio_format", "original"),
            (self.image_format_combo, "image_format", "original"),
            (self.codec_combo, "prefer_avc", True),
            (self.fps_combo, "record_fps", 0),
        ):
            index = combo.findData(self.settings.get(key, default))
            if index >= 0:
                combo.setCurrentIndex(index)

        hint = QLabel(
            "时间范围用于直链、流与页面下载；下载后按需转码，保留原始文件。"
            "录制从当前播放位置开始，使用录制时长；时间起止不改变网页播放位置。"
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        advanced_form.addRow(hint)
        layout.addWidget(advanced_group)

        layout.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        return panel

    def _build_task_panel(self) -> QWidget:
        self.task_table = QTableWidget(0, 4)
        self.task_table.setHorizontalHeaderLabels(["名称", "类型", "状态", "进度"])
        self.task_table.verticalHeader().setVisible(False)
        self.task_table.verticalHeader().setDefaultSectionSize(34)
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.task_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.task_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.task_table.setColumnWidth(3, 200)

        task_box = QWidget()
        task_layout = QVBoxLayout(task_box)
        task_layout.setContentsMargins(6, 8, 6, 6)
        task_layout.addWidget(self.task_table)
        row = QHBoxLayout()
        cancel_btn = QPushButton("取消选中任务")
        cancel_btn.clicked.connect(self._cancel_tasks)
        retry_btn = QPushButton("重试失败任务")
        retry_btn.clicked.connect(self._retry_tasks)
        open_btn = QPushButton("打开输出目录")
        open_btn.clicked.connect(self._open_output)
        self.stop_record_btn = QPushButton("停止录制并保存")
        self.stop_record_btn.clicked.connect(self._stop_recording)
        self.task_detail_btn = QPushButton("任务详情 / 打开结果")
        self.task_detail_btn.clicked.connect(self._task_details)
        row.addWidget(self.stop_record_btn)
        row.addWidget(self.task_detail_btn)
        row.addWidget(cancel_btn)
        row.addWidget(retry_btn)
        row.addWidget(open_btn)
        row.addStretch(1)
        task_layout.addLayout(row)

        lib_search_row = QHBoxLayout()
        self.library_search = QLineEdit()
        self.library_search.setPlaceholderText("搜索名称、来源、标签…")
        self.library_search.setClearButtonEnabled(True)
        self.library_search.textChanged.connect(self._library_controls_changed)
        lib_search_row.addWidget(self.library_search, 1)
        self.library_kind = QComboBox()
        for label, value in [
            ("全部类型", ""),
            ("视频", "video"),
            ("音频", "audio"),
            ("图片", "image"),
            ("正文", "text"),
            ("文件夹", "folder"),
        ]:
            self.library_kind.addItem(label, value)
        self.library_kind.currentIndexChanged.connect(self._library_controls_changed)
        lib_search_row.addWidget(self.library_kind)
        self.library_sort = QComboBox()
        for label,value in (("最新收集","recent"),("最早收集","oldest"),("按名称","name"),("按大小","size")):
            self.library_sort.addItem(label,value)
        self.library_sort.setCurrentIndex(max(0,self.library_sort.findData(self.settings.get("library_sort","recent"))))
        self.library_sort.currentIndexChanged.connect(self._library_controls_changed)
        lib_search_row.addWidget(self.library_sort)

        self.library_view_btn = QPushButton("缩略图墙")
        self.library_view_btn.setCheckable(True)
        self.library_view_btn.clicked.connect(self._toggle_library_view)
        lib_search_row.addWidget(self.library_view_btn)

        self.library_table = QTableWidget(0, 7)
        self.library_table.setHorizontalHeaderLabels(["", "名称", "类型", "标签", "大小", "时间", "状态"])
        self.library_table.verticalHeader().setVisible(False)
        self.library_table.verticalHeader().setDefaultSectionSize(56)
        self.library_table.setIconSize(QSize(52, 52))
        self.library_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.library_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lib_header = self.library_table.horizontalHeader()
        lib_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.library_table.setColumnWidth(0, 60)
        lib_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 3, 4, 5, 6):
            lib_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.library_table.doubleClicked.connect(lambda _index: self._open_library_item())

        self.library_wall = QListWidget()
        self.library_wall.setViewMode(QListView.ViewMode.IconMode)
        self.library_wall.setIconSize(QSize(140, 96))
        self.library_wall.setGridSize(QSize(164, 140))
        self.library_wall.setResizeMode(QListView.ResizeMode.Adjust)
        self.library_wall.setMovement(QListView.Movement.Static)
        self.library_wall.setWordWrap(True)
        self.library_wall.setSpacing(4)
        self.library_wall.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library_wall.setUniformItemSizes(True)
        self.library_wall.itemDoubleClicked.connect(lambda _item: self._preview_library_item())

        self.library_stack = QStackedWidget()
        self.library_stack.addWidget(self.library_table)
        self.library_stack.addWidget(self.library_wall)

        lib_box = QWidget()
        lib_layout = QVBoxLayout(lib_box)
        lib_layout.setContentsMargins(6, 8, 6, 6)
        self.library_warning_label=QLabel(self.library.load_error)
        self.library_warning_label.setTextFormat(Qt.TextFormat.PlainText)
        self.library_warning_label.setWordWrap(True)
        self.library_warning_label.setVisible(bool(self.library.load_error))
        lib_layout.addWidget(self.library_warning_label)
        lib_layout.addLayout(lib_search_row)
        pager = QHBoxLayout()
        self.library_prev = QPushButton("上一页")
        self.library_prev.clicked.connect(lambda:self._change_library_page(-1))
        self.library_next = QPushButton("下一页")
        self.library_next.clicked.connect(lambda:self._change_library_page(1))
        self.library_page_label = QLabel()
        self.library_page_size = QComboBox()
        for size in (30,60,120):
            self.library_page_size.addItem(f"每页 {size} 项",size)
        self.library_page_size.setCurrentIndex(max(0,self.library_page_size.findData(self.settings.get("library_page_size",60))))
        self.library_page_size.currentIndexChanged.connect(self._library_controls_changed)
        for widget in (self.library_prev,self.library_page_label,self.library_next,self.library_page_size):
            pager.addWidget(widget)
        pager.addWidget(QLabel("批量操作仅处理本页选中项"),1)
        lib_layout.addLayout(pager)
        lib_layout.addWidget(self.library_stack)
        lib_row = QHBoxLayout()
        preview_btn = QPushButton("预览")
        preview_btn.clicked.connect(self._preview_library_item)
        open_item = QPushButton("打开文件")
        open_item.clicked.connect(self._open_library_item)
        open_folder = QPushButton("打开所在文件夹")
        open_folder.clicked.connect(self._open_library_folder)
        remove_entry = QPushButton("移除记录")
        remove_entry.clicked.connect(self._remove_library_entry)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self._refresh_library)
        details_btn = QPushButton("详情 / 标签备注")
        details_btn.clicked.connect(self._edit_library_details)
        relocate_btn = QPushButton("重新定位文件")
        relocate_btn.clicked.connect(self._relocate_library_file)
        check_btn = QPushButton("检查本页文件")
        check_btn.clicked.connect(self._check_library_files)
        for button in (preview_btn, open_item, open_folder, details_btn, relocate_btn, check_btn, remove_entry, refresh):
            lib_row.addWidget(button)
        lib_row.addStretch(1)
        self.library_count = QLabel("0 项")
        lib_row.addWidget(self.library_count)
        lib_layout.addLayout(lib_row)

        export_row = QHBoxLayout()
        split_btn = QPushButton("切分镜头")
        split_btn.clicked.connect(self._split_scene)
        audio_btn = QPushButton("提取音频")
        audio_btn.clicked.connect(self._extract_audio)
        rename_btn = QPushButton("批量重命名")
        rename_btn.clicked.connect(self._rename_selected)
        edl_btn = QPushButton("导出 EDL")
        edl_btn.clicked.connect(self._export_edl)
        fcpxml_btn = QPushButton("导出 FCPXML")
        fcpxml_btn.clicked.connect(self._export_fcpxml)
        zip_btn = QPushButton("打包 ZIP")
        zip_btn.clicked.connect(self._pack_selected)
        for button in (split_btn, audio_btn, rename_btn, edl_btn, fcpxml_btn, zip_btn):
            export_row.addWidget(button)
        export_row.addStretch(1)
        lib_layout.addLayout(export_row)

        tabs = QTabWidget()
        tabs.addTab(task_box, "任务")
        tabs.addTab(lib_box, "素材库")
        tabs.addTab(self._build_rules_panel(), "规则")
        self.automation_panel=AutomationPanel(self)
        tabs.addTab(self.automation_panel,"AI 接口 / 操作历史")
        self.workspace_tabs = tabs
        tabs.currentChanged.connect(lambda index:self.discovery_panel.setVisible(index == 0))
        return tabs

    def _build_rules_panel(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(6, 8, 6, 6)

        hint = QLabel(
            "捕捉到资源时按顺序匹配规则，先命中的规则生效。"
            "关键词匹配资源地址（可填站点域名、扩展名或文件名），留空表示任意；"
            "「自动下载」会直接加入任务队列，「仅提醒」只在状态栏提示。"
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.rule_table = QTableWidget(0, 5)
        self.rule_table.setHorizontalHeaderLabels(["启用", "名称", "类型", "匹配关键词", "动作"])
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.verticalHeader().setDefaultSectionSize(30)
        self.rule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rule_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        rule_header = self.rule_table.horizontalHeader()
        rule_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.rule_table.setColumnWidth(0, 56)
        rule_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 3, 4):
            rule_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.rule_table.itemChanged.connect(self._on_rule_item_changed)
        layout.addWidget(self.rule_table, 1)

        row = QHBoxLayout()
        add_btn = QPushButton("添加规则")
        add_btn.clicked.connect(self._add_rule)
        remove_btn = QPushButton("删除选中")
        remove_btn.clicked.connect(self._remove_rule)
        up_btn = QPushButton("上移")
        up_btn.clicked.connect(lambda: self._move_rule(-1))
        down_btn = QPushButton("下移")
        down_btn.clicked.connect(lambda: self._move_rule(1))
        for button in (add_btn, remove_btn, up_btn, down_btn):
            row.addWidget(button)
        row.addStretch(1)
        self.rule_count = QLabel("0 条")
        row.addWidget(self.rule_count)
        layout.addLayout(row)
        return box

    def _wire_signals(self) -> None:
        self.resource_added.connect(self._on_resource)
        self.task_updated.connect(self._on_task_update)
        self.session_connected.connect(self._on_connected)
        self.session_failed.connect(self._on_connect_failed)
        self.session_closed.connect(self._on_session_closed)
        self.background_result.connect(self._finish_background)
        self.pages_listed.connect(self._on_pages_listed)
        self.library_changed.connect(self._refresh_library)
        self.registration_finished.connect(self._registration_finished)
        self.notice.connect(self._show_notice)
        self.workers_spin.valueChanged.connect(self.tasks.set_workers)

    # ---------------- 浏览器 ----------------
    def _on_launch(self) -> None:
        if self._launch_pending:return
        if self.session is not None and self.session.alive:
            if not self.tasks.idle():
                self.notice.emit("请等待任务结束后断开连接，避免中断下载或录制。")
                return
            self._auto_bridge=False
            self.session.close()
            return
        self._auto_bridge=True
        if self.daily_mode.isChecked():
            sessions=self.bridge.available() if self.bridge else []
            if sessions:self._adopt_bridge(sessions[0]);return
            # 与直接点击浏览器图标一致：不传 user-data-dir，不创建另一套账号环境。
            if self.browsers:
                info=self.browsers[self.browser_combo.currentIndex()]
                try:launcher.open_daily(info.path)
                except OSError as exc:
                    self.notice.emit("日常浏览器启动失败："+str(scrub(str(exc))))
                    return
            self.notice.emit("已按日常方式打开浏览器；等待扩展连接，不使用调试端口。首次使用请安装并配对扩展。")
            self._show_bridge_pairing()
            return
        if not self.browsers:
            QMessageBox.warning(self, "提示", "没有检测到 Chromium 系浏览器，请先安装 Chrome 或 Edge。")
            return
        info = self.browsers[self.browser_combo.currentIndex()]
        self.launch_btn.setEnabled(False)
        self.launch_btn.setText("启动中…")
        self._launch_pending=True
        self.existing_btn.setEnabled(False)
        self.notice.emit("正在检查并复用已有工作区；首次启动将等待调试端口，失败会显示具体原因。")
        threading.Thread(target=self._launch_worker, args=(info,), daemon=True).start()

    def _launch_worker(self, info: BrowserInfo) -> None:
        try:
            ws_url = launcher.connect_or_launch(info.path,profile_dir(info.key))
            session = BrowserSession(ws_url)
            self._active_info = info
            self.session_connected.emit(session)
        except Exception as exc:
            logger.exception("启动浏览器失败")
            self.session_failed.emit(str(exc))

    def _on_connected(self, session: BrowserSession) -> None:
        self._launch_pending=False
        self.existing_btn.setEnabled(True)
        if self._closing:
            session.close()
            return
        previous=self.session
        if previous is not None and previous is not session:
            previous.close()
        self.page_session_id=None
        self.hook_timer.stop()
        self._reset_visual()
        self.collector=None
        self._clear_resources()
        self.session = session
        self.pages=[];self._pages_error="";self._page_failures=0
        self._auto_attach_next=True
        self.audit.observe(session)
        self._save_login_state()
        session.on_event(self._on_cdp_event)
        session.on_close(lambda:self.session_closed.emit(session))
        self.launch_btn.setText("断开连接")
        self.launch_btn.setEnabled(True)
        if self._active_info:
            self.settings["browser_key"] = self._active_info.key
        self._sync_actions()
        self.page_timer.start()
        self._refresh_pages()
        self.notice.emit("浏览器已连接，正在发现现有标签页并补扫资源，无需重新打开网页。")

    def _on_connect_failed(self, message: str) -> None:
        self._launch_pending=False
        if self._closing:return
        self.existing_btn.setEnabled(True)
        self.launch_btn.setEnabled(True)
        self.launch_btn.setText("启动并连接")
        QMessageBox.warning(self, "连接失败", message)

    def _on_session_closed(self, closed=None) -> None:
        if closed is not None and self.session is not closed:return
        self.session=None
        self.pages=[]
        self.page_combo.blockSignals(True);self.page_combo.clear();self.page_combo.blockSignals(False)
        self._pages_error=""
        if self.collector:self.collector.clear()
        self.collector=None
        self._clear_resources()
        self._reset_visual()
        self.page_timer.stop()
        self.hook_timer.stop()
        self.catch_btn.setChecked(False)
        self.page_session_id = None
        self.launch_btn.setText("启动并连接")
        self.launch_btn.setEnabled(True)
        self._sync_actions()
        self.notice.emit("浏览器连接已断开，请重新连接。已有任务结果仍可查看。")

    def _on_cdp_event(self, message: dict) -> None:
        if message.get('method')=='Target.detachedFromTarget':
            self.capture_detached.emit(message.get('params',{}))
        if self._visual_nonce and message.get("method")=="Page.frameNavigated" and message.get("sessionId")==self.page_session_id and not message.get("params",{}).get("frame",{}).get("parentId"):
            self.visual_request.emit((message.get("sessionId"),{"kind":"mode_closed","nonce":self._visual_nonce}))
        if message.get("method")=="Runtime.bindingCalled" and message.get("sessionId")==self.page_session_id:
            params=message.get("params",{})
            if params.get("name")=="__rgDownload":
                try:
                    payload=params.get("payload","")
                    if len(payload)<=150000:self.visual_request.emit((message.get("sessionId"),json.loads(payload)))
                except (ValueError,TypeError):pass
        collector = self.collector
        if collector is not None:
            try:
                collector.handle_event(message)
            except Exception:
                logger.exception("处理网络事件失败")

    def _refresh_pages(self) -> None:
        if self.session is None or not self.session.alive:
            return
        session = self.session
        def poll():
            try:return session.pages(timeout=5.0),None
            except Exception as exc:return [],str(exc)
        self._background("pages",poll,lambda result:self._page_poll_finished(session,result))

    def _on_pages_listed(self, pages: list[PageInfo]) -> None:
        # 轮询不能在用户展开列表时清空模型，否则选项会消失、点击会落空。
        if self.page_combo.view().isVisible():return
        order={page.target_id:index for index,page in enumerate(self.pages)}
        pages=sorted(pages,key=lambda page:(order.get(page.target_id,len(order)),page.target_id))
        rebuild=[(p.target_id,p.url,p.title) for p in pages]!=[(p.target_id,p.url,p.title) for p in self.pages]
        old_index = self.page_combo.currentIndex()
        old_target = self.pages[old_index].target_id if 0 <= old_index < len(self.pages) else None
        self.pages = pages
        if self.collector and self.page_session_id:
            current = next((p for p in pages if p.target_id == old_target), None)
            if current is None:
                self._stop_capture(silent=True)
                self.catch_btn.setChecked(False)
            elif current.url != self.collector.page_url:
                self._reset_visual()
                self.collector.bind(self.page_session_id, current.url, current.title)
                self._clear_resources()
            elif current:
                self.collector.page_title = current.title
        if rebuild:
            self.page_combo.blockSignals(True)
            self.page_combo.clear()
            for page in pages:
                label = f"{(page.title or '无标题')[:36]} · {page.url[:70]}"
                self.page_combo.addItem(label)
            current=next((i for i,p in enumerate(pages) if p.target_id==old_target),0)
            if pages:self.page_combo.setCurrentIndex(current)
            self.page_combo.blockSignals(False)
        if pages and self._auto_attach_next:
            self._auto_attach_next=False
            self.catch_btn.blockSignals(True)
            self.catch_btn.setChecked(True)
            self.catch_btn.blockSignals(False)
            if not self._start_capture(silent=True):self.catch_btn.setChecked(False)
        self._sync_actions()

    def _on_page_changed(self, _index: int) -> None:
        if self.catch_btn.isChecked():
            self._stop_capture(silent=True)
            if not self._start_capture(silent=True):
                self.catch_btn.setChecked(False)

    # ---------------- 捕捉 ----------------
    def _toggle_capture(self, checked: bool) -> None:
        if checked:
            if not self._start_capture():
                self.catch_btn.setChecked(False)
        else:
            self._stop_capture()

    def _start_capture(self, silent: bool = False) -> bool:
        if self.session is None or not self.session.alive:
            if not silent:
                self.notice.emit("请先启动并连接浏览器")
            return False
        index = self.page_combo.currentIndex()
        if index < 0 or index >= len(self.pages):
            if not silent:
                self.notice.emit("没有可捕捉的标签页")
            return False
        page = self.pages[index]
        if page.url.lower().startswith(("chrome://", "about:", "uccd://", "quark://")):
            if not silent:
                self.notice.emit("当前是新标签页或浏览器内部页面，请先在浏览器里打开要捕捉的网页")
            return False
        session = self.session
        old_sid = self.page_session_id
        def attach():
            if old_sid:
                session.detach(old_sid)
            sid = session.attach(page.target_id)
            try:
                for method in ("Network.enable", "Page.enable", "Runtime.enable"):
                    session.client.send(method, {}, sid)
                session.client.send("Page.addScriptToEvaluateOnNewDocument", {"source": HOOK_JS}, sid)
                session.evaluate(sid, HOOK_JS)
                from ..automation.scripts import AUDIT_JS
                session.client.send("Runtime.addBinding",{"name":"__rgAudit"},sid)
                session.client.send("Runtime.addBinding",{"name":"__rgDownload"},sid)
                session.client.send("Page.addScriptToEvaluateOnNewDocument",{"source":AUDIT_JS},sid)
                session.evaluate(sid,AUDIT_JS)
                return sid
            except Exception:
                session.detach(sid)
                raise
        def accept(sid):
            current = next((p for p in self.pages if p.target_id == page.target_id),None)
            if self.session is not session or self._closing or not current or current.url != page.url:
                session.detach(sid)
                self.catch_btn.setChecked(False)
                return
            self.page_session_id = sid
            if self.collector is None:
                self.collector = Collector(self.resource_added.emit)
            self.collector.bind(sid, page.url, page.title)
            self._clear_resources()
            self.hook_timer.start()
            self._poll_hook()
            self._sync_actions()
            self.notice.emit(f"已开始捕捉：{page.title[:40]}")
            if self._parse_after_attach:
                self._parse_after_attach=False
                QTimer.singleShot(0,self._download_page)
            if self._visual_after_attach:
                self._visual_after_attach=False
                QTimer.singleShot(0,lambda:self._toggle_visual(True))
        self.page_session_id = None
        self._background("attach", attach, accept)
        self._sync_actions()
        self.notice.emit("正在连接所选网页…")
        return True

    def _stop_capture(self, silent: bool = False) -> None:
        if any(t.kind == "record" and t.status in ("queued", "running") for t in self.task_objects.values()):
            self.notice.emit("请先停止录制并等待保存完成，再切换或停止捕捉。")
            return
        self.hook_timer.stop()
        if self.session is not None and self.page_session_id:
            try:self.session.evaluate(self.page_session_id,"window.__rgVisualStop?.()",timeout=.7)
            except Exception:pass
        self._reset_visual()
        if self.session is not None and self.page_session_id:
            self.session.detach(self.page_session_id)
        self.page_session_id = None
        self._sync_actions()
        if not silent:
            self.notice.emit("已停止捕捉")

    def _poll_hook(self) -> None:
        if not (self.session and self.page_session_id and self.collector):
            return
        session, sid, collector = self.session, self.page_session_id, self.collector
        page_url = collector.page_url
        def accept(items):
            if self.page_session_id == sid and self.collector is collector and collector.page_url == page_url:
                collector.merge_hook_items(items)
        self._background("hook", lambda: session.snapshot_hook(sid), accept)

    # ---------------- 资源列表 ----------------
    def _on_resource(self, resource: Resource) -> None:
        if resource.page_url and self.collector and resource.page_url != self.collector.page_url:
            return
        if resource.url in self.resources:
            return
        self.resources[resource.url] = resource
        rule = self.rules.match(resource.url, resource.kind, resource.size)
        rank=self._resource_priority(resource)
        row=self.resource_table.rowCount()
        for i in range(self.resource_table.rowCount()):
            old_item=self.resource_table.item(i,1)
            old=self.resources.get(old_item.data(Qt.ItemDataRole.UserRole)) if old_item else None
            if old and rank<self._resource_priority(old):
                row=i
                break
        self.resource_table.insertRow(row)

        kind_text = KIND_LABEL.get(resource.kind, resource.kind)
        if resource.note == "page":
            kind_text += " · 网页主内容，待解析"
        elif resource.note == "track":
            kind_text += " · 分离轨道，需合并"
        elif resource.note == "stream":
            kind_text += " · 流"
        elif resource.note == "blob":
            kind_text += " · 需录制"

        type_item = QTableWidgetItem(kind_text)
        kind_color = {"video": "#3b82f6", "audio": "#a855f7", "image": "#10b981"}.get(resource.kind)
        if kind_color:
            type_item.setForeground(QColor(kind_color))
        name = Path(urlparse(resource.url).path).name or "无文件名资源"
        url_item = QTableWidgetItem((resource.title or name)[:90])
        url_item.setData(Qt.ItemDataRole.UserRole, resource.url)
        url_item.setToolTip(resource.url)
        size_item = QTableWidgetItem(human_size(resource.size))
        source_item = QTableWidgetItem({"network":"网络", "page":"站点解析"}.get(resource.source,"页面脚本"))
        rule_item = QTableWidgetItem(rule.name or "未命名规则" if rule else "")
        if rule:
            rule_item.setForeground(QColor("#f59e0b"))
            rule_item.setToolTip(
                f"{RULE_KIND_LABEL.get(rule.kind, rule.kind)} / "
                f"{rule.pattern or '任意'} / {RULE_ACTION_LABEL.get(rule.action, rule.action)}"
            )
        self.resource_table.setItem(row, 0, type_item)
        self.resource_table.setItem(row, 1, url_item)
        self.resource_table.setItem(row, 2, size_item)
        self.resource_table.setItem(row, 3, source_item)
        self.resource_table.setItem(row, 4, rule_item)
        self.resource_table.setRowHeight(row,64)
        counts={kind:sum(r.kind==kind for r in self.resources.values()) for kind in ("video","audio","image")}
        self.count_label.setText(f"视频 {counts['video']} · 音频 {counts['audio']} · 图片 {counts['image']}")
        if resource.kind=="image" and not self.resource_thumb_timer.isActive():
            self.resource_thumb_timer.start()
        self._apply_filter()
        self._sync_actions()

        if rule is not None:
            name = rule.name or "未命名规则"
            if rule.action == "auto" and resource.note not in ("blob","page","track"):
                if sum(t.status in ("queued", "running") for t in self.task_objects.values()) >= 50:
                    self.notice.emit("自动下载达到 50 个待处理任务，暂缓继续入队；资源仍保留在列表中。")
                    return
                self._submit_resource_task(resource)
                self.notice.emit(f"规则「{name}」已自动加入下载：{Path(urlparse(resource.url).path).name[:50]}")
            else:
                self.notice.emit(f"规则「{name}」命中资源：{resource.url[:80]}")

    def _apply_filter(self) -> None:
        mapping = {1: "video", 2: "audio", 3: "image"}
        kind = mapping.get(self.filter_combo.currentIndex())
        for row in range(self.resource_table.rowCount()):
            item = self.resource_table.item(row, 1)
            url = item.data(Qt.ItemDataRole.UserRole) if item else None
            resource = self.resources.get(url) if url else None
            query = self.resource_search.text().strip().lower()
            hidden = bool(resource and ((kind and resource.kind != kind) or (query and query not in (resource.url+" "+resource.title).lower())))
            self.resource_table.setRowHidden(row, hidden)
            if hidden:
                self.resource_table.item(row, 0).setSelected(False)
                self.resource_table.item(row, 1).setSelected(False)
        if hasattr(self,"resource_thumb_timer") and not self.resource_thumb_timer.isActive():
            self.resource_thumb_timer.start()

    def _clear_resources(self) -> None:
        self._preview_url = ""
        self.resource_preview.clear()
        self.resource_preview.setText("选择图片查看预览")
        self.resources.clear()
        self.resource_table.setRowCount(0)
        self.count_label.setText("0 项")
        self._resource_thumb_seen.clear()
        self._add_page_media()
        self._sync_actions()
        if self.collector:
            self.collector.clear()

    def _selected_resources(self) -> list[Resource]:
        selected: list[Resource] = []
        for index in self.resource_table.selectionModel().selectedRows():
            item = self.resource_table.item(index.row(), 1)
            url = item.data(Qt.ItemDataRole.UserRole) if item else None
            resource = self.resources.get(url) if url else None
            if resource and not self.resource_table.isRowHidden(index.row()):
                selected.append(resource)
        return selected

    # ---------------- 下载 ----------------
    def _choose_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", self.output_edit.text())
        if path:
            self.output_edit.setText(path)

    def _output_dir(self) -> Path:
        return Path(self.output_edit.text().strip() or default_output_dir())

    def _task_dir(self, url: str) -> Path:
        stamp = datetime.datetime.now().strftime("%Y%m%d")
        title = self.collector.page_title if self.collector else ""
        folder = f"{stamp}_{safe_filename(title, 40)}" if title else stamp
        return self._output_dir() / site_name(url) / folder

    def _headers(self, url: str) -> dict:
        headers = {"User-Agent": UA}
        if self.collector:
            headers["Referer"] = self.collector.page_url
        if self.session and self.session.alive:
            try:
                cookie = self.session.cookie_header(url)
            except Exception:
                cookie = ""
            if cookie:
                headers["Cookie"] = cookie
        return headers

    def _progress_reporter(self, task: Task):
        state = {"last": 0.0}

        def report(done: int, total: int) -> None:
            now = time.monotonic()
            task.progress = (done / total) if total else 0.0
            task.message = f"{human_size(done)} / {human_size(total)}" if total else human_size(done)
            if now - state["last"] > 0.4 or (total and done >= total):
                state["last"] = now
                self.tasks.notify(task)

        return report

    def _stream_progress(self, task: Task):
        def report(current, total):
            task.progress = min(1.0, current / total) if total else 0.0
            task.message = f"{current:.1f} / {total:.1f} 秒" if total else f"已处理 {current:.1f} 秒"
            self.tasks.notify(task)
        return report

    def _status_reporter(self, task: Task):
        state = {"last": 0.0}

        def report(text: str) -> None:
            task.message = text
            now = time.monotonic()
            if now - state["last"] > 0.4:
                state["last"] = now
                self.tasks.notify(task)

        return report

    def _download_selected(self) -> None:
        items = self._selected_resources()
        if not items:
            self.notice.emit("请先选中要下载的资源")
            return
        if any(r.note in ("page","track") for r in items):
            self._download_page()
            self.notice.emit("正在解析当前页面的完整音视频；分离轨道不会作为完整视频直接保存。")
            return
        if len(items) > 1 and any(r.note == "blob" for r in items):
            self.notice.emit("需录制的素材请单独选择，便于确认播放器。")
            return
        for resource in items:
            self._submit_resource_task(resource)

    def _submit_resource_task(self, resource: Resource) -> None:
        if resource.note in ("page","track"):
            self._download_page()
            return
        if resource.note == "blob":
            self._record_page()
            return
        try:
            options = self._processing_options() if resource.kind in ("video","audio") else ProcessingOptions()
            if resource.kind == "audio" and options.format in ("mp4","webm","mkv"):
                raise ValueError("音频源请选择原文件、MP3 或 M4A 输出")
        except ValueError as exc:
            self.notice.emit(str(exc))
            return
        outdir = self._task_dir(resource.url)
        session = self.session
        referer = resource.page_url or (self.collector.page_url if self.collector else "")
        def task_headers():
            headers = {"User-Agent": UA, "Referer": referer}
            if session and session.alive:
                headers["Cookie"] = session.cookie_header(resource.url)
            return headers
        name = Path(urlparse(resource.url).path).name or "download"
        title = safe_filename(Path(name).stem, 60)

        if resource.is_stream:
            start, end = options.start, options.end

            def work_stream(task: Task) -> Path:
                dest = outdir / f"{title}.mp4"
                downloaded = download_stream(
                    resource.url,
                    dest,
                    headers=task_headers(),
                    start=start,
                    end=end,
                    mime=resource.mime,
                    progress=self._stream_progress(task),
                    cancel=task.cancel,
                )
                return process_media(downloaded, replace(options,start=0,end=0), cancel=task.cancel,
                                     status=self._processing_reporter(task))

            self.tasks.submit(title, "video", work_stream, source=resource.url, page_url=referer)
            return

        extension = guess_extension(resource.url, resource.mime)

        def work_file(task: Task) -> Path:
            dest = outdir / f"{title}{extension}"
            downloaded = download_file(
                resource.url,
                dest,
                headers=task_headers(),
                progress=self._progress_reporter(task),
                cancel=task.cancel,
            )
            return process_media(downloaded, options, kind=resource.kind, cancel=task.cancel,
                                 status=self._processing_reporter(task))

        self.tasks.submit(title, resource.kind, work_file, source=resource.url, page_url=referer)

    def _download_page(self) -> None:
        if not (self.session and self.session.alive):
            self.notice.emit("请先连接浏览器并选择目标网页")
            return
        if not self.page_session_id:
            self._parse_after_attach=True
            self.catch_btn.blockSignals(True)
            self.catch_btn.setChecked(True)
            self.catch_btn.blockSignals(False)
            if not self._start_capture():
                self._parse_after_attach=False
                self.catch_btn.setChecked(False)
            return
        if not self.collector:return
        session, sid = self.session, self.page_session_id
        url = self.collector.page_url
        def probe():
            with tempfile.TemporaryDirectory(prefix="rg-probe-") as folder:
                cookies = [c for c in session.cookies([url]) if session._domain_matches(c, urlparse(url).hostname or "")]
                cookie = write_netscape(cookies, Path(folder) / "cookies.txt")
                return ytdlp_probe(url, cookie, {"User-Agent": UA, "Referer": url})
        def choose(info):
            if sid != self.page_session_id or not self.collector or self.collector.page_url != url:
                self.notice.emit("网页已改变，请重新解析当前页面。")
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("确认页面下载")
            layout = QFormLayout(dialog)
            summary = QLabel(f"{info.get('title','')}\n作者：{info.get('uploader') or '未知'} · 时长：{info.get('duration',0):.1f} 秒\n解析器：{info.get('extractor','通用')}")
            summary.setTextFormat(Qt.TextFormat.PlainText)
            summary.setWordWrap(True)
            layout.addRow(summary)
            quality = QComboBox()
            quality.addItem("最佳可用", "best")
            for height in info.get("heights", []):
                quality.addItem(f"最高 {height}p", str(height))
            chosen = quality.findData(self.quality_combo.currentData())
            quality.setCurrentIndex(max(0, chosen))
            layout.addRow("画质上限", quality)
            layout.addRow(QLabel("按右侧输出模式保存；实际编码以站点可用格式为准。"))
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addRow(buttons)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                if sid != self.page_session_id or not self.collector or self.collector.page_url != url:
                    self.notice.emit("页面已改变，请重新解析。")
                    return
                self._enqueue_page(quality.currentData())
        self.notice.emit("正在解析网页信息和可用画质…")
        self._background("probe-page", probe, choose)

    def _enqueue_page(self, selected_quality=None) -> None:
        if not (self.session and self.collector and self.collector.page_url):
            self.notice.emit("请先开始捕捉，让程序知道当前页面")
            return
        try:
            options = self._processing_options()
        except ValueError as exc:
            self.notice.emit(str(exc))
            return
        url = self.collector.page_url
        title = safe_filename(self.collector.page_title or url, 60)
        outdir = self._task_dir(url)
        quality = selected_quality or self.quality_combo.currentData() or "best"
        audio_format = self.audio_combo.currentData() or "original"
        if audio_format != "original" and options.format in ("mp4","webm","mkv"):
            self.notice.emit("页面解析选择了仅音频，请将音视频输出改为原文件、MP3 或 M4A。")
            return
        prefer_avc = bool(self.codec_combo.currentData())
        subtitles = self.subtitle_check.isChecked()
        headers = {"User-Agent": UA, "Referer": url}

        session = self.session
        def work(task: Task) -> Path:
            with tempfile.TemporaryDirectory(prefix="rg-cookie-") as temp:
                cookie_file = None
                if session and session.alive:
                    cookies = [c for c in session.cookies([url])
                               if session._domain_matches(c, urlparse(url).hostname or "")]
                    cookie_file = write_netscape(cookies, Path(temp) / "cookies.txt")
                downloaded = ytdlp_download(
                    url, outdir, quality=quality, audio_format=audio_format,
                    headers=headers, cookie_file=cookie_file,
                    progress=self._progress_reporter(task), cancel=task.cancel,
                    prefer_avc=prefer_avc, subtitles=subtitles)
                return process_media(downloaded, options, cancel=task.cancel,
                                     status=self._processing_reporter(task))

        self.tasks.submit(title, "page", work, source=url, page_url=url)

        if self.danmaku_check.isChecked() and is_bilibili(url):
            def work_danmaku(task: Task) -> Path:
                return fetch_danmaku(
                    url,
                    outdir,
                    headers=headers,
                    progress=self._progress_reporter(task),
                    cancel=task.cancel,
                )

            self.tasks.submit(f"弹幕 · {title[:40]}", "danmaku", work_danmaku, source=url)
        self.notice.emit("已加入页面解析任务")

    def _record_page(self) -> None:
        if not (self.session and self.page_session_id):
            return
        session, sid = self.session, self.page_session_id
        page_url = self.collector.page_url if self.collector else ""
        expression = "Array.from(document.querySelectorAll('video,audio')).map((e,i)=>({index:i,kind:e.tagName,width:e.videoWidth||0,height:e.videoHeight||0,paused:e.paused,time:e.currentTime||0}))"
        def choose(items):
            if sid != self.page_session_id or not self.collector or self.collector.page_url != page_url:
                return
            if not items:
                self.notice.emit("没有找到媒体。跨域嵌入播放器暂不支持，请打开播放器原页面。")
                return
            labels = [f"{e['index']+1}. {e['kind']} · {e['width']}×{e['height']} · {'已暂停' if e['paused'] else '播放中'} · {e['time']:.1f} 秒" for e in items]
            label, ok = QInputDialog.getItem(self, "选择录制媒体", "请选择正在播放的媒体：", labels, 0, False)
            if ok and sid == self.page_session_id and self.collector and self.collector.page_url == page_url:
                self._enqueue_record(items[labels.index(label)]["index"])
        self._background("record-picker", lambda: session.evaluate(sid, expression), choose)

    def _enqueue_record(self, media_index=None) -> None:
        if not (self.session and self.session.alive and self.page_session_id):
            self.notice.emit("请先开始捕捉")
            return
        for task in self.task_objects.values():
            if task.kind == "record" and task.status in ("queued", "running"):
                self.notice.emit("已有录制任务进行中，请点击“停止录制并保存”")
                return

        session = self.session
        session_id = self.page_session_id
        page_url = self.collector.page_url if self.collector else ""
        page_title = self.collector.page_title if self.collector else ""
        outdir = self._task_dir(page_url or "http://local")
        name = safe_filename(f"录制_{page_title or '页面视频'}", 60)
        dest = outdir / f"{name}.mp4"
        fps = int(self.fps_combo.currentData() or 0)
        seconds = float(self.record_spin.value())
        output_format = self.media_format_combo.currentData() or "original"

        def work(task: Task) -> Path:
            return record_page(
                session,
                session_id,
                dest,
                fps=fps,
                output_format=output_format,
                media_index=media_index,
                duration=seconds,
                progress=self._progress_reporter(task),
                status=self._status_reporter(task),
                cancel=task.cancel,
            )

        self.tasks.submit(
            f"录制 · {page_title[:40] or '页面视频'}",
            "record",
            work,
            source=page_url or "http://local",
            page_url=page_url,
        )
        self.notice.emit("录制任务已入队，启动成功后任务状态会显示录制中。请保持网页媒体播放。")

    def _scan_images(self) -> None:
        if not (self.session and self.page_session_id):
            self.notice.emit("请先开始捕捉")
            return
        session, sid = self.session, self.page_session_id
        page_url = self.collector.page_url if self.collector else ""
        def accept(items):
            if sid == self.page_session_id and self.collector and self.collector.page_url == page_url:
                self._choose_images(items)
        self._background("scan-images", lambda: session.evaluate(sid, "window.__RG_SCAN_IMAGES__ ? window.__RG_SCAN_IMAGES__() : []"), accept)

    def _choose_images(self, items):
        if not items:
            self.notice.emit("当前页面没有扫描到图片")
            return

        session, sid = self.session, self.page_session_id
        page_url = self.collector.page_url if self.collector else ""
        def image_headers(url):
            headers = {"User-Agent": UA, "Referer":page_url}
            if session and session.alive:
                headers["Cookie"] = session.cookie_header(url)
            return headers
        dialog = ImagePicker(items,image_headers,self.min_w_spin.value(),self.min_h_spin.value(),self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if sid != self.page_session_id or not self.collector or self.collector.page_url != page_url:
            self.notice.emit("网页已改变，请重新扫描图片。")
            return
        items = dialog.selected_images()
        if not items:
            return
        outdir = self._task_dir(page_url or "http://local") / ("images_" + uuid.uuid4().hex[:8])
        min_w = dialog.min_w.value()
        min_h = dialog.min_h.value()
        resize_w = self.resize_w_spin.value()
        resize_h = self.resize_h_spin.value()
        image_format = self.image_format_combo.currentData() or "original"

        def work(task: Task) -> Path:
            ok, skipped = download_images(
                items,
                outdir,
                headers_for=image_headers,
                min_width=min_w,
                min_height=min_h,
                image_format=image_format,
                resize_width=resize_w,
                resize_height=resize_h,
                progress=self._progress_reporter(task),
                cancel=task.cancel,
            )
            task.message = f"成功 {ok}，跳过 {skipped}"
            return outdir

        self.tasks.submit(
            f"页面图片 ×{len(items)}",
            "images",
            work,
            source=page_url or "http://local",
            page_url=page_url,
        )

    def _save_text(self) -> None:
        if not (self.session and self.page_session_id):
            self.notice.emit("请先开始捕捉")
            return
        session, sid = self.session, self.page_session_id
        def accept(raw):
            if sid == self.page_session_id:
                self._enqueue_text(json.loads(raw) if raw else {})
        self._background("page-text", lambda: session.evaluate(sid, "window.__RG_PAGE__ ? window.__RG_PAGE__() : '{}'", timeout=30), accept)

    def _enqueue_text(self, page):
        if not page.get("html"):
            self.notice.emit("没有拿到页面内容")
            return
        outdir = self._task_dir(page.get("url", ""))
        title = safe_filename(page.get("title") or "网页正文", 60)

        def work(task: Task) -> Path:
            return save_markdown(page, outdir)

        self.tasks.submit(title, "text", work, source=page.get("url", ""), page_url=page.get("url", ""))

    # ---------------- 任务 ----------------
    def _on_task_update(self, task: Task) -> None:
        if self._audit_task_status.get(task.id)!=task.status:
            self._audit_task_status[task.id]=task.status
            self.audit.record("system","task."+task.kind,task.status,{"id":task.id,"title":task.title,"source":task.source,"page_url":task.page_url,"output":task.output,"message":task.message})
        self.task_objects[task.id] = task
        if hasattr(self, "history_timer") and not self.history_timer.isActive():
            self.history_timer.start()
        row = self.task_rows.get(task.id)
        if row is None:
            row = self.task_table.rowCount()
            self.task_table.insertRow(row)
            self.task_rows[task.id] = row
            name_item = QTableWidgetItem(task.title)
            name_item.setData(Qt.ItemDataRole.UserRole, task.id)
            self.task_table.setItem(row, 0, name_item)
            self.task_table.setItem(row, 1, QTableWidgetItem(TASK_KIND_LABEL.get(task.kind, task.kind)))
            self.task_table.setItem(row, 2, QTableWidgetItem(""))
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setTextVisible(True)
            bar.setFormat("排队")
            self.task_table.setCellWidget(row, 3, bar)
            self.task_bars[task.id] = bar

        status_text = {
            "queued": "排队",
            "running": "进行中",
            "done": "完成",
            "failed": "失败",
            "cancelled": "已取消",
        }.get(task.status, task.status)
        if task.status == "failed" and task.message:
            status_text = f"失败 · {task.message[:60]}"
        status_item = self.task_table.item(row, 2)
        status_item.setText(status_text)
        status_item.setForeground(
            QColor(
                {
                    "queued": "#8b94a3",
                    "running": "#3b82f6",
                    "done": "#10b981",
                    "failed": "#ef4444",
                    "cancelled": "#8b94a3",
                }.get(task.status, "#8b94a3")
            )
        )

        bar = self.task_bars.get(task.id)
        if bar is not None:
            percent = max(0, min(100, int(round(task.progress * 100))))
            bar.setRange(0, 0 if task.status == "running" and task.progress == 0 else 100)
            if task.status == "done":
                bar.setValue(100)
                bar.setFormat("完成")
            elif task.status == "failed":
                bar.setValue(percent)
                bar.setFormat("失败")
            elif task.status == "cancelled":
                bar.setValue(percent)
                bar.setFormat("已取消")
            elif task.status == "queued":
                bar.setValue(0)
                bar.setFormat("排队")
            else:
                bar.setValue(percent)
                bar.setFormat(task.message or f"{percent}%")

        self._sync_actions()
        if task.status == "done" and task.output:
            self.task_table.item(row, 0).setToolTip(task.output)
            if task.id not in self.registered_tasks:
                self.registered_tasks.add(task.id)
                self._register_output(task)

    # ---------------- 素材库 ----------------
    def _register_output(self, task: Task) -> None:
        """任务产物写入素材库并生成缩略图（后台线程，避免卡界面）。"""
        raw = (task.output or "").strip()
        if not raw:
            return
        path = Path(raw)
        if not path.exists():
            return
        kind = {"record": "video", "page": "video", "text": "text", "images": "folder"}.get(
            task.kind, task.kind
        )
        if path.is_dir():
            kind = "folder"
        if path.suffix.lower() in {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus"}:
            kind = "audio"
        source = task.source or ""
        self._library_pending += 1

        def work() -> None:
            try:
                if source:
                    dupes = self.library.find_by_source(source)
                    if dupes:
                        self.notice.emit(f"提示：素材库已有 {len(dupes)} 项来自同一页面，可能是重复下载")
                tags = self._auto_tags(kind, path, source)
                entry = self.library.add(path, kind=kind, title=path.name, source=source, tags=tags, page_url=task.page_url)
                self.library.ensure_thumb(entry)
                if task.kind == "images" and path.is_dir():
                    records=[]
                    for report in path.glob("图片结果*.json"):
                        for result in json.loads(report.read_text(encoding="utf-8")):
                            if result.get("status")=="done":
                                image=Path(result["path"])
                                if image.is_file():
                                    records.append(dict(path=image,kind="image",source=source,page_url=task.page_url,
                                                        tags=self._auto_tags("image",image,source)))
                    self.library.add_many(records)
                self.library_changed.emit()
            except Exception:
                logger.exception("写入素材库失败")
                self.notice.emit("文件已保存，但素材库归档失败，请检查输出目录与日志。")
            finally:
                self.registration_finished.emit()

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _auto_tags(kind: str, path: Path, source: str) -> list[str]:
        """自动标签：类型 + 来源站点 + 扩展名，供搜索使用。"""
        kind_tag = {
            "video": "视频",
            "audio": "音频",
            "image": "图片",
            "text": "正文",
            "folder": "文件夹",
        }.get(kind, "文件")
        tags = [kind_tag]
        site = site_name(source) if source else ""
        if site and site != "其他":
            tags.append(site)
        suffix = path.suffix.lower().lstrip(".")
        if suffix and path.is_file():
            tags.append(suffix)
        return tags

    def _warm_thumbs(self):
        self.library_changed.emit()

    def _refresh_library(self, reset=False) -> None:
        kind_label = {
            "video": "视频",
            "audio": "音频",
            "image": "图片",
            "text": "正文",
            "folder": "文件夹",
        }
        query = self.library_search.text() if hasattr(self, "library_search") else ""
        kind = self.library_kind.currentData() if hasattr(self, "library_kind") else ""
        selected = {e["id"] for e in self._selected_library_entries()}
        if reset:
            self._library_page = 0
        result = self.library.page(query,kind or "",self._library_page,
                                   self.library_page_size.currentData() or 60,self.library_sort.currentData() or "recent")
        self._library_page = result["page"]
        items = result["items"]
        self._library_visible_ids = [e["id"] for e in items]
        all_count = result["total"]
        self.library_page_label.setText(f"第 {result['page']+1} / {result['pages']} 页")
        self.library_prev.setEnabled(result["page"] > 0)
        self.library_next.setEnabled(result["page"]+1 < result["pages"])
        self.library_table.setUpdatesEnabled(False)
        self.library_wall.setUpdatesEnabled(False)
        self.library_table.setRowCount(0)
        self.library_wall.clear()
        self.library_rows = {}
        for entry in items:
            row = self.library_table.rowCount()
            self.library_table.insertRow(row)
            entry_id = str(entry.get("id", ""))
            self.library_rows[entry_id] = row

            thumb_item = QTableWidgetItem("")
            thumb = entry.get("thumb") or ""
            if thumb and Path(thumb).exists():
                pixmap = QPixmap(thumb)
                if not pixmap.isNull():
                    thumb_item.setIcon(QIcon(pixmap))
            self.library_table.setItem(row, 0, thumb_item)

            name_item = QTableWidgetItem(entry.get("name") or Path(entry.get("path", "")).name)
            name_item.setData(Qt.ItemDataRole.UserRole, entry_id)
            name_item.setToolTip(entry.get("path", ""))
            self.library_table.setItem(row, 1, name_item)
            type_text = kind_label.get(entry.get("kind", ""), "文件")
            self.library_table.setItem(row, 2, QTableWidgetItem(type_text))
            tags = entry.get("tags") or []
            tag_item = QTableWidgetItem(" · ".join(str(tag) for tag in tags))
            tag_item.setToolTip(entry.get("source", "") or "无来源记录")
            self.library_table.setItem(row, 3, tag_item)
            self.library_table.setItem(row, 4, QTableWidgetItem(human_size(int(entry.get("size") or 0))))
            created = datetime.datetime.fromtimestamp(float(entry.get("created") or 0))
            self.library_table.setItem(row, 5, QTableWidgetItem(created.strftime("%m-%d %H:%M")))
            missing = entry.get("missing")
            state = QTableWidgetItem("待检查" if missing is None else ("文件失效" if missing else "可用"))
            if missing:
                state.setForeground(QColor("#ef4444"))
            state.setToolTip("后台检查结果；可点击“检查本页文件”刷新。")
            self.library_table.setItem(row,6,state)

            wall_item = QListWidgetItem(self._wall_icon(entry, type_text), self._wall_text(entry))
            wall_item.setData(Qt.ItemDataRole.UserRole, entry_id)
            wall_item.setToolTip(entry.get("path", ""))
            if missing:
                wall_item.setText(wall_item.text()+"\n文件失效")
            self.library_wall.addItem(wall_item)
            if entry_id in selected:
                self.library_table.selectionModel().select(self.library_table.model().index(row,0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                wall_item.setSelected(True)
        self.library_table.setUpdatesEnabled(True)
        self.library_wall.setUpdatesEnabled(True)
        self._queue_library_files(items)
        self._queue_library_thumbs(items)
        if query or kind:
            self.library_count.setText(f"本页 {len(items)} · 匹配 {result['matched']} / 总库 {all_count} 项")
        else:
            self.library_count.setText(f"本页 {len(items)} / 总库 {all_count} 项")

    @staticmethod
    def _wall_text(entry: dict) -> str:
        name = entry.get("name") or Path(entry.get("path", "")).name
        return name if len(name) <= 22 else name[:21] + "…"

    def _wall_icon(self, entry: dict, label: str) -> QIcon:
        thumb = entry.get("thumb") or ""
        if thumb and Path(thumb).exists():
            pixmap = QPixmap(thumb)
            if not pixmap.isNull():
                return QIcon(pixmap)
        mode = str(self.settings.get("theme", "dark"))
        background, foreground = placeholder_colors(mode)
        pixmap = QPixmap(140, 96)
        pixmap.fill(QColor(background))
        painter = QPainter(pixmap)
        painter.setPen(QColor(foreground))
        font = painter.font()
        font.setPointSize(11)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, label)
        painter.end()
        return QIcon(pixmap)

    def _toggle_library_view(self, checked: bool) -> None:
        self.library_stack.setCurrentIndex(1 if checked else 0)
        self.library_view_btn.setText("列表视图" if checked else "缩略图墙")

    def _preview_library_item(self) -> None:
        entry = self._selected_library_entry()
        if not entry:
            self.notice.emit("请先在素材库里选中一项")
            return
        path = Path(entry.get("path", ""))
        dialog = QDialog(self)
        dialog.setWindowTitle(entry.get("name") or path.name or "素材预览")
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        preview = QLabel()
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap(str(path)) if path.is_file() else QPixmap()
        if pixmap.isNull():
            thumb = entry.get("thumb") or ""
            if thumb:
                pixmap = QPixmap(thumb)
        if not pixmap.isNull():
            preview.setPixmap(
                pixmap.scaled(
                    720,
                    470,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            preview.setText("该文件无法直接预览，可打开文件查看")
        layout.addWidget(preview, 1)

        row = QHBoxLayout()
        open_btn = QPushButton("打开文件")
        open_btn.clicked.connect(lambda: self._open_library_item())
        folder_btn = QPushButton("打开所在文件夹")
        folder_btn.clicked.connect(lambda: self._open_library_folder())
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dialog.accept)
        for button in (open_btn, folder_btn):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(close_btn)
        layout.addLayout(row)
        dialog.exec()

    def _selected_library_entries(self) -> list[dict]:
        if self.library_stack.currentIndex()==1:
            ids=[str(item.data(Qt.ItemDataRole.UserRole)) for item in self.library_wall.selectedItems()]
        else:
            rows=sorted({index.row() for index in self.library_table.selectionModel().selectedRows()})
            ids=[str(self.library_table.item(row,1).data(Qt.ItemDataRole.UserRole)) for row in rows if self.library_table.item(row,1)]
        return self.library.get_many(ids)

    def _selected_library_entry(self) -> dict | None:
        entries = self._selected_library_entries()
        return entries[0] if entries else None

    def _open_library_item(self) -> None:
        entry = self._selected_library_entry()
        if not entry:
            self.notice.emit("请先在素材库里选中一项")
            return
        path = Path(entry.get("path", ""))
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"文件已被移动或删除：\n{path}")
            return
        try:
            os.startfile(str(path))  # noqa: S606
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def _open_library_folder(self) -> None:
        entry = self._selected_library_entry()
        if not entry:
            self.notice.emit("请先在素材库里选中一项")
            return
        path = Path(entry.get("path", ""))
        folder = path if path.is_dir() else path.parent
        try:
            os.startfile(str(folder))  # noqa: S606
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def _remove_library_entry(self) -> None:
        entries = self._selected_library_entries()
        if not entries:
            self.notice.emit("请先在素材库里选中一项")
            return
        ids=[str(entry.get("id")) for entry in entries]
        self._background("remove-library",lambda:self.library.remove_many(ids),
                         lambda _:self._library_action_done("已移除选中记录，磁盘文件仍保留。"))

    @staticmethod
    def _video_entries(entries: list[dict]) -> list[dict]:
        return [
            entry
            for entry in entries
            if Path(entry.get("path", "")).is_file()
            and Path(entry.get("path", "")).suffix.lower() in VIDEO_SUFFIXES
        ]

    def _split_scene(self) -> None:
        entry = self._selected_library_entry()
        if not entry:
            self.notice.emit("请先在素材库里选中一段视频")
            return
        path = Path(entry.get("path", ""))
        if not self._video_entries([entry]):
            self.notice.emit("镜头切分只支持本地视频文件")
            return
        outdir = path.parent / f"{path.stem}_scenes"
        threshold = float(self.scene_spin.value())

        def work(task: Task) -> Path:
            return split_scenes(
                path,
                outdir,
                threshold=threshold,
                progress=self._progress_reporter(task),
                status=self._status_reporter(task),
                cancel=task.cancel,
            )

        self.tasks.submit(f"镜头切分 · {path.name[:40]}", "scene", work, source=str(path))
        self.notice.emit(f"已开始切分：{path.name}")

    def _extract_audio(self) -> None:
        entries = self._video_entries(self._selected_library_entries())
        if not entries:
            self.notice.emit("请先在素材库里选中视频（可多选）")
            return
        for entry in entries:
            source = Path(entry.get("path", ""))
            dest = source.with_name(f"{source.stem}_音频.m4a")

            def work(task: Task, src: Path = source, out: Path = dest) -> Path:
                result = extract_audio(
                    src,
                    out,
                    cancel=task.cancel,
                    status=self._status_reporter(task),
                )
                task.message = "音轨已提取"
                return result

            self.tasks.submit(f"提取音频 · {source.name[:36]}", "audio", work, source=str(source))
        self.notice.emit(f"已加入 {len(entries)} 个提取音频任务")

    def _rename_selected(self) -> None:
        entries = [
            entry for entry in self._selected_library_entries() if not entry.get("folder")
        ]
        if not entries:
            self.notice.emit("请先在素材库里选中要重命名的文件（可多选）")
            return
        base, ok = QInputDialog.getText(self, "批量重命名", "前缀名称（自动追加 01、02…）：")
        if not ok:
            return
        if not base.strip():
            self.notice.emit("前缀名称不能为空")
            return
        stem = safe_filename(base.strip(), 40)
        if not stem:
            self.notice.emit("前缀名称不能为空")
            return
        preview = "\n".join(f"{entry.get('name','')} → {stem}_{i:02d}{Path(entry['path']).suffix}" for i,entry in enumerate(entries,1))
        if QMessageBox.question(self, "确认重命名", preview[:2000]) != QMessageBox.StandardButton.Yes:
            return
        def work():
            failures=[]
            for index,entry in enumerate(entries,1):
                try:
                    self.library.rename_file(str(entry["id"]),f"{stem}_{index:02d}")
                except Exception as exc:
                    failures.append(f"{Path(entry['path']).name}: {exc}")
            return failures
        def accept(failures):
            self._refresh_library()
            if failures:
                QMessageBox.warning(self,"部分重命名失败","\n".join(failures[:8]))
            else:
                self.notice.emit(f"已重命名 {len(entries)} 个文件")
        self._background("rename-library",work,accept)

    def _export_edl(self) -> None:
        entries = self._video_entries(self._selected_library_entries())
        if not entries:
            self.notice.emit("请先在素材库里选中视频（可多选）")
            return
        dest, _filter = QFileDialog.getSaveFileName(
            self, "导出 EDL", str(self._output_dir() / "素材时间线.edl"), "EDL (*.edl)"
        )
        if not dest:
            return
        paths = [entry.get("path", "") for entry in entries]
        fps = int(self.timeline_fps.currentData())

        def work(task: Task) -> Path:
            result = write_edl(paths, Path(dest), fps=fps)
            task.message = f"{len(paths)} 段"
            return result

        self.tasks.submit("导出 EDL", "export", work)
        self.notice.emit("EDL 导出任务已加入")

    def _export_fcpxml(self) -> None:
        entries = self._video_entries(self._selected_library_entries())
        if not entries:
            self.notice.emit("请先在素材库里选中视频（可多选）")
            return
        dest, _filter = QFileDialog.getSaveFileName(
            self, "导出 FCPXML", str(self._output_dir() / "素材时间线.fcpxml"), "FCPXML (*.fcpxml)"
        )
        if not dest:
            return
        paths = [entry.get("path", "") for entry in entries]
        fps = int(self.timeline_fps.currentData())

        def work(task: Task) -> Path:
            result = write_fcpxml(paths, Path(dest), fps=fps)
            task.message = f"{len(paths)} 段"
            return result

        self.tasks.submit("导出 FCPXML", "export", work)
        self.notice.emit("FCPXML 导出任务已加入")

    def _pack_selected(self) -> None:
        entries = self._selected_library_entries()
        if not entries:
            self.notice.emit("请先在素材库里选中要打包的素材")
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
        dest, _filter = QFileDialog.getSaveFileName(
            self, "打包素材", str(self._output_dir() / f"素材打包_{stamp}.zip"), "ZIP (*.zip)"
        )
        if not dest:
            return
        paths = [entry.get("path", "") for entry in entries]

        def work(task: Task) -> Path:
            result = pack_zip(paths, Path(dest), cancel=task.cancel)
            task.message = f"{len(paths)} 项"
            return result

        self.tasks.submit(f"打包 {len(paths)} 项", "pack", work)

    def _cancel_tasks(self) -> None:
        for index in self.task_table.selectionModel().selectedRows():
            item = self.task_table.item(index.row(), 0)
            task_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            task = self.task_objects.get(task_id) if task_id else None
            if task and task.kind != "record":
                task.cancel.set()
            elif task:
                self.notice.emit("录制请使用“停止录制并保存”按钮。")

    def _retry_tasks(self) -> None:
        retried = 0
        for index in self.task_table.selectionModel().selectedRows():
            item = self.task_table.item(index.row(), 0)
            task_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            task = self.task_objects.get(task_id) if task_id else None
            if not task or task.work is None:
                continue
            if task.status not in ("failed", "cancelled"):
                continue
            self.tasks.submit(task.title, task.kind, task.work, source=task.source, page_url=task.page_url)
            retried += 1
        if retried:
            self.notice.emit(f"已重新加入 {retried} 个任务")
        else:
            self.notice.emit("请选择本次运行中失败或取消的任务；历史任务请重新选择来源创建。")

    def _open_output(self) -> None:
        target = self._output_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # noqa: S606
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    # ---------------- 规则 ----------------
    def _refresh_rules(self) -> None:
        self.rule_table.blockSignals(True)
        self.rule_table.setRowCount(0)
        for rule in self.rules.rules():
            row = self.rule_table.rowCount()
            self.rule_table.insertRow(row)
            enabled_item = QTableWidgetItem("")
            enabled_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            enabled_item.setCheckState(
                Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked
            )
            self.rule_table.setItem(row, 0, enabled_item)
            name_item = QTableWidgetItem(rule.name or "未命名规则")
            name_item.setData(Qt.ItemDataRole.UserRole, rule.id)
            self.rule_table.setItem(row, 1, name_item)
            self.rule_table.setItem(row, 2, QTableWidgetItem(RULE_KIND_LABEL.get(rule.kind, rule.kind)))
            self.rule_table.setItem(row, 3, QTableWidgetItem(rule.pattern or "任意"))
            self.rule_table.setItem(
                row, 4, QTableWidgetItem(RULE_ACTION_LABEL.get(rule.action, rule.action))
            )
        self.rule_table.blockSignals(False)
        self.rule_count.setText(f"{len(self.rules.rules())} 条")

    def _on_rule_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        name_item = self.rule_table.item(item.row(), 1)
        rule_id = str(name_item.data(Qt.ItemDataRole.UserRole)) if name_item else ""
        if not rule_id:
            return
        self.rules.set_enabled(rule_id, item.checkState() == Qt.CheckState.Checked)

    def _selected_rule_id(self) -> str:
        row = self.rule_table.currentRow()
        if row < 0:
            return ""
        item = self.rule_table.item(row, 1)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    def _add_rule(self) -> None:
        rule = self._rule_dialog()
        if rule is None:
            return
        self.rules.add(rule)
        self._refresh_rules()
        self.notice.emit(f"已添加规则「{rule.name}」")

    def _rule_dialog(self) -> Rule | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("新建下载规则")
        form = QFormLayout(dialog)

        name_edit = QLineEdit()
        name_edit.setPlaceholderText("留空时按关键词命名")
        kind_combo = QComboBox()
        for label, value in [("任意类型", ""), ("视频", "video"), ("音频", "audio"), ("图片", "image")]:
            kind_combo.addItem(label, value)
        pattern_edit = QLineEdit()
        pattern_edit.setPlaceholderText("如 bilibili.com 或 .m3u8，留空为任意")
        size_spin = QSpinBox()
        size_spin.setRange(0, 20000)
        size_spin.setSpecialValueText("不限")
        size_spin.setSuffix(" MB")
        action_combo = QComboBox()
        action_combo.addItem("自动下载", "auto")
        action_combo.addItem("仅提醒", "notify")
        action_combo.setCurrentIndex(1)
        size_spin.setToolTip("设置最小大小后，大小未知的资源不会命中此规则。")

        form.addRow("规则名称", name_edit)
        form.addRow("资源类型", kind_combo)
        form.addRow("匹配关键词", pattern_edit)
        form.addRow("最小大小", size_spin)
        form.addRow("命中动作", action_combo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        name = name_edit.text().strip()
        pattern = pattern_edit.text().strip()
        if not name:
            name = pattern or RULE_KIND_LABEL.get(kind_combo.currentData(), "") or "自动规则"
        return Rule(
            name=name,
            enabled=True,
            kind=kind_combo.currentData() or "",
            pattern=pattern,
            min_size=int(size_spin.value()) * 1024 * 1024,
            action=action_combo.currentData() or "auto",
        )

    def _remove_rule(self) -> None:
        rule_id = self._selected_rule_id()
        if not rule_id:
            self.notice.emit("请先选中一条规则")
            return
        self.rules.remove(rule_id)
        self._refresh_rules()
        self.notice.emit("已删除规则")

    def _move_rule(self, delta: int) -> None:
        rule_id = self._selected_rule_id()
        if not rule_id:
            self.notice.emit("请先选中一条规则")
            return
        self.rules.move(rule_id, delta)
        self._refresh_rules()

    # ---------------- 主题 ----------------
    def _update_theme_button(self) -> None:
        mode = str(self.settings.get("theme", "dark"))
        self.theme_btn.setText("浅色主题" if mode == "dark" else "深色主题")

    def _toggle_theme(self) -> None:
        mode = "light" if str(self.settings.get("theme", "dark")) == "dark" else "dark"
        self.settings["theme"] = mode
        save_settings(self.settings)
        apply_theme(QApplication.instance(), mode)
        self._update_theme_button()
        self._refresh_library()
        self.notice.emit("已切换到" + ("浅色主题" if mode == "light" else "深色主题"))

    # ---------------- 收尾 ----------------
    def _persist(self) -> None:
        self.settings.update(
            {
                "output_dir": self.output_edit.text().strip(),
                "workers": self.workers_spin.value(),
                "video_quality": self.quality_combo.currentData(),
                "audio_format": self.audio_combo.currentData(),
                "image_min_width": self.min_w_spin.value(),
                "image_min_height": self.min_h_spin.value(),
                "image_format": self.image_format_combo.currentData(),
                "prefer_avc": self.codec_combo.currentData(),
                "record_fps": self.fps_combo.currentData(),
                "record_seconds": self.record_spin.value(),
                "scene_threshold": self.scene_spin.value(),
                "timeline_fps": self.timeline_fps.currentData(),
                "media_output_format":self.media_format_combo.currentData(),
                "image_resize_width":self.resize_w_spin.value(),
                "image_resize_height":self.resize_h_spin.value(),
                "library_page_size":self.library_page_size.currentData(),
                "library_sort":self.library_sort.currentData(),
                "download_subtitles": self.subtitle_check.isChecked(),
                "daily_browser":self.daily_mode.isChecked(),
                "bilibili_danmaku": self.danmaku_check.isChecked(),
            }
        )
        save_settings(self.settings)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closing and (not self.tasks.idle() or self._library_pending or self._library_writing() or (self.automation and self.automation.busy_count())):
            self._closing = True
            self.centralWidget().setEnabled(False)
            self.tasks.shutdown()
            if self.automation:self.automation.cancel_all()
            self.notice.emit("正在停止任务、保存录制与素材记录，完成后自动退出…")
        if self._closing and (not self.tasks.idle() or self._library_pending or self._library_writing() or (self.automation and self.automation.busy_count())):
            event.ignore()
            QTimer.singleShot(300, self.close)
            return
        self._closing = True
        self.history_timer.stop()
        self.cookie_timer.stop()
        if self.automation:
            self.automation.close()
        QApplication.instance().removeEventFilter(self.human_audit_filter)
        self.audit.record("system","app.close")
        self._save_task_history()
        self._persist()
        self.page_timer.stop()
        self.hook_timer.stop()
        self.tasks.shutdown()
        if self.session:
            if self.page_session_id:
                try:self.session.evaluate(self.page_session_id,"window.__rgVisualStop?.()",timeout=.7)
                except Exception:pass
            self._reset_visual()
            self.session.close()
        if self.bridge:self.bridge.close()
        super().closeEvent(event)

    def _show_notice(self, text):
        self.audit.record("system","ui.notice",details={"message":text})
        self.statusBar().showMessage(text, 10000)
        self.feedback_label.setText(text)

    def _save_task_history(self):
        try:
            save_history(self.history_path, self.task_objects.values())
        except Exception as exc:
            self.notice.emit(f"任务历史保存失败：{exc}")

    def _registration_finished(self):
        self._library_pending = max(0, self._library_pending - 1)

    def _sync_actions(self):
        if not hasattr(self, "download_btn"):
            return
        connected = bool(self.session and self.session.alive)
        attached = connected and bool(self.page_session_id)
        recording = any(t.kind == "record" and t.status in ("queued", "running") for t in self.task_objects.values())
        self.catch_btn.setEnabled(connected and bool(self.pages) and not recording and "attach" not in self._busy_operations)
        self.page_combo.setEnabled(not recording and "attach" not in self._busy_operations)
        self.open_url_btn.setEnabled(connected and not recording)
        self.page_btn.setEnabled(connected and bool(self.pages))
        self.record_btn.setEnabled(attached and not recording)
        self.visual_btn.setEnabled(connected and bool(self.pages) and not recording and "attach" not in self._busy_operations)
        self.images_btn.setEnabled(attached)
        self.text_btn.setEnabled(attached)
        self.stop_record_btn.setEnabled(recording)
        selected = self._selected_resources()
        self.download_btn.setEnabled(bool(selected))
        self.download_btn.setText(f"下载选中 {len(selected)} 项" if selected else "下载选中")
        record_task = next((t for t in self.task_objects.values() if t.kind == "record" and t.status in ("queued", "running")), None)
        record_state = "录制任务等待启动"
        if record_task and record_task.status == "running":
            record_state = record_task.message or "正在启动录制"
        state = record_state if recording else ("捕捉中" if attached else ("已连接 · 请选择网页并开始捕捉" if connected else "未连接 · 请先启动浏览器"))
        self.connection_label.setText(state)
        if connected and not self.pages:
            counts=getattr(self.session,'target_counts',{})
            hint="请在原浏览器打开网页，或使用软件‘打开网页’；内部新标签页不能捕捉。" if getattr(self.session,'kind','cdp')=='extension' else "此调试会话不代表其他日常窗口，请连接日常浏览器扩展，或在该会话打开网页。"
            self.connection_label.setText(self._pages_error or f"通道在线，但可捕捉网页为 0（内部页面 {counts.get('internal',0)} 个）。"+hint)
        if not connected and self.daily_mode.isChecked():self.connection_label.setText("日常浏览器尚未接入 · 请安装并配对扩展；浏览器开着不等于捕捉连接已经建立。")
        if connected:
            prefix="日常浏览器扩展" if getattr(self.session,'kind','cdp')=='extension' else "调试端口连接"
            self.connection_label.setText(prefix+" · "+self.connection_label.text())

    def _selection_changed(self):
        items = self._selected_resources()
        if items:
            r = items[0]
            route = "需页面录制" if r.note == "blob" else ("流下载，可裁切 / 转码" if r.is_stream else "下载后按右侧设置裁切 / 转码")
            if r.note in ("page","track"):
                route="通过页面解析获取完整视频并合并音轨，点击下载选中或主下载按钮"
            if r.kind == "image":
                route = "原图下载；批量图片入口提供尺寸过滤、缩放和格式转换"
            self.resource_detail.setText(f"已选 {len(items)} 项 · {route}\n{r.url}")
        else:
            self.resource_detail.setText("请选择素材查看详情。资源名称、大小与发现方式显示在列表中；未知大小不会命中最小大小规则。")
        self._preview_url = items[0].url if items and items[0].kind == "image" else ""
        self._load_resource_preview()
        self._sync_actions()

    def _stop_recording(self):
        for task in self.task_objects.values():
            if task.kind == "record" and task.status in ("queued", "running"):
                task.cancel.set()
        self.notice.emit("已请求停止：未开始的录制会取消，进行中的录制将保存。请等待转码完成。")

    def _task_details(self):
        rows = self.task_table.selectionModel().selectedRows()
        if not rows:
            self.notice.emit("请先选择一个任务")
            return
        key = self.task_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        task = self.task_objects[key]
        dialog = QMessageBox(self)
        dialog.setWindowTitle("任务详情")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"{task.title}\n状态：{task.status}\n{task.message}")
        dialog.setDetailedText(f"来源：{task.source}\n产物：{task.output}\n{task.message}")
        if task.output and Path(task.output).exists():
            button = dialog.addButton("打开所在目录", QMessageBox.ButtonRole.ActionRole)
            button.clicked.connect(lambda: os.startfile(str(Path(task.output).parent)))
        dialog.exec()

    def _background(self, key, work, accept):
        if key in self._busy_operations or self._closing:
            return
        self._busy_operations.add(key)
        def run():
            try:
                value, error = work(), None
            except Exception as exc:
                value, error = None, str(exc)
            self.background_result.emit((key, accept, value, error))
        threading.Thread(target=run, daemon=True).start()

    def _finish_background(self, result):
        key, accept, value, error = result
        self._busy_operations.discard(key)
        self._sync_actions()
        if self._closing:
            return
        if error:
            if key=="visual-start":self._reset_visual()
            if key == "attach":
                self._parse_after_attach=False
                self._visual_after_attach=False
                self._reset_visual()
                self.catch_btn.setChecked(False)
            if key not in ("pages", "hook"):
                self.notice.emit(error)
        else:
            try:
                accept(value)
            except Exception as exc:
                logger.exception("后台结果处理失败")
                self.notice.emit(f"处理结果失败：{exc}")

    def _choose_browser(self):
        filename, _ = QFileDialog.getOpenFileName(self, "选择 Chromium 浏览器程序", "", "浏览器 (*.exe)")
        if filename:
            key = "custom_" + uuid.uuid5(uuid.NAMESPACE_URL, filename.lower()).hex[:12]
            info = BrowserInfo(key, Path(filename).stem, filename)
            self.browsers.append(info)
            self.browser_combo.addItem(info.name, info.key)
            self.browser_combo.setCurrentIndex(self.browser_combo.count()-1)
            self.settings["custom_browser_path"] = filename

    def _set_browser_choices(self, found):
        custom = self.settings.get("custom_browser_path", "")
        if custom and Path(custom).is_file():
            key = "custom_" + uuid.uuid5(uuid.NAMESPACE_URL, custom.lower()).hex[:12]
            found.append(BrowserInfo(key, Path(custom).stem, custom))
        by_path = {str(Path(b.path)).lower(): b for b in found + self.browsers}
        self.browsers = list(by_path.values())
        self.browser_combo.clear()
        if not self.browsers:
            self.browser_combo.addItem("未检测到浏览器", None)
            self.notice.emit("未检测到浏览器，请点击“指定浏览器”选择 Chrome / Edge 等程序。")
        else:
            for info in self.browsers:
                self.browser_combo.addItem(info.name, info.key)
            index = self.browser_combo.findData(self.settings.get("browser_key") or default_browser_key())
            self.browser_combo.setCurrentIndex(max(0, index))
            self.notice.emit("请选择日常浏览器并配对扩展；只有关闭‘使用日常浏览器’时才使用独立调试工作区。")

    def _open_url(self):
        url = self.address_edit.text().strip()
        if not url.startswith(("http://", "https://")):
            self.notice.emit("请输入以 http:// 或 https:// 开头的网址")
            return
        if self.session and self.session.alive:
            session = self.session
            self._background("open-url", lambda: session.client.send("Target.createTarget", {"url": url}), lambda _: self._refresh_pages())

    def _processing_options(self):
        start = parse_timecode(self.start_edit.text())
        end = parse_timecode(self.end_edit.text())
        if self.end_edit.text().strip() and end <= start:
            raise ValueError("终点必须晚于起点")
        return ProcessingOptions(start,end,self.media_format_combo.currentData() or "original",
                                 int(self.fps_combo.currentData() or 0))

    def _load_resource_preview(self):
        url = self._preview_url
        self.resource_preview.clear()
        if not url:
            self.resource_preview.setText("图片可显示预览\n音视频可下载后预览")
            return
        def show(value):
            if self._preview_url != url:
                self._load_resource_preview()
                return
            if value.get("error"):
                self.resource_preview.setText("预览不可用\n仍可下载原图")
                self.resource_preview.setToolTip(value["error"])
                return
            pixmap = QPixmap()
            pixmap.loadFromData(value["data"])
            self.resource_preview.setPixmap(pixmap.scaled(180,105,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
            self.resource_preview.setToolTip(f"{value['width']}×{value['height']}")
        if url in self._preview_cache:
            show(self._preview_cache[url])
            return
        self.resource_preview.setText("正在加载图片预览…")
        session = self.session
        r = self.resources.get(url)
        referer = r.page_url if r else ""
        def work():
            try:
                headers = {"Referer":referer}
                if session and session.alive:
                    headers["Cookie"] = session.cookie_header(url)
                return fetch_image_preview(url,headers)
            except Exception as exc:
                return {"error":str(exc)}
        def accept(value):
            if not value.get("error"):
                self._preview_cache[url] = value
            while len(self._preview_cache) > 32:
                self._preview_cache.pop(next(iter(self._preview_cache)))
            show(value)
        self._background("resource-preview",work,accept)

    def _processing_reporter(self, task):
        def report(text):
            task.progress = 0.0
            task.message = text
            self.tasks.notify(task)
        return report

    def _library_controls_changed(self,*args):
        self._library_page = 0
        if hasattr(self,"library_filter_timer"):
            self.library_filter_timer.start()

    def _change_library_page(self,delta):
        self._library_page = max(0,self._library_page+delta)
        self._refresh_library()

    def _queue_library_thumbs(self,items):
        if "library-thumbs" in self._busy_operations:
            return
        pending=[]
        for entry in items:
            key=(entry["id"],entry.get("size",0),entry.get("mtime",0))
            if not entry.get("thumb") and entry.get("kind") in ("image","video") and key not in self._thumb_attempted:
                self._thumb_attempted.add(key)
                pending.append(entry)
        if not pending:
            return
        def work():
            for entry in pending:
                if self._closing:
                    break
                try:
                    self.library.ensure_thumb(entry)
                except Exception:
                    logger.exception("生成本页缩略图失败")
            return True
        self._background("library-thumbs",work,lambda _:self._refresh_library())

    def _edit_library_details(self):
        entry=self._selected_library_entry()
        if not entry:
            self.notice.emit("请先选择一项素材")
            return
        def show(metadata):
            current=self.library.get(entry["id"])
            if not current:
                self.notice.emit("该记录已被移除")
                return
            dialog=LibraryDetailsDialog(current,metadata,self)
            if dialog.exec()==QDialog.DialogCode.Accepted:
                tags,notes=dialog.values()
                self._background("save-library-details",lambda:self.library.update_details(entry["id"],tags,notes),
                                 lambda _:self._library_details_saved())
        self._background("library-details",lambda:self.library.metadata(entry["id"]),show)

    def _library_details_saved(self):
        self._refresh_library()
        self.notice.emit("标签与备注已保存，可在搜索框检索。")

    def _relocate_library_file(self):
        entry=self._selected_library_entry()
        if not entry:
            self.notice.emit("请先选择需要重新定位的文件记录")
            return
        if entry.get("folder"):
            self.notice.emit("重新定位目前只支持文件")
            return
        filename,_=QFileDialog.getOpenFileName(self,"重新定位素材文件",str(Path(entry["path"]).parent),
                                             f"相同格式 (*{Path(entry['path']).suffix});;所有文件 (*)")
        if filename:
            self._background("relocate-library",lambda:self.library.relocate(entry["id"],Path(filename)),
                             lambda _:self._library_action_done("素材记录已重新定位，磁盘文件未移动。"))

    def _check_library_files(self):
        ids=set(getattr(self,"_library_visible_ids",[]))
        self.notice.emit("正在检查本页文件与缩略图…")
        self._background("check-library",lambda:self.library.refresh_files(ids),lambda _:self._library_action_done("本页文件检查完成。"))

    def _library_action_done(self,text):
        self._refresh_library()
        self.notice.emit(text)

    def _queue_library_files(self,items):
        if "library-file-check" in self._busy_operations:
            return
        now=time.monotonic()
        ids=[e["id"] for e in items if now-self._library_checked.get(e["id"],-1000)>60]
        if not ids:
            return
        for key in ids:
            self._library_checked[key]=now
        self._background("library-file-check",lambda:self.library.refresh_files(ids),lambda _:self._refresh_library())

    def _library_writing(self):
        return bool(self._busy_operations & {"rename-library","remove-library","save-library-details","relocate-library"})

    def _toggle_api(self):
        if self.automation:
            if self.automation.busy_count():
                self.notice.emit("接口仍有任务，请等待或关闭程序以取消任务。")
                return
            self.automation.close()
            self.automation=None
            self.automation_panel.toggle.setText("启用 AI 接口")
            self.automation_panel.status.setText("接口已停止")
            return
        try:
            service=AutomationService(app_data_dir(),lambda:self._api_output_root,lambda:self.session,self.audit,
                 notify=self.api_human.emit,on_connect=lambda session,info:self.api_connected.emit((session,info)),
                 on_event=self.api_job.emit,bridge_provider=lambda:self.bridge.available() if self.bridge else [])
            url=service.start()
            self.automation=service
            if self._active_info:service.profile_key=self._active_info.key
            self.automation_panel.toggle.setText("停止 AI 接口")
            self.automation_panel.status.setText(url+" · 本机认证已启用，凭据不会显示")
            self.notice.emit("AI 接口已启用。程序可使用 app.automation.client 调用，操作会记入历史。")
        except Exception as exc:
            self.notice.emit("接口启动失败："+str(scrub(str(exc))))

    def _api_browser_connected(self,value):
        session,info=value
        self._active_info=info
        self._on_connected(session)

    def _save_login_state(self):
        if not (self.session and self.session.alive):return
        session=self.session
        key=self._active_info.key if self._active_info else "default"
        if self.automation:self.automation.profile_key=key
        vault=CookieVault(app_data_dir()/"vault"/(key+".bin"))
        def accept(count):
            self.audit.record("system","login_state.saved",details={"encrypted":True,"count":count})
        self._background("cookie-vault",lambda:vault.save(session),accept)

    def _api_human_required(self,event):
        self._api_pending=event
        text="需要人工处理："+event["error"]["message"]+"。请在浏览器处理后，在 AI 接口页点击继续。"
        self.api_human_label.setText(text)
        self.api_human_label.setVisible(True)
        self.automation_panel.prompt.setText(text+"\n"+event.get("url", ""))
        QApplication.alert(self,0)
        self.notice.emit(text)

    def _api_retry_human(self):
        if not (self.automation and self._api_pending):
            self.notice.emit("没有待人工处理的任务")
            return
        try:
            result=self.automation.retry(self._api_pending["job_id"],actor="human")
            self.api_human_label.setVisible(False)
            self.automation_panel.prompt.setText("已继续，任务："+result["id"])
            self._api_pending=None
        except Exception as exc:self.notice.emit(str(scrub(str(exc))))

    def _api_activate_human(self):
        if self.automation and self._api_pending:
            target=self._api_pending.get("target_id")
            if target:self.automation.submit("activate",{"target_id":target},actor="human")
            else:self.notice.emit("任务没有可定位的网页，请在浏览器手动检查。")

    def _api_job_changed(self,job):
        if self._api_pending and job.get("id")==self._api_pending.get("job_id") and job.get("status") in ("cancelled","retried","done"):
            self.api_human_label.setVisible(False)
            self.automation_panel.prompt.setText("该人工请求已处理："+job["status"])
            self._api_pending=None
        if job.get("status")=="done" and job.get("saved"):
            saved=job["saved"]
            output=next((saved[k] for k in ("download","markdown","text","html") if saved.get(k)),"")
            if output:
                task=Task(int(job["id"][:12],16)+1000000,"AI · "+job["action"],"text" if job["action"]=="capture" else "page",
                          status="done",output=output,source=job.get("params",{}).get("url",""),page_url=job.get("params",{}).get("url",""))
                self._register_output(task)
        self.automation_panel.refresh()


    @staticmethod
    def _resource_priority(resource):
        if resource.note=="page":return 0
        return {"video":1,"audio":2,"image":3}.get(resource.kind,4)

    def _add_page_media(self):
        if not self.collector:return
        url=self.collector.page_url
        host=urlparse(url).hostname or ""
        if ((host=="bilibili.com" or host.endswith(".bilibili.com")) and any(p in urlparse(url).path for p in ("/video/","/bangumi/play/"))) or ((host=="youtube.com" or host.endswith(".youtube.com")) and urlparse(url).path=="/watch"):
            self._on_resource(Resource(url,"video",source="page",note="page",page_url=url,
                                       title=self.collector.page_title or "当前网页主视频"))

    def _load_table_thumbnails(self):
        if "resource-thumbnails" in self._busy_operations or self._closing:return
        batch=[]
        for row in range(self.resource_table.rowCount()):
            item=self.resource_table.item(row,1)
            url=item.data(Qt.ItemDataRole.UserRole)
            resource=self.resources.get(url)
            if resource and resource.kind=="image" and url not in self._resource_thumb_seen and not self.resource_table.isRowHidden(row):
                self._resource_thumb_seen.add(url)
                batch.append((url,resource.page_url))
            if len(batch)>=24:break
        if not batch:return
        session=self.session
        def work():
            from concurrent.futures import ThreadPoolExecutor
            def fetch(pair):
                url,referer=pair
                try:
                    headers={"Referer":referer}
                    if session and session.alive:headers["Cookie"]=session.cookie_header(url)
                    return url,fetch_image_preview(url,headers)
                except Exception as exc:return url,{"error":str(exc)}
            with ThreadPoolExecutor(max_workers=3) as pool:return list(pool.map(fetch,batch))
        def accept(results):
            for url,value in results:
                if url not in self.resources:continue
                for row in range(self.resource_table.rowCount()):
                    item=self.resource_table.item(row,1)
                    if item.data(Qt.ItemDataRole.UserRole)!=url:continue
                    if value.get("error"):
                        item.setToolTip(url+"\n预览失败："+value["error"])
                        break
                    pixmap=QPixmap();pixmap.loadFromData(value["data"])
                    self.resource_table.item(row,0).setIcon(QIcon(pixmap))
                    self._preview_cache[url]=value
                    while len(self._preview_cache)>32:
                        self._preview_cache.pop(next(iter(self._preview_cache)))
                    item.setText((self.resources[url].title or Path(urlparse(url).path).name)[:65]+f" · {value['width']}×{value['height']}")
                    break
        self._background("resource-thumbnails",work,accept)

    def _connect_existing(self):
        if self._launch_pending or (self.session and self.session.alive):
            self.notice.emit("请先断开当前连接，再选择其他浏览器。")
            return
        self._auto_bridge=True
        sessions=self.bridge.available() if self.bridge else []
        if sessions:self._adopt_bridge(sessions[0]);return
        if self.daily_mode.isChecked():
            self._show_bridge_pairing();return
        folders=list((app_data_dir()/"profiles").glob("*"))
        def choose(found):
            if found:
                labels=[f"{e['name']} · 本机端口 {e['port']}" for e in found]
                label,ok=QInputDialog.getItem(self,"连接已有浏览器","选择已启用调试的浏览器；连接后保留所有已有页面",labels,0,False)
                if not ok:return
                port=found[labels.index(label)]['port']
            else:
                port,ok=QInputDialog.getInt(self,"未发现调试端口","普通浏览器窗口未启用调试时无法直接接管。\n可取消并用‘启动并连接’打开独立工作区；\n若已手动启用调试，请输入本机端口：",9222,1,65535)
                if not ok:return
            self._active_info=None
            self._launch_pending=True
            self.launch_btn.setText("连接中…");self.launch_btn.setEnabled(False);self.existing_btn.setEnabled(False)
            def connect():
                try:self.session_connected.emit(BrowserSession(launcher.endpoint(port,2)))
                except Exception as exc:self.session_failed.emit(f"BROWSER_CONNECT_FAILED：本机端口 {port} 连接失败：{exc}")
            threading.Thread(target=connect,daemon=True).start()
        self.notice.emit("正在发现已打开浏览器的调试接口…")
        self._background("discover-running",lambda:launcher.discover_running(profiles=folders),choose)

    def _reset_visual(self):
        self._visual_nonce=""
        if hasattr(self,"visual_btn"):
            self.visual_btn.blockSignals(True);self.visual_btn.setChecked(False);self.visual_btn.blockSignals(False)

    def _toggle_visual(self,checked):
        if not checked:
            self._visual_after_attach=False
            self._reset_visual()
            if self.session and self.page_session_id:
                session,sid=self.session,self.page_session_id
                self._background("visual-stop",lambda:session.evaluate(sid,"window.__rgVisualStop?.()"),lambda _:None)
            return
        if not (self.session and self.session.alive):
            self._reset_visual();self.notice.emit("请先连接浏览器并选择网页")
            return
        if not self.page_session_id:
            self._visual_after_attach=True
            self.catch_btn.blockSignals(True);self.catch_btn.setChecked(True);self.catch_btn.blockSignals(False)
            if not self._start_capture():
                self._visual_after_attach=False;self._reset_visual();self.catch_btn.setChecked(False)
            return
        self._visual_nonce=uuid.uuid4().hex
        session,sid=self.session,self.page_session_id
        expression="("+VISUAL_JS+")("+json.dumps(self._visual_nonce)+")"
        def accept(result):
            if self.page_session_id!=sid:return
            self.visual_btn.blockSignals(True);self.visual_btn.setChecked(True);self.visual_btn.blockSignals(False)
            self.notice.emit("网页下载模式已开启：在浏览器点击绿色高亮元素，Escape 退出。文字选择可在网页浮条开启。")
        self._background("visual-start",lambda:session.evaluate(sid,expression),accept)

    def _visual_download(self,event):
        from ..sniff.collector import classify
        from ..automation.server import validate_url
        import html
        sid,data=event
        if not isinstance(data,dict) or sid!=self.page_session_id or not self._visual_nonce or data.get("nonce")!=self._visual_nonce:return
        if data.get("kind")=="mode_closed":self._reset_visual();return
        if not self.collector or data.get("page_url")!=self.collector.page_url:
            self.notice.emit("网页地址已变化，请重新开启点选下载模式。")
            return
        if sum(t.status in ("queued","running") for t in self.task_objects.values())>=50:
            self.notice.emit("待处理任务达到 50 个，请等待后再点选。")
            return
        kind=data.get("kind");url=data.get("url","")
        self.audit.record("human","visual.download",details={"kind":kind,"url":url,"page_url":data.get("page_url")})
        if kind=="text":
            text=data.get("text","")
            if not isinstance(text,str) or not text.strip():return
            self._enqueue_text({"url":self.collector.page_url,"title":str(data.get("title") or "文字片段")[:100],"html":"<p>"+html.escape(text[:100000]).replace("\n","<br>")+"</p>"})
            return
        if kind not in ("image","video","audio","file"):return
        if kind in ("video","audio") and (not url or url.startswith("blob:")):
            self._download_page();return
        try:validate_url(url)
        except Exception as exc:self.notice.emit("点选资源地址不可下载："+str(exc));return
        decided=classify(url,"")
        resource=Resource(url,decided[0] if decided else kind,note=decided[1] if decided else "",source="visual",page_url=self.collector.page_url,title=str(data.get("title", ""))[:150])
        self._on_resource(resource)
        self._submit_resource_task(resource)
        self.notice.emit("已提交点选资源，请在任务列表查看进度。")

    def _show_bridge_pairing(self):
        if not self.bridge:
            QMessageBox.warning(self,"桥接不可用","本机扩展桥未启动，请查看操作历史中的错误。")
            return
        code=self.bridge.renew_code()
        folder=Path(__file__).resolve().parents[2]/"browser-extension"
        dialog=QDialog(self);dialog.setWindowTitle("连接你的日常浏览器（一次安装配对）")
        layout=QVBoxLayout(dialog)
        text=QLabel("保持你原来的浏览器窗口打开，不需要复制书签、历史或Cookie。\n\n"
                    "1. 在浏览器的扩展管理页开启开发者模式，加载以下文件夹中的未打包扩展。\n"
                    "2. 点击扩展图标，输入下面配对码与端口。\n"
                    "3. 配对后已有页面会自动出现；浏览器保持运行时可自动重连（最长约1分钟，也可点扩展立即连接）。\n"
                    "浏览器完全退出后需重新配对。扩展不把认证令牌明文保存到磁盘。\n\n"
                    "Chrome：chrome://extensions  Edge：edge://extensions\n"
                    "夸克等浏览器需支持加载 Chromium 扩展及 debugger 权限；不支持时请使用Chrome或Edge。\n"
                    "捕捉时浏览器会显示调试提示，这是浏览器权限提示。\n\n"
                    f"扩展文件夹：{folder}\n配对码：{code}（10分钟内一次有效）\n本机端口：{self.bridge.port}")
        text.setTextFormat(Qt.TextFormat.PlainText);text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);text.setWordWrap(True)
        layout.addWidget(text)
        folder_btn=QPushButton("打开扩展文件夹");folder_btn.clicked.connect(lambda:os.startfile(str(folder)));layout.addWidget(folder_btn)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        # 配对信息只显示在此对话框，不经过 notice / 操作历史 / AI接口。
        dialog.resize(680,440);dialog.exec()

    def _adopt_bridge(self,session):
        if self._closing or not self._auto_bridge:return
        if self.session is session:return
        if self.session and self.session.alive:
            if self.pages or not self.tasks.idle():return
            self.session.close()
        self._active_info=None
        self._on_connected(session)
        self.notice.emit("日常浏览器扩展已连接：使用原有书签、历史与登录环境，正在读取已有标签页。")

    def _bridge_ready(self,session):
        if self.daily_mode.isChecked():self._adopt_bridge(session)

    def _auto_connect_existing(self):
        if self._closing or (self.session and self.session.alive):return
        folders=list((app_data_dir()/"profiles").glob("*"))
        def discover():
            useful=[]
            for endpoint in launcher.discover_running(profiles=folders):
                session=None
                try:
                    session=BrowserSession(endpoint['ws_url'])
                    if session.pages(timeout=3):useful.append(session)
                    else:session.close()
                except Exception:
                    if session:session.close()
            return useful
        def accept(sessions):
            if self.session and self.session.alive:
                for s in sessions:s.close()
                return
            if len(sessions)==1:
                self._active_info=None;self._on_connected(sessions[0])
            else:
                for s in sessions:s.close()
                if len(sessions)>1:self.notice.emit("发现多个可用调试会话，请通过‘连接已打开’选择。日常浏览器也可通过扩展配对。")
                else:self.notice.emit("未发现包含网页的调试会话。日常浏览器请安装配对扩展；不会把空的后台进程当作可用网页连接。")
        self._background("startup-connect",discover,accept)

    def _page_poll_finished(self,session,result):
        if self.session is not session:return
        pages,error=result
        if error:
            self._page_failures+=1;self._pages_error="标签页查询失败："+str(scrub(error))
            self.notice.emit(self._pages_error)
            self._on_pages_listed([])
            if self._page_failures>=2:
                session.close();self._on_session_closed(session)
        else:
            self._page_failures=0;self._pages_error="";self._on_pages_listed(pages)

    def _capture_lost(self,params):
        if params.get('sessionId')!=self.page_session_id:return
        self.hook_timer.stop();self.page_session_id=None;self._reset_visual()
        self.catch_btn.setChecked(False);self._sync_actions()
        self.notice.emit("页面捕捉已断开："+str(params.get('reason') or '标签页关闭或浏览器撤销调试权限')+"。请选择网页并重新开始捕捉。")
