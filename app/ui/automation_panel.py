"""前台 AI 接口控制和统一操作历史。"""
from __future__ import annotations
import datetime
import json
from PySide6.QtCore import QObject,QEvent,QTimer,Qt
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QLineEdit,QTableWidget,QTableWidgetItem,QAbstractItemView,QDialog,QPlainTextEdit,QApplication,QComboBox,QAbstractButton

class HumanAuditFilter(QObject):
    def __init__(self,audit,parent=None):
        super().__init__(parent);self.audit=audit;self.attached=set()
    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Show and isinstance(obj,QComboBox) and not obj.property('rg_audit_wired'):
            obj.setProperty('rg_audit_wired',True)
            obj.activated.connect(lambda index,combo=obj:self.audit.record('human','ui.choice',details={'control':combo.objectName() or '下拉选择','choice':combo.itemText(index)}))
        if event.type()==QEvent.Type.MouseButtonRelease and isinstance(obj,QAbstractButton):
            self.audit.record('human','ui.click',details={'control':obj.text(),'window':obj.window().windowTitle()})
        if event.type()==QEvent.Type.FocusOut and isinstance(obj,(QLineEdit,QPlainTextEdit)):
            self.audit.record('human','ui.edit.commit',details={'control':obj.objectName() or obj.metaObject().className()})
        return False

class AutomationPanel(QWidget):
    def __init__(self,owner):
        super().__init__(owner);self.owner=owner
        layout=QVBoxLayout(self);row=QHBoxLayout()
        self.toggle=QPushButton('启用 AI 接口');self.toggle.clicked.connect(owner._toggle_api)
        self.status=QLabel('接口未启用；操作历史仍会记录')
        row.addWidget(self.toggle);row.addWidget(self.status,1)
        self.retry=QPushButton('人工处理完成后继续');self.retry.clicked.connect(owner._api_retry_human)
        self.activate=QPushButton('定位待处理网页');self.activate.clicked.connect(owner._api_activate_human)
        row.addWidget(self.activate);row.addWidget(self.retry);layout.addLayout(row)
        self.prompt=QLabel('没有待处理的登录或验证请求');self.prompt.setWordWrap(True);self.prompt.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.prompt)
        row=QHBoxLayout();self.query=QLineEdit();self.query.setPlaceholderText('搜索操作、错误或来源…')
        refresh=QPushButton('刷新历史');refresh.clicked.connect(self.refresh)
        detail=QPushButton('查看详情');detail.clicked.connect(self.details)
        self.jobs=QComboBox();self.jobs.setMinimumWidth(200)
        job_detail=QPushButton('查看接口任务');job_detail.clicked.connect(self.job_details)
        row.addWidget(self.query,1);row.addWidget(refresh);row.addWidget(detail);row.addWidget(self.jobs);row.addWidget(job_detail);layout.addLayout(row)
        self.table=QTableWidget(0,5);self.table.setHorizontalHeaderLabels(['时间','操作者','操作','结果','摘要'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,1)
        self.table.verticalHeader().setVisible(False)
        for column,width in ((0,160),(1,100),(2,170),(3,130)):
            self.table.setColumnWidth(column,width)
        layout.addWidget(QLabel('显示最近 200 条；完整历史保存在本机数据库。记录操作与状态，不记录密码、输入全文或 Cookie。'))
        self.timer=QTimer(self);self.timer.setInterval(2000);self.timer.timeout.connect(self.refresh);self.timer.start()
        self.query.textChanged.connect(self.refresh)
        self.rows=[]
    def refresh(self,*args):
        if not self.isVisible():return
        self.rows=self.owner.audit.recent(200,self.query.text())
        self.table.setRowCount(len(self.rows))
        labels={'human':'人类','api':'AI / 程序','browser':'浏览器','system':'系统'}
        for i,e in enumerate(self.rows):
            values=[datetime.datetime.fromtimestamp(e['time']).strftime('%m-%d %H:%M:%S'),labels.get(e['actor'],e['actor']),e['action'],e['status'],json.dumps(e['details'],ensure_ascii=False)[:150]]
            for j,value in enumerate(values):self.table.setItem(i,j,QTableWidgetItem(str(value)))
        service=self.owner.automation
        if service:
            selected=self.jobs.currentData();self.jobs.clear()
            with service.lock:jobs=list(service.jobs.values())[-100:][::-1]
            for job in jobs:self.jobs.addItem(f"{job['action']} · {job['status']} · {job['id'][:8]}",job['id'])
            index=self.jobs.findData(selected)
            if index>=0:self.jobs.setCurrentIndex(index)
    def show_text(self,title,value):
        dialog=QDialog(self);dialog.setWindowTitle(title);dialog.resize(850,550);layout=QVBoxLayout(dialog)
        text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText(json.dumps(value,ensure_ascii=False,indent=2));layout.addWidget(text)
        close=QPushButton('关闭');close.clicked.connect(dialog.accept);layout.addWidget(close);dialog.exec()
    def details(self):
        row=self.table.currentRow()
        if 0<=row<len(self.rows):self.show_text('操作详情',self.rows[row])
    def job_details(self):
        key=self.jobs.currentData();service=self.owner.automation
        if service and key:
            with service.lock:value=dict(service.jobs.get(key,{}))
            self.show_text('接口任务详情',value)
