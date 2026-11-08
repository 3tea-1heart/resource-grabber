"""图片选择窗口：缩略图、尺寸过滤、选择计数和分批预览。"""
from __future__ import annotations
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from urllib.parse import urlparse, unquote
from PySide6.QtCore import QSize, Qt, Signal, QTimer
from PySide6.QtGui import QPixmap, QIcon, QPainter
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QListView, QPushButton, QSpinBox, QDialogButtonBox)
from ..capture.preview import fetch_image_preview

class ImagePicker(QDialog):
    preview_ready = Signal(int, object)

    def __init__(self, images, headers_for, min_width=0, min_height=0, parent=None):
        super().__init__(parent)
        self.images = [dict(image) for image in images]
        self.headers_for = headers_for
        self.cancel = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="preview")
        self.requested = set()
        self.setWindowTitle("选择页面图片")
        self.resize(900, 620)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索图片名称或地址")
        row.addWidget(self.search, 1)
        self.min_w, self.min_h = QSpinBox(), QSpinBox()
        for spin, value, label in ((self.min_w,min_width,"最小宽"),(self.min_h,min_height,"最小高")):
            spin.setRange(0,20000)
            spin.setValue(value)
            spin.setSpecialValueText("不限")
            row.addWidget(QLabel(label))
            row.addWidget(spin)
            spin.valueChanged.connect(self.apply_filter)
        layout.addLayout(row)
        self.wall = QListWidget()
        self.wall.setViewMode(QListView.ViewMode.IconMode)
        self.wall.setResizeMode(QListView.ResizeMode.Adjust)
        self.wall.setMovement(QListView.Movement.Static)
        self.wall.setIconSize(QSize(150,100))
        self.wall.setGridSize(QSize(190,160))
        self.wall.setWordWrap(True)
        self.wall.setSpacing(4)
        layout.addWidget(self.wall, 1)
        for index, image in enumerate(self.images):
            item = QListWidgetItem(self._label(image))
            item.setData(Qt.ItemDataRole.UserRole,index)
            item.setToolTip(image.get("url", ""))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.wall.addItem(item)
        actions = QHBoxLayout()
        for label, mode in (("全选可见",True),("取消可见",False),("反选可见",None)):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, m=mode:self.select_visible(m))
            actions.addWidget(button)
        self.load_btn = QPushButton("加载下一批预览")
        self.load_btn.clicked.connect(self.load_previews)
        actions.addWidget(self.load_btn)
        self.count = QLabel()
        actions.addWidget(self.count,1)
        layout.addLayout(actions)
        hint = QLabel("每批最多预览 48 张；大于 8 MB 或 3000 万像素的原图跳过预览。隐藏项不会下载，未知尺寸将在下载后复核。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("下载选中图片")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.preview_ready.connect(self._receive)
        self.wall.itemChanged.connect(self.update_count)
        self.search.textChanged.connect(self.apply_filter)
        self.finished.connect(self._shutdown)
        self.apply_filter()
        QTimer.singleShot(0,self.load_previews)

    @staticmethod
    def _label(image):
        name = unquote(PurePosixPath(urlparse(image.get("url", "")).path).name) or "未命名图片"
        width, height = image.get("width",0), image.get("height",0)
        size = f"{width}×{height}" if width and height else "尺寸待确认"
        return f"{name[:28]}\n{size}"

    def selected_images(self):
        return [image for index,image in enumerate(self.images)
                if not self.wall.item(index).isHidden()
                and self.wall.item(index).checkState() == Qt.CheckState.Checked]

    def update_count(self, *args):
        self.count.setText(f"已选 {len(self.selected_images())} / 共 {len(self.images)} 张")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.selected_images()))

    def apply_filter(self, *args):
        if not hasattr(self,"wall"):
            return
        query = self.search.text().strip().lower()
        for i,image in enumerate(self.images):
            w,h = image.get("width") or 0,image.get("height") or 0
            hidden = bool((query and query not in image.get("url", "").lower())
                          or (w and w < self.min_w.value()) or (h and h < self.min_h.value()))
            self.wall.item(i).setHidden(hidden)
        self.update_count()

    def select_visible(self, mode):
        self.wall.blockSignals(True)
        for i in range(self.wall.count()):
            item = self.wall.item(i)
            if not item.isHidden():
                checked = item.checkState() != Qt.CheckState.Checked if mode is None else mode
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.wall.blockSignals(False)
        self.update_count()

    def load_previews(self):
        if self.cancel.is_set():
            return
        count = 0
        for i,image in enumerate(self.images):
            if i in self.requested or self.wall.item(i).isHidden():
                continue
            self.requested.add(i)
            self.pool.submit(self._fetch,i,image["url"])
            count += 1
            if count == 48:
                break
        self.load_btn.setEnabled(any(i not in self.requested for i in range(len(self.images))))

    def _fetch(self,index,url):
        try:
            if self.cancel.is_set():
                return
            value = fetch_image_preview(url,self.headers_for(url),self.cancel)
        except Exception as exc:
            value = {"error":str(exc)}
        if not self.cancel.is_set():
            self.preview_ready.emit(index,value)

    def _receive(self,index,value):
        if self.cancel.is_set():
            return
        item = self.wall.item(index)
        if value.get("error"):
            item.setToolTip(item.toolTip()+"\n预览不可用："+value["error"])
            return
        pixmap = QPixmap()
        pixmap.loadFromData(value["data"])
        pixmap = pixmap.scaled(150,100,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
        canvas = QPixmap(150,100)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.drawPixmap((150-pixmap.width())//2,(100-pixmap.height())//2,pixmap)
        painter.end()
        item.setIcon(QIcon(canvas))
        self.images[index].update(width=value["width"],height=value["height"])
        item.setText(self._label(self.images[index]))
        self.apply_filter()

    def _shutdown(self,*args):
        self.cancel.set()
        self.pool.shutdown(wait=False,cancel_futures=True)
