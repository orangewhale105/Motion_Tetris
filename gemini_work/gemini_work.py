#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gemini 連続ワーク作成アプリ

1つのウインドウに5つの作業場所を並べ、それぞれに定型プロンプトを設定できる。
各作業場所(上から):
  ・インジケータ(アイドル / 解答生成中 / 解答生成済み / コピー済み)
  ・プロンプトタイトル(1行)と定型プロンプト(編集可能。起動時に前回の内容を表示)
  ・補足情報の入力欄
  ・生成ボタン: 「定型プロンプト + 補足情報」を Gemini に送り、解答を一番下に表示
  ・解答(Ctrl+C でコピー → 「コピー済み」。選択なしなら解答全体をコピー)
  ・戻る / 進む: 過去の指示と生成結果を表示
3つの欄の境界はドラッグで変更でき(作業1〜5すべて同時に動く)、PCごとに記録して次回起動時に復元する。
各テキスト欄は Ctrl+Z / Ctrl+Y で30ステップまで元に戻す・やり直しができる。

必要なもの: Python 3.9以上(tkinter同梱の通常版)。google-genai は起動時に自動インストール。
APIキー: 画面上部の欄に入力(Google AI Studio で取得)。環境変数 GEMINI_API_KEY でも可。

保存ファイル:
  本ファイルと同じフォルダ
    gemini_work_settings.json … APIキー・モデル名・各作業のタイトルと定型プロンプト
    gemini_work_history.json  … 記録(日時・タイトル・定型プロンプト・補足情報・解答)
  PCごと(Windows: %APPDATA%\\GeminiWork、他: ~/.config/GeminiWork)
    layout.json … ウインドウの大きさと境界の位置
"""

import datetime
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox

VERSION = "1.1.1"
APP_TITLE = f"Gemini 連続ワーク作成 Ver {VERSION}"
NUM_WORKS = 5
UNDO_STEPS = 30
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


def ensure_genai():
    """google-genai が無ければ pip install する。"""
    try:
        from google import genai  # noqa: F401
        return True
    except ImportError:
        pass
    if getattr(sys, "frozen", False):
        return False
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "google-genai"])
        from google import genai  # noqa: F401
        return True
    except Exception:
        return False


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


def make_text(parent, height, bg="white", font=("Meiryo", 9)):
    """スクロールバー付き・30ステップの元に戻す付きテキスト欄。"""
    holder = tk.Frame(parent)
    text = tk.Text(holder, height=height, wrap="word", font=font, bg=bg,
                   undo=True, maxundo=UNDO_STEPS, autoseparators=True)
    sb = tk.Scrollbar(holder, command=text.yview)
    text.config(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)
    bind_undo_keys(text)
    return holder, text


def bind_undo_keys(text):
    def undo(_e):
        try:
            text.edit_undo()
        except tk.TclError:
            pass
        return "break"

    def redo(_e):
        try:
            text.edit_redo()
        except tk.TclError:
            pass
        return "break"

    for seq in ("<Control-z>", "<Control-Z>"):
        text.bind(seq, undo)
    for seq in ("<Control-y>", "<Control-Y>"):
        text.bind(seq, redo)


def set_text(text, value, undoable=True):
    """内容を置き換える。undoable なら Ctrl+Z で1ステップとして戻せる。"""
    text.config(autoseparators=False)
    text.edit_separator()
    text.delete("1.0", "end")
    text.insert("1.0", value)
    text.edit_separator()
    text.config(autoseparators=True)
    if not undoable:
        text.edit_reset()


def get_text(text):
    return text.get("1.0", "end-1c")


class WorkPanel:
    """1つの作業場所。"""

    def __init__(self, app, parent, index, work):
        self.app = app
        self.index = index
        self.state = "idle"
        self.view_pos = None      # None=現在の作業、数値=記録の何件目を表示中か
        self.draft = None         # 記録を見ている間、現在の作業内容を退避
        frame = tk.Frame(parent, bd=1, relief="groove", padx=4, pady=4)
        self.frame = frame

        # 一番上: インジケータ
        self.indicator = tk.Label(frame, font=("Meiryo", 11, "bold"), pady=4)
        self.indicator.pack(fill="x")
        tk.Label(frame, text=f"作業{index + 1}", font=("Meiryo", 9)).pack(fill="x")

        # 一番下: 戻る / 進む
        nav = tk.Frame(frame)
        nav.pack(side="bottom", fill="x", pady=(4, 0))
        tk.Button(nav, text="◀ 戻る", command=self.go_back).pack(side="left", expand=True, fill="x")
        self.pos_label = tk.Label(nav, width=9)
        self.pos_label.pack(side="left")
        tk.Button(nav, text="進む ▶", command=self.go_forward).pack(side="left", expand=True, fill="x")

        # 3つの欄(境界はドラッグで変更可)
        self.paned = tk.PanedWindow(frame, orient="vertical", sashwidth=7, sashrelief="raised",
                                    showhandle=False, bd=0)
        self.paned.pack(fill="both", expand=True, pady=(4, 0))
        # 境界をドラッグしたら作業1〜5すべてを同じ位置にそろえる
        # (ウィジェットのバインドは標準の移動処理より先に走るため after_idle で後から合わせる)
        for seq in ("<B1-Motion>", "<ButtonRelease-1>"):
            self.paned.bind(seq, lambda e: app.root.after_idle(app.sync_sashes, self), add="+")

        # (1) タイトル + 定型プロンプト
        p1 = tk.Frame(self.paned)
        tk.Label(p1, text="プロンプトタイトル", anchor="w").pack(fill="x")
        self.title_box = tk.Text(p1, height=1, wrap="none", font=("Meiryo", 10, "bold"),
                                 undo=True, maxundo=UNDO_STEPS)
        self.title_box.pack(fill="x")
        self.title_box.bind("<Return>", lambda e: "break")  # 1行に限る
        bind_undo_keys(self.title_box)
        tk.Label(p1, text="定型プロンプト(編集可)", anchor="w").pack(fill="x", pady=(4, 0))
        h, self.prompt_box = make_text(p1, 6)
        h.pack(fill="both", expand=True)
        self.paned.add(p1, minsize=60, stretch="always")

        # (2) 補足情報 + 生成ボタン
        p2 = tk.Frame(self.paned)
        tk.Label(p2, text="補足情報(毎回入力)", anchor="w").pack(fill="x")
        btns = tk.Frame(p2)
        btns.pack(side="bottom", fill="x", pady=4)
        self.gen_btn = tk.Button(btns, text="生成", bg="#1976d2", fg="white", command=self.generate)
        self.gen_btn.pack(side="left", expand=True, fill="x")
        tk.Button(btns, text="補足クリア", command=self.clear_extra).pack(side="left", padx=(4, 0))
        h, self.extra_box = make_text(p2, 4, bg="#fffde7")
        h.pack(fill="both", expand=True)
        self.paned.add(p2, minsize=60, stretch="always")

        # (3) 解答
        p3 = tk.Frame(self.paned)
        tk.Label(p3, text="解答(Ctrl+C でコピー)", anchor="w").pack(fill="x")
        h, self.answer_box = make_text(p3, 10, bg="#f5f5f5")
        h.pack(fill="both", expand=True)
        for seq in ("<Control-c>", "<Control-C>"):
            self.answer_box.bind(seq, self.on_copy)
        self.paned.add(p3, minsize=60, stretch="always")

        set_text(self.title_box, work.get("title", ""), undoable=False)
        set_text(self.prompt_box, work.get("prompt", ""), undoable=False)
        self.set_state("idle")
        self.update_pos_label()

    # --- 状態 ---
    def set_state(self, state):
        self.state = state
        text, bg, fg = STATES[state]
        self.indicator.config(text=text, bg=bg, fg=fg)

    def current_fields(self):
        return {
            "title": get_text(self.title_box).strip(),
            "prompt": get_text(self.prompt_box),
            "extra": get_text(self.extra_box),
            "answer": get_text(self.answer_box),
        }

    def show_fields(self, f):
        set_text(self.title_box, f.get("title", ""))
        set_text(self.prompt_box, f.get("prompt", ""))
        set_text(self.extra_box, f.get("extra", ""))
        set_text(self.answer_box, f.get("answer", ""))

    def to_dict(self):
        """設定として保存する現在のタイトルと定型プロンプト(記録表示中は退避した内容)。"""
        f = self.draft if self.view_pos is not None else self.current_fields()
        return {"title": f["title"], "prompt": f["prompt"]}

    # --- 記録の閲覧 ---
    def records(self):
        return [r for r in self.app.history if r.get("work") == self.index]

    def update_pos_label(self):
        n = len(self.records())
        self.pos_label.config(text="最新" if self.view_pos is None else f"{self.view_pos + 1}/{n}")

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
        self.set_state("history")
        self.update_pos_label()
        self.indicator.config(text=f"● 記録を表示中 {rec.get('time', '')}")

    def leave_history_view(self):
        """記録を表示したまま操作したら、その内容を現在の作業として扱う。"""
        self.view_pos = None
        self.draft = None
        self.update_pos_label()

    # --- 操作 ---
    def clear_extra(self):
        set_text(self.extra_box, "")

    def generate(self):
        if self.state == "generating":
            return
        api_key = self.app.api_key()
        if not api_key:
            messagebox.showwarning(APP_TITLE, "APIキーを画面上部に入力してください。")
            return
        f = self.current_fields()
        text = build_request(f["prompt"], f["extra"])
        if not text:
            messagebox.showwarning(APP_TITLE, "プロンプトか補足情報を入力してください。")
            return
        self.leave_history_view()
        self.app.save()
        model = self.app.model()
        self.set_state("generating")
        self.gen_btn.config(state="disabled")
        threading.Thread(target=self._worker, args=(api_key, model, text, f), daemon=True).start()

    def _worker(self, api_key, model, text, fields):
        try:
            result, ok = call_gemini(api_key, model, text), True
        except Exception as e:  # 通信エラー・キー誤りなど
            result, ok = f"エラー: {e}", False
        # tkinter は別スレッドから触れないため、結果はキュー経由でメインスレッドへ渡す
        self.app.results.put((self, result, ok, model, fields))

    def _finish(self, result, ok, model, fields):
        if self.view_pos is not None:  # 生成中に記録を開いた場合は現在の作業へ戻す
            self.view_pos = None
            self.show_fields(self.draft)
            self.draft = None
        set_text(self.answer_box, result)
        self.gen_btn.config(state="normal")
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

    def on_copy(self, _event):
        """解答欄の Ctrl+C。選択があればその部分、無ければ解答全体をコピー。"""
        box = self.answer_box
        if box.tag_ranges("sel"):
            text = box.get("sel.first", "sel.last")
        else:
            text = get_text(box)
        if not text.strip():
            return "break"
        root = self.app.root
        root.clipboard_clear()
        root.clipboard_append(text)
        if self.view_pos is None:
            self.set_state("copied")
        else:
            self.indicator.config(text="● コピー済み(記録)", bg=STATES["copied"][1], fg=STATES["copied"][2])
        return "break"

    # --- 境界の位置 ---
    def sash_positions(self):
        return [self.paned.sash_coord(i)[1] for i in range(2)]

    def restore_sashes(self, ys):
        try:
            for i, y in enumerate(ys[:2]):
                self.paned.sash_place(i, 0, int(y))
        except (tk.TclError, TypeError, ValueError):
            pass


class App:
    def __init__(self):
        self.settings = load_settings()
        self.history = load_history()
        self.results = queue.Queue()
        self.layout = read_json(layout_path(), {})
        if not isinstance(self.layout, dict):
            self.layout = {}

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry(self.layout.get("geometry") or "1500x850")

        top = tk.Frame(self.root, padx=6, pady=4)
        top.pack(fill="x")
        tk.Label(top, text="Gemini APIキー:").pack(side="left")
        self.key_var = tk.StringVar(value=self.settings.get("api_key") or os.environ.get("GEMINI_API_KEY", ""))
        tk.Entry(top, textvariable=self.key_var, show="*", width=45).pack(side="left", padx=4)
        tk.Label(top, text="モデル:").pack(side="left", padx=(12, 0))
        self.model_var = tk.StringVar(value=self.settings.get("model") or DEFAULT_MODEL)
        tk.Entry(top, textvariable=self.model_var, width=24).pack(side="left", padx=4)
        tk.Button(top, text="設定を保存", command=self.save).pack(side="left", padx=12)

        body = tk.Frame(self.root, padx=4, pady=4)
        body.pack(fill="both", expand=True)
        self.panels = []
        for i in range(NUM_WORKS):
            body.columnconfigure(i, weight=1, uniform="w")
            p = WorkPanel(self, body, i, self.settings["works"][i])
            p.frame.grid(row=0, column=i, sticky="nsew", padx=2)
            self.panels.append(p)
        body.rowconfigure(0, weight=1)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 画面が表示されて大きさが決まってから境界を復元する
        self.root.after(200, self.restore_layout)
        self._poll_id = self.root.after(100, self.poll_results)

    def poll_results(self):
        while True:
            try:
                panel, *args = self.results.get_nowait()
            except queue.Empty:
                break
            panel._finish(*args)
        self._poll_id = self.root.after(100, self.poll_results)

    def restore_layout(self):
        self.root.update_idletasks()
        ys = self.layout.get("sash")
        if not ys and self.layout.get("sashes"):  # Ver 1.1.0 の形式(作業ごと)
            ys = self.layout["sashes"][0]
        if ys:
            for p in self.panels:
                p.restore_sashes(ys)

    def sync_sashes(self, source):
        """source の境界位置を他の作業場所にも反映する。"""
        try:
            ys = source.sash_positions()
        except tk.TclError:
            return
        for p in self.panels:
            if p is not source and p.sash_positions() != ys:
                p.restore_sashes(ys)

    def api_key(self):
        return self.key_var.get().strip()

    def model(self):
        return self.model_var.get().strip() or DEFAULT_MODEL

    def add_history(self, rec):
        self.history.append(rec)
        write_json(HISTORY_PATH, self.history)

    def save(self):
        self.settings["api_key"] = self.api_key()
        self.settings["model"] = self.model()
        self.settings["works"] = [p.to_dict() for p in self.panels]
        write_json(SETTINGS_PATH, self.settings)

    def save_layout(self):
        try:
            self.layout = {
                "geometry": self.root.geometry(),
                "sash": self.panels[0].sash_positions(),
            }
            write_json(layout_path(), self.layout)
        except tk.TclError:
            pass

    def on_close(self):
        self.save()
        self.save_layout()
        self.root.after_cancel(self._poll_id)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    if not ensure_genai():
        messagebox.showerror(APP_TITLE, "google-genai をインストールできませんでした。\n"
                             "コマンドで pip install google-genai を実行してください。")
        return
    App().run()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try:
            messagebox.showerror(APP_TITLE, f"予期しないエラー:\n{e}")
        except Exception:
            print(e)
        raise
