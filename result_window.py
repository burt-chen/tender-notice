"""One visible browser window for a batch of user-selected queries."""
import json
import sys
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QWindow
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton, QLabel, QToolBar, QTabWidget
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest as Download
from PySide6.QtWebEngineWidgets import QWebEngineView


class ResultWindow(QMainWindow):
    def __init__(self, batch):
        super().__init__()
        self.setWindowTitle("標案查詢｜" + batch["kind"])
        self.resize(1160, 800)
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        bar = QToolBar(self)
        self.addToolBar(bar)
        self.navigation = [
            bar.addAction("返回查詢", self.close),
            bar.addAction("上一頁", lambda: self.tabs.currentWidget().back()),
            bar.addAction("下一頁", lambda: self.tabs.currentWidget().forward()),
            bar.addAction("重新載入本頁", lambda: self.tabs.currentWidget().reload()),
        ]
        self.button = QPushButton("儲存全部")
        self.button.setEnabled(False)
        self.button.clicked.connect(self.save_all)
        bar.addWidget(self.button)
        self.note = QLabel()
        bar.addWidget(self.note)
        self.entries = batch["entries"]
        self.states = ["載入中"] * len(self.entries)
        self.pending = {}
        self.saved = []
        self.errors = []
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.expired)
        for i, entry in enumerate(self.entries):
            view = QWebEngineView(self.tabs)
            self.tabs.addTab(view, entry["name"])
            view.loadStarted.connect(lambda n=i: self.update_state(n, "載入中"))
            view.loadFinished.connect(lambda ok, n=i: self.update_state(n, "完成" if ok else "失敗"))
            if i == 0:
                view.page().profile().downloadRequested.connect(self.download)
            self.update_state(i, "載入中")
            view.load(QUrl(entry["url"]))

    def update_state(self, i, state):
        self.states[i] = state
        self.tabs.setTabText(i, self.entries[i]["name"].replace("&", "&&") + " · " + state)
        if self.pending:
            return
        count = self.states.count("完成")
        ready = count == len(self.states)
        self.button.setEnabled(ready)
        hint = "請確認內容後按「儲存全部」" if ready else "等待所有分頁載入"
        if "失敗" in self.states:
            hint = "請切換至失敗分頁，按「重新載入本頁」"
        self.note.setText(f"  已載入 {count}/{len(self.states)}　{hint}")

    def save_all(self):
        if self.pending or any(state != "完成" for state in self.states):
            return
        self.saved.clear()
        self.errors.clear()
        self.button.setEnabled(False)
        self.tabs.setEnabled(False)
        for action in self.navigation:
            action.setEnabled(False)
        for i, entry in enumerate(self.entries):
            path = Path(entry["folder"]) / (uuid4().hex + ".html")
            self.pending[path.name] = (i, path)
        self.note.setText("  正在儲存所有分頁…")
        self.original_index = self.tabs.currentIndex()
        self.save_next()

    def save_next(self):
        i, path = next(iter(self.pending.values()))
        self.tabs.setCurrentIndex(i)
        self.note.setText(f"  儲存中 {i + 1}/{len(self.entries)}")
        self.timeout.start(30000)
        self.tabs.widget(i).page().save(str(path), Download.SavePageFormat.SingleHtmlSaveFormat)

    def download(self, request):
        name = request.downloadFileName()
        if not request.isSavePageDownload() or name not in self.pending:
            request.cancel()
            return

        def finished():
            if request.isFinished() and name in self.pending:
                self.complete(name, request.state() == Download.DownloadState.DownloadCompleted)

        request.isFinishedChanged.connect(finished)
        request.accept()

    def expired(self):
        if self.pending:
            self.complete(next(iter(self.pending)), False)

    def complete(self, name, ok):
        i, path = self.pending.pop(name)
        if ok and path.is_file():
            self.saved.append((i, path))
        else:
            self.errors.append(self.entries[i]["name"])
        self.timeout.stop()
        if self.pending:
            QTimer.singleShot(0, self.save_next)
            return
        self.tabs.setCurrentIndex(self.original_index)
        for index, page in self.saved:
            try:
                page.with_suffix(".ready").touch()
            except OSError:
                self.errors.append(self.entries[index]["name"])
        self.tabs.setEnabled(True)
        for action in self.navigation:
            action.setEnabled(True)
        self.button.setEnabled(all(s == "完成" for s in self.states))
        if self.errors:
            self.note.setText("  未完成儲存：" + "、".join(self.errors))
        else:
            self.button.setEnabled(False)
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if self.pending:
            event.ignore()
        else:
            super().closeEvent(event)


def embed(window, handle):
    # Attach before show() so there is no independent top-level window.
    parent = QWindow.fromWinId(handle)
    if parent is None:
        raise RuntimeError("無法連接工具視窗")
    window.setWindowFlags(Qt.WindowType.FramelessWindowHint)
    window.winId()
    native = window.windowHandle()
    native.setParent(parent)
    window.host = parent
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        client_rect = ctypes.windll.user32.GetClientRect
        client_rect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        def fit():
            rect = wintypes.RECT()
            if not client_rect(handle, ctypes.byref(rect)):
                QApplication.quit()
                return
            scale = native.devicePixelRatio()
            window.setGeometry(0, 0, max(1, round(rect.right / scale)), max(1, round(rect.bottom / scale)))
    else:
        def fit():
            window.setGeometry(0, 0, parent.width(), parent.height())
    window.resize_timer = QTimer(window)
    window.resize_timer.timeout.connect(fit)
    window.resize_timer.start(150)
    fit()
    window.show()
    # A native child does not emit lastWindowClosed on every Qt platform.
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    window.destroyed.connect(QApplication.quit)


if __name__ == "__main__":
    app = QApplication([])
    window = ResultWindow(json.loads(Path(sys.argv[1]).read_text(encoding="utf8")))
    embed(window, int(sys.argv[2]))
    sys.exit(app.exec())
