#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gemini 連続ワーク作成アプリ

1つのウインドウに5つの作業場所を並べ、それぞれで定型プロンプトを使って Gemini に解答を作らせる。
各作業場所(上から):
  ・インジケータ(アイドル / 解答生成中 / 解答生成済み / コピー済み)
  ・プロンプトタイトル(登録済みの定型プロンプトから選択可)+[登録][削除]
  ・定型プロンプト(編集可能。起動時に前回の内容を表示)
  ・補足情報の入力欄と[生成]
  ・解答(Ctrl+C でコピー → 「コピー済み」。選択なしなら解答全体をコピー)
  ・戻る / 進む: 過去の指示と生成結果を表示
3つの欄の境界線は画面幅いっぱいの1本で作業1〜5に共通。ドラッグすると5つ全部が同時に変わる。
位置はPCごとに記録して次回起動時に復元する。
各テキスト欄は Ctrl+Z / Ctrl+Y で30ステップまで元に戻す・やり直しができる。

画面は PySide6(Qt)。日本語入力の変換中の文字を入力欄の中に直接表示するため
(tkinter では変換中の文字が別の小窓に出ていた)。

必要なもの: Python 3.9以上。PySide6 と google-genai は起動時に自動インストール。
APIキー: 画面上部の欄に入力(Google AI Studio で取得)。環境変数 GEMINI_API_KEY でも可。

保存ファイル:
  本ファイルと同じフォルダ
    gemini_work_settings.json … APIキー・モデル名・各作業のタイトルと定型プロンプト・登録した定型プロンプト
    gemini_work_history.json  … 記録(日時・タイトル・定型プロンプト・補足情報・解答)
  PCごと(Windows: %APPDATA%\\GeminiWork、他: ~/.config/GeminiWork)
    layout.json … ウインドウの位置・大きさと境界線の位置
"""

import datetime
import importlib
import json
import os
import queue
import subprocess
import sys
import threading
import time

VERSION = "2.0.1"
APP_TITLE = f"Gemini 連続ワーク作成 Ver {VERSION}"
NUM_WORKS = 5
UNDO_STEPS = 30
UNDO_GROUP_SEC = 1.0   # 続けて入力した文字はこの間隔以内なら1ステップにまとめる
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# 新規ユーザーには提供終了したモデル。保存済み設定にあれば DEFAULT_MODEL に置き換える
RETIRED_MODELS = {"gemini-2.5-flash"}

APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if getattr(sys, "frozen", False) else __file__))
SETTINGS_PATH = os.path.join(APP_DIR, "gemini_work_settings.json")
HISTORY_PATH = os.path.join(APP_DIR, "gemini_work_history.json")


def layout_path():
    """PCごと(ユーザーごと)の画面配置ファイル。"""
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "GeminiWork", "layout.json")


# インジケータの状態: (表示文字, 背景色, 文字色)
STATES = {
    "idle": ("● アイドル", "#d9d9d9", "#333333"),
    "generating": ("● 解答生成中…", "#ffb74d", "#000000"),
    "done": ("● 解答生成済み", "#66bb6a", "#ffffff"),
    "copied": ("● コピー済み", "#42a5f5", "#ffffff"),
    "error": ("● エラー", "#e57373", "#ffffff"),
    "history": ("● 記録を表示中", "#b39ddb", "#ffffff"),
}


# ---------------------------------------------------------------- 準備
def ensure_packages():
    """PySide6 と google-genai が無ければ pip install する。戻り値: (成功, エラー文)"""
    missing = []
    for mod, pkg in (("PySide6", "PySide6"), ("google.genai", "google-genai")):
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(pkg)
    if not missing:
        return True, ""
    if getattr(sys, "frozen", False):
        return False, "必要なライブラリが同梱されていません: " + ", ".join(missing)
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])
        importlib.invalidate_caches()
        return True, ""
    except Exception as e:
        return False, f"{', '.join(missing)} をインストールできませんでした。\n" \
                      f"コマンドで pip install {' '.join(missing)} を実行してください。\n({e})"


def show_error_fallback(msg):
    """Qt が使えないときのエラー表示(ダブルクリック起動では画面がすぐ閉じるため)。"""
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(APP_TITLE, msg)
        r.destroy()
    except Exception:
        print(msg)


if __name__ == "__main__":
    _ok, _err = ensure_packages()
    if not _ok:
        show_error_fallback(_err)
        sys.exit(1)

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402


# ---------------------------------------------------------------- 保存
def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def load_settings():
    data = {"api_key": "", "model": DEFAULT_MODEL, "works": []}
    loaded = read_json(SETTINGS_PATH, {})
    if isinstance(loaded, dict):
        data.update(loaded)
    works = list(data.get("works") or [])
    while len(works) < NUM_WORKS:
        works.append({"title": "", "prompt": ""})
    data["works"] = works[:NUM_WORKS]
    if (data.get("model") or "").strip() in RETIRED_MODELS:
        data["model"] = DEFAULT_MODEL
    if not isinstance(data.get("templates"), list):
        # 初回: 各作業のタイトルと定型プロンプトを登録済みとして取り込む
        data["templates"] = []
        for w in data["works"]:
            t = (w.get("title") or "").strip()
            if t and all(x["title"] != t for x in data["templates"]):
                data["templates"].append({"title": t, "prompt": w.get("prompt", "")})
    return data


def load_history():
    data = read_json(HISTORY_PATH, [])
    return data if isinstance(data, list) else []


def build_request(prompt, extra):
    """定型プロンプトと補足情報を1つの依頼文にまとめる。"""
    prompt = prompt.strip()
    extra = extra.strip()
    if prompt and extra:
        return f"{prompt}\n\n【補足情報】\n{extra}"
    return prompt or extra


def call_gemini(api_key, model, text):
    from google import genai
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(model=model, contents=text)
    return resp.text or ""


# ---------------------------------------------------------------- 部品
class UndoText(QtWidgets.QPlainTextEdit):
    """30ステップまで Ctrl+Z / Ctrl+Y できるテキスト欄。"""

    def __init__(self, bg=None):
        super().__init__()
        self.setUndoRedoEnabled(False)  # Qt 標準の取り消しは段数を制限できないため自前で持つ
        self._undo = []
        self._redo = []
        self._last = ("", 0)
        self._last_t = 0.0
        self._force = False
        self._restoring = False
        self.textChanged.connect(self._on_changed)
        if bg:
            self.setStyleSheet(f"QPlainTextEdit {{ background: {bg}; color: #000000; }}")

    def _on_changed(self):
        if self._restoring:
            return
        text = self.toPlainText()
        if text == self._last[0]:
            return
        now = time.monotonic()
        if self._force or now - self._last_t > UNDO_GROUP_SEC:
            self._undo.append(self._last)
            del self._undo[:-UNDO_STEPS]
            self._redo.clear()
        self._force = False
        self._last = (text, self.textCursor().position())
        self._last_t = now

    def text(self):
        return self.toPlainText()

    def set_content(self, text, undoable=True):
        """内容を置き換える。undoable なら Ctrl+Z で1ステップとして戻せる。"""
        if not undoable:
            self._restoring = True
            self.setPlainText(text)
            self._restoring = False
            self._undo.clear()
            self._redo.clear()
            self._last = (text, 0)
            return
        if text == self.toPlainText():
            return
        self._force = True
        self.setPlainText(text)
        self._force = False
        self._last_t = 0.0  # 次の入力は別のステップにする

    def _apply(self, state):
        text, pos = state
        self._restoring = True
        self.setPlainText(text)
        c = self.textCursor()
        c.setPosition(min(pos, len(text)))
        self.setTextCursor(c)
        self._restoring = False
        self._last = (text, pos)
        self._last_t = 0.0

    def _current(self):
        return (self.toPlainText(), self.textCursor().position())

    def undo_step(self):
        if self._undo:
            self._redo.append(self._current())
            self._apply(self._undo.pop())

    def redo_step(self):
        if self._redo:
            self._undo.append(self._current())
            self._apply(self._redo.pop())

    def keyPressEvent(self, e):
        ctrl = e.modifiers() & QtCore.Qt.ControlModifier
        if e.matches(QtGui.QKeySequence.Undo):
            self.undo_step()
            return
        if e.matches(QtGui.QKeySequence.Redo) or (ctrl and e.key() == QtCore.Qt.Key_Y):
            self.redo_step()
            return
        super().keyPressEvent(e)


class AnswerText(UndoText):
    """解答欄。Ctrl+C を検出してコピー済みにする。"""

    def __init__(self, on_copy):
        super().__init__(bg="#f5f5f5")
        self._on_copy = on_copy

    def keyPressEvent(self, e):
        if e.matches(QtGui.QKeySequence.Copy):
            self._on_copy()
            return
        super().keyPressEvent(e)


def label(text, bold=False):
    w = QtWidgets.QLabel(text)
    if bold:
        f = w.font()
        f.setBold(True)
        w.setFont(f)
    return w


# ---------------------------------------------------------------- 作業場所
class WorkPanel:
    """1つの作業場所。各行(rows)の index 列に部品を置く。"""

    def __init__(self, app, rows, index, work):
        self.app = app
        self.index = index
        self.state = "idle"
        self.view_pos = None      # None=現在の作業、数値=記録の何件目を表示中か
        self.draft = None         # 記録を見ている間、現在の作業内容を退避
        self.draft_state = "idle"

        def cell(row):
            w = QtWidgets.QWidget()
            w.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            lay = QtWidgets.QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(3)
            rows[row].layout().addWidget(w, 0, index)
            return lay

        # 一番上: インジケータ
        lay = cell("indicator")
        self.indicator = QtWidgets.QLabel()
        self.indicator.setAlignment(QtCore.Qt.AlignCenter)
        self.indicator.setMinimumHeight(30)
        lay.addWidget(self.indicator)
        name = label(f"作業{index + 1}")
        name.setAlignment(QtCore.Qt.AlignCenter)
        lay.addWidget(name)

        # (1) タイトル(登録済みから選択)+ 定型プロンプト
        lay = cell("prompt")
        lay.addWidget(label("プロンプトタイトル(▼で登録済みから選択)"))
        trow = QtWidgets.QHBoxLayout()
        self.title_combo = QtWidgets.QComboBox()
        self.title_combo.setEditable(True)
        self.title_combo.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
        self.title_combo.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        f = self.title_combo.font()
        f.setBold(True)
        self.title_combo.setFont(f)
        self.title_combo.activated.connect(self.on_template_selected)
        trow.addWidget(self.title_combo, 1)
        b = QtWidgets.QPushButton("登録")
        b.setToolTip("今のタイトルと定型プロンプトを登録(同じタイトルは上書き)")
        b.clicked.connect(self.register_template)
        trow.addWidget(b)
        b = QtWidgets.QPushButton("削除")
        b.setToolTip("このタイトルの登録を削除")
        b.clicked.connect(self.delete_template)
        trow.addWidget(b)
        lay.addLayout(trow)
        lay.addWidget(label("定型プロンプト(編集可)"))
        self.prompt_box = UndoText()
        lay.addWidget(self.prompt_box, 1)

        # (2) 補足情報 + 生成ボタン
        lay = cell("extra")
        lay.addWidget(label("補足情報(毎回入力)"))
        self.extra_box = UndoText(bg="#fffde7")
        lay.addWidget(self.extra_box, 1)
        brow = QtWidgets.QHBoxLayout()
        self.gen_btn = QtWidgets.QPushButton("生成")
        self.gen_btn.setStyleSheet("QPushButton { background: #1976d2; color: white; padding: 4px; }"
                                   "QPushButton:disabled { background: #90a4ae; }")
        self.gen_btn.clicked.connect(self.generate)
        brow.addWidget(self.gen_btn, 1)
        b = QtWidgets.QPushButton("補足クリア")
        b.clicked.connect(lambda: self.extra_box.set_content(""))
        brow.addWidget(b)
        lay.addLayout(brow)

        # (3) 解答
        lay = cell("answer")
        lay.addWidget(label("解答(Ctrl+C でコピー)"))
        self.answer_box = AnswerText(self.on_copy)
        lay.addWidget(self.answer_box, 1)

        # 一番下: 戻る / 進む
        lay = cell("nav")
        nrow = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("◀ 戻る")
        b.clicked.connect(self.go_back)
        nrow.addWidget(b, 1)
        self.pos_label = QtWidgets.QLabel()
        self.pos_label.setAlignment(QtCore.Qt.AlignCenter)
        self.pos_label.setMinimumWidth(60)
        nrow.addWidget(self.pos_label)
        b = QtWidgets.QPushButton("進む ▶")
        b.clicked.connect(self.go_forward)
        nrow.addWidget(b, 1)
        lay.addLayout(nrow)

        self.refresh_titles()
        self.title_combo.setEditText(work.get("title", ""))
        self.prompt_box.set_content(work.get("prompt", ""), undoable=False)
        self.set_state("idle")
        self.update_pos_label()

    # --- 状態 ---
    def set_state(self, state, text=None):
        self.state = state
        t, bg, fg = STATES[state]
        self.indicator.setText(text or t)
        self.indicator.setStyleSheet(
            f"QLabel {{ background: {bg}; color: {fg}; font-weight: bold; font-size: 11pt; border-radius: 4px; }}")

    def title(self):
        return self.title_combo.currentText().strip()

    def current_fields(self):
        return {
            "title": self.title(),
            "prompt": self.prompt_box.text(),
            "extra": self.extra_box.text(),
            "answer": self.answer_box.text(),
        }

    def show_fields(self, f):
        self.title_combo.setEditText(f.get("title", ""))
        self.prompt_box.set_content(f.get("prompt", ""))
        self.extra_box.set_content(f.get("extra", ""))
        self.answer_box.set_content(f.get("answer", ""))

    def to_dict(self):
        """設定として保存する現在のタイトルと定型プロンプト(記録表示中は退避した内容)。"""
        f = self.draft if self.view_pos is not None else self.current_fields()
        return {"title": f["title"], "prompt": f["prompt"]}

    # --- 定型プロンプトの登録・選択 ---
    def refresh_titles(self):
        text = self.title_combo.currentText()
        self.title_combo.blockSignals(True)
        self.title_combo.clear()
        self.title_combo.addItems([t["title"] for t in self.app.templates()])
        self.title_combo.setEditText(text)
        self.title_combo.blockSignals(False)

    def on_template_selected(self, idx):
        title = self.title_combo.itemText(idx)
        for t in self.app.templates():
            if t["title"] == title:
                self.prompt_box.set_content(t["prompt"])
                self.title_combo.setEditText(title)
                break

    def register_template(self):
        title = self.title()
        if not title:
            QtWidgets.QMessageBox.warning(self.app, APP_TITLE, "プロンプトタイトルを入力してください。")
            return
        prompt = self.prompt_box.text()
        temps = self.app.templates()
        for t in temps:
            if t["title"] == title:
                if t["prompt"] != prompt and QtWidgets.QMessageBox.question(
                        self.app, APP_TITLE, f"「{title}」は登録済みです。上書きしますか?") \
                        != QtWidgets.QMessageBox.Yes:
                    return
                t["prompt"] = prompt
                break
        else:
            temps.append({"title": title, "prompt": prompt})
        self.app.templates_changed()

    def delete_template(self):
        title = self.title()
        temps = self.app.templates()
        if not any(t["title"] == title for t in temps):
            QtWidgets.QMessageBox.information(self.app, APP_TITLE, f"「{title}」は登録されていません。")
            return
        if QtWidgets.QMessageBox.question(self.app, APP_TITLE, f"登録「{title}」を削除しますか?\n"
                                          "(入力欄の内容はそのまま残ります)") != QtWidgets.QMessageBox.Yes:
            return
        temps[:] = [t for t in temps if t["title"] != title]
        self.app.templates_changed()

    # --- 記録の閲覧 ---
    def records(self):
        return [r for r in self.app.history if r.get("work") == self.index]

    def update_pos_label(self):
        n = len(self.records())
        self.pos_label.setText("最新" if self.view_pos is None else f"{self.view_pos + 1}/{n}")

    def go_back(self):
        recs = self.records()
        if not recs or self.state == "generating":
            return
        if self.view_pos is None:
            self.draft = self.current_fields()
            self.draft_state = self.state
            self.view_pos = len(recs) - 1
        elif self.view_pos > 0:
            self.view_pos -= 1
        else:
            return
        self.show_record(recs[self.view_pos])

    def go_forward(self):
        if self.view_pos is None:
            return
        recs = self.records()
        if self.view_pos < len(recs) - 1:
            self.view_pos += 1
            self.show_record(recs[self.view_pos])
        else:
            self.view_pos = None
            self.show_fields(self.draft)
            self.draft = None
            self.set_state(self.draft_state)
            self.update_pos_label()

    def show_record(self, rec):
        self.show_fields(rec)
        self.set_state("history", f"● 記録を表示中 {rec.get('time', '')}")
        self.update_pos_label()

    # --- 生成 ---
    def generate(self):
        if self.state == "generating":
            return
        api_key = self.app.api_key()
        if not api_key:
            QtWidgets.QMessageBox.warning(self.app, APP_TITLE, "APIキーを画面上部に入力してください。")
            return
        f = self.current_fields()
        text = build_request(f["prompt"], f["extra"])
        if not text:
            QtWidgets.QMessageBox.warning(self.app, APP_TITLE, "プロンプトか補足情報を入力してください。")
            return
        # 記録を表示したまま生成したら、その内容を現在の作業として扱う
        self.view_pos = None
        self.draft = None
        self.update_pos_label()
        self.app.save()
        model = self.app.model()
        self.set_state("generating")
        self.gen_btn.setEnabled(False)
        threading.Thread(target=self._worker, args=(api_key, model, text, f), daemon=True).start()

    def _worker(self, api_key, model, text, fields):
        try:
            result, ok = call_gemini(api_key, model, text), True
        except Exception as e:  # 通信エラー・キー誤りなど
            result, ok = f"エラー: {e}", False
        # 画面は別スレッドから触れないため、結果はキュー経由でメインスレッドへ渡す
        self.app.results.put((self, result, ok, model, fields))

    def finish(self, result, ok, model, fields):
        if self.view_pos is not None:  # 生成中に記録を開いた場合は現在の作業へ戻す
            self.view_pos = None
            self.show_fields(self.draft)
            self.draft = None
        self.answer_box.set_content(result)
        self.gen_btn.setEnabled(True)
        self.set_state("done" if ok else "error")
        if ok:
            self.app.add_history({
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "work": self.index,
                "title": fields["title"],
                "prompt": fields["prompt"],
                "extra": fields["extra"],
                "answer": result,
                "model": model,
            })
        self.update_pos_label()

    def on_copy(self):
        """解答欄の Ctrl+C。選択があればその部分、無ければ解答全体をコピー。"""
        cur = self.answer_box.textCursor()
        text = cur.selectedText().replace(" ", "\n") if cur.hasSelection() else self.answer_box.text()
        if not text.strip():
            return
        QtWidgets.QApplication.clipboard().setText(text)
        if self.view_pos is None:
            self.set_state("copied")
        else:
            self.set_state("copied", "● コピー済み(記録)")
            self.state = "history"


# ---------------------------------------------------------------- 画面全体
class App(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = load_settings()
        self.history = load_history()
        self.results = queue.Queue()
        self.layout_data = read_json(layout_path(), {})
        if not isinstance(self.layout_data, dict):
            self.layout_data = {}

        self.setWindowTitle(APP_TITLE)
        self.resize(1500, 850)
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        vbox = QtWidgets.QVBoxLayout(central)
        vbox.setContentsMargins(6, 6, 6, 6)
        vbox.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(label("Gemini APIキー:"))
        self.key_edit = QtWidgets.QLineEdit(self.settings.get("api_key") or os.environ.get("GEMINI_API_KEY", ""))
        self.key_edit.setEchoMode(QtWidgets.QLineEdit.Password)
        self.key_edit.setMinimumWidth(320)
        top.addWidget(self.key_edit)
        top.addSpacing(12)
        top.addWidget(label("モデル:"))
        self.model_edit = QtWidgets.QLineEdit(self.settings.get("model") or DEFAULT_MODEL)
        self.model_edit.setMinimumWidth(180)
        top.addWidget(self.model_edit)
        b = QtWidgets.QPushButton("設定を保存")
        b.clicked.connect(self.save)
        top.addSpacing(12)
        top.addWidget(b)
        top.addStretch(1)
        vbox.addLayout(top)

        # 行: インジケータ / [定型プロンプト | 補足情報 | 解答](境界線ドラッグ可)/ 戻る進む
        # 境界線は画面幅いっぱいの1本ずつで、作業1〜5に共通(値は1つ)。
        def row_widget():
            w = QtWidgets.QWidget()
            g = QtWidgets.QGridLayout(w)
            g.setContentsMargins(0, 2, 0, 2)
            g.setHorizontalSpacing(8)
            for i in range(NUM_WORKS):
                g.setColumnStretch(i, 1)
            return w

        rows = {name: row_widget() for name in ("indicator", "prompt", "extra", "answer", "nav")}
        vbox.addWidget(rows["indicator"])
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)
        self.splitter.setStyleSheet("QSplitter::handle { background: #b0bec5; }"
                                    "QSplitter::handle:hover { background: #78909c; }")
        for name in ("prompt", "extra", "answer"):
            self.splitter.addWidget(rows[name])
        vbox.addWidget(self.splitter, 1)
        vbox.addWidget(rows["nav"])

        self.panels = []
        for i in range(NUM_WORKS):
            self.panels.append(WorkPanel(self, rows, i, self.settings["works"][i]))

        self.restore_layout()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.poll_results)
        self.timer.start(100)

    # --- 配置(PCごと) ---
    def restore_layout(self):
        geo = self.layout_data.get("geometry")
        if isinstance(geo, str) and "x" not in geo:  # Ver 1.x の "1500x850+0+0" 形式は使わない
            try:
                self.restoreGeometry(QtCore.QByteArray.fromHex(geo.encode()))
            except Exception:
                pass

    def restore_splitter(self):
        """ウインドウが表示されて大きさが決まってから境界線の位置を戻す。"""
        sizes = self.layout_data.get("splitter")
        if isinstance(sizes, list) and len(sizes) == 3 and all(isinstance(v, int) and v > 0 for v in sizes):
            self.splitter.setSizes(sizes)
        else:
            self.splitter.setSizes([300, 250, 300])

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_splitter_restored", False):
            self._splitter_restored = True
            QtCore.QTimer.singleShot(0, self.restore_splitter)

    def save_layout(self):
        write_json(layout_path(), {
            "geometry": bytes(self.saveGeometry().toHex()).decode(),
            "splitter": self.splitter.sizes(),
        })

    # --- 設定 ---
    def api_key(self):
        return self.key_edit.text().strip()

    def model(self):
        return self.model_edit.text().strip() or DEFAULT_MODEL

    def templates(self):
        return self.settings["templates"]

    def templates_changed(self):
        self.save()
        for p in self.panels:
            p.refresh_titles()

    def save(self):
        self.settings["api_key"] = self.api_key()
        self.settings["model"] = self.model()
        self.settings["works"] = [p.to_dict() for p in self.panels]
        write_json(SETTINGS_PATH, self.settings)

    def add_history(self, rec):
        self.history.append(rec)
        write_json(HISTORY_PATH, self.history)

    def poll_results(self):
        while True:
            try:
                panel, *args = self.results.get_nowait()
            except queue.Empty:
                break
            panel.finish(*args)

    def closeEvent(self, e):
        self.save()
        self.save_layout()
        e.accept()


def main():
    qapp = QtWidgets.QApplication(sys.argv)
    # Windows のダークモードでは文字が白になり、明るい背景の欄で入力した文字が見えなくなるため、
    # OS の配色に関係なく明るい配色に固定する
    try:
        qapp.styleHints().setColorScheme(QtCore.Qt.ColorScheme.Light)  # Qt 6.8 以降
    except AttributeError:
        pass
    qapp.setStyle("Fusion")
    qapp.setPalette(qapp.style().standardPalette())
    if sys.platform == "win32":
        qapp.setFont(QtGui.QFont("Meiryo UI", 10))
    win = App()
    win.show()
    sys.exit(qapp.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            QtWidgets.QMessageBox.critical(None, APP_TITLE, f"予期しないエラー:\n{e}")
        except Exception:
            show_error_fallback(f"予期しないエラー:\n{e}")
        raise
