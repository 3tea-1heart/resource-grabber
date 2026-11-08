"""素材详情：来源、处理记录、标签和备注。"""
from __future__ import annotations
import json
import re
from pathlib import Path
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QLabel,QLineEdit,
    QPlainTextEdit,QDialogButtonBox,QPushButton,QHBoxLayout,QApplication)

class LibraryDetailsDialog(QDialog):
    def __init__(self,entry,metadata,parent=None):
        super().__init__(parent)
        self.setWindowTitle("素材详情与备注")
        self.resize(720,600)
        layout=QVBoxLayout(self)
        form=QFormLayout()
        for label,value in (("文件",entry.get("name","")),("路径",entry.get("path","")),
                            ("页面来源",entry.get("page_url") or "未记录"),("资源来源",entry.get("source") or "未记录")):
            text=QLineEdit(value)
            text.setReadOnly(True)
            text.setCursorPosition(0)
            form.addRow(label,text)
        missing=entry.get("missing")
        status=QLabel("尚未检查" if missing is None else ("文件已失效，可重新定位" if missing else "文件可用（上次检查结果）"))
        form.addRow("文件状态",status)
        self.tags_edit=QLineEdit("，".join(entry.get("tags",[])))
        self.tags_edit.setPlaceholderText("以逗号分隔，例如：参考，夜景，待剪辑")
        form.addRow("标签",self.tags_edit)
        layout.addLayout(form)
        layout.addWidget(QLabel("备注（可搜索）"))
        self.notes_edit=QPlainTextEdit(entry.get("notes",""))
        self.notes_edit.setPlaceholderText("记录创作用途、片段说明或整理进度…")
        self.notes_edit.setMaximumHeight(130)
        layout.addWidget(self.notes_edit)
        layout.addWidget(QLabel("下载 / 处理记录"))
        records=QPlainTextEdit()
        records.setReadOnly(True)
        records.setPlainText(describe_metadata(metadata) if metadata else "没有附加处理记录；旧版本素材不一定记录了页面来源。")
        layout.addWidget(records,1)
        row=QHBoxLayout()
        source=entry.get("page_url") or entry.get("source","")
        copy=QPushButton("复制来源")
        copy.setEnabled(bool(source))
        copy.clicked.connect(lambda:QApplication.clipboard().setText(source))
        visit=QPushButton("打开来源网页")
        visit.setEnabled(source.startswith(("https://","http://")))
        visit.clicked.connect(lambda:QDesktopServices.openUrl(QUrl(source)))
        row.addWidget(copy);row.addWidget(visit);row.addStretch(1)
        layout.addLayout(row)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存标签与备注")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        return re.split(r"[,，;；\n]+",self.tags_edit.text()),self.notes_edit.toPlainText()

def describe_metadata(value,depth=0):
    labels={"processing":"处理参数","source_file":"原始文件","output_file":"结果文件",
            "output_duration":"结果时长（秒）","start":"起点（秒）","end":"终点（秒，0 为结尾）",
            "format":"输出格式","fps":"输出帧率（0 为原始）","title":"标题","uploader":"作者",
            "webpage_url":"网页地址","duration":"原始时长（秒）","extractor_key":"解析来源",
            "saved":"保存时间","quality":"画质上限","audio_format":"音频模式","id":"站点编号"}
    if depth>5:
        return "更多嵌套信息已省略"
    if isinstance(value,dict):
        lines=[]
        for key,item in list(value.items())[:32]:
            label=labels.get(key,str(key))
            text=describe_metadata(item,depth+1)
            if isinstance(item,dict):
                lines.append(label+"：\n"+"\n".join("  "+line for line in text.splitlines()))
            else:
                lines.append(label+"："+text)
        return "\n".join(lines)
    if value is None:
        return "未记录"
    if isinstance(value,list):
        return "、".join(describe_metadata(item,depth+1) for item in value[:16])
    return {"original":"保持原始","best":"最佳可用"}.get(str(value),str(value)[:2000])
