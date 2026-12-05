#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gemini 連続ワーク作成アプリ

1つのウインドウに5つの作業場所を並べ、それぞれに定型プロンプトを設定できる。
各作業場所:
  ・一番上のインジケータ(アイドル / 解答生成中 / 解答生成済み / コピー済み)
  ・定型プロンプト(編集可能。自動保存)
  ・補足情報の入力欄
  ・生成ボタン: 「定型プロンプト + 補足情報」を Gemini に送り、解答を一番下に表示
  ・コピーボタン: 解答をクリップボードへコピー

必要なもの: Python 3.9以上(tkinter同梱の通常版)。google-genai は起動時に自動インストール。
APIキー: 画面上部の欄に入力(Google AI Studio で取得)。環境変数 GEMINI_API_KEY でも可。
設定(プロンプト・APIキー・モデル名)は本ファイルと同じフォルダの gemini_work_settings.json に保存。
"""

import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext

VERSION = "1.0.1"
APP_TITLE = f"Gemini 連続ワーク作成 Ver {VERSION}"
NUM_WORKS = 5
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# 新規ユーザーには提供終了したモデル。保存済み設定にあれば DEFAULT_MODEL に置き換える
RETIRED_MODELS = {"gemini-2.5-flash"}
SETTINGS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(sys.argv[0] if getattr(sys, "frozen", False) else __file__)),
    "gemini_work_settings.json",
)

# インジケータの状態: (表示文字, 背景色, 文字色)
STATES = {
    "idle": ("● アイドル", "#d9d9d9", "#333333"),
    "generating": ("● 解答生成中…", "#ffb74d", "#000000"),
    "done": ("● 解答生成済み", "#66bb6a", "#ffffff"),
    "copied": ("● コピー済み", "#42a5f5", "#ffffff"),
    "error": ("● エラー", "#e57373", "#ffffff"),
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


def load_settings():
    data = {"api_key": "", "model": DEFAULT_MODEL, "works": []}
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data.update(json.load(f))
    except (OSError, ValueError):
        pass
    works = list(data.get("works") or [])
    while len(works) < NUM_WORKS:
        works.append({"title": f"作業{len(works) + 1}", "prompt": ""})
    data["works"] = works[:NUM_WORKS]
    if (data.get("model") or "").strip() in RETIRED_MODELS:
        data["model"] = DEFAULT_MODEL
    return data


def save_settings(data):
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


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


class WorkPanel:
    """1つの作業場所。"""

    def __init__(self, app, parent, index, work):
        self.app = app
        self.index = index
        self.state = "idle"
        frame = tk.Frame(parent, bd=1, relief="groove", padx=4, pady=4)
        self.frame = frame

        # 一番上: インジケータ
        self.indicator = tk.Label(frame, font=("Meiryo", 11, "bold"), pady=4)
        self.indicator.pack(fill="x")

        # 作業名
        self.title_var = tk.StringVar(value=work.get("title", f"作業{index + 1}"))
        tk.Entry(frame, textvariable=self.title_var, font=("Meiryo", 10, "bold"),
                 justify="center").pack(fill="x", pady=(4, 2))

        # 定型プロンプト(編集可能)
        tk.Label(frame, text="定型プロンプト(編集可)", anchor="w").pack(fill="x")
        self.prompt_box = scrolledtext.ScrolledText(frame, height=8, wrap="word", font=("Meiryo", 9))
        self.prompt_box.insert("1.0", work.get("prompt", ""))
        self.prompt_box.pack(fill="both", expand=False)

        # 補足情報
        tk.Label(frame, text="補足情報(毎回入力)", anchor="w").pack(fill="x", pady=(6, 0))
        self.extra_box = scrolledtext.ScrolledText(frame, height=6, wrap="word", font=("Meiryo", 9),
                                                   bg="#fffde7")
        self.extra_box.pack(fill="both", expand=False)

        # ボタン(テキストボックスの下)
        btns = tk.Frame(frame)
        btns.pack(fill="x", pady=4)
        self.gen_btn = tk.Button(btns, text="生成", width=8, bg="#1976d2", fg="white",
                                 command=self.generate)
        self.gen_btn.pack(side="left", expand=True, fill="x", padx=(0, 2))
        self.copy_btn = tk.Button(btns, text="コピー", width=8, command=self.copy)
        self.copy_btn.pack(side="left", expand=True, fill="x", padx=(2, 0))
        tk.Button(btns, text="補足クリア", command=lambda: self.extra_box.delete("1.0", "end")
                  ).pack(side="left", padx=(4, 0))

        # 一番下: 解答
        tk.Label(frame, text="解答", anchor="w").pack(fill="x")
        self.answer_box = scrolledtext.ScrolledText(frame, height=14, wrap="word", font=("Meiryo", 9),
                                                    bg="#f5f5f5")
        self.answer_box.pack(fill="both", expand=True)

        self.set_state("idle")

    def set_state(self, state):
        self.state = state
        text, bg, fg = STATES[state]
        self.indicator.config(text=text, bg=bg, fg=fg)

    def to_dict(self):
        return {"title": self.title_var.get(), "prompt": self.prompt_box.get("1.0", "end-1c")}

    def generate(self):
        if self.state == "generating":
            return
        api_key = self.app.api_key()
        if not api_key:
            messagebox.showwarning(APP_TITLE, "APIキーを画面上部に入力してください。")
            return
        text = build_request(self.prompt_box.get("1.0", "end-1c"), self.extra_box.get("1.0", "end-1c"))
        if not text:
            messagebox.showwarning(APP_TITLE, "プロンプトか補足情報を入力してください。")
            return
        self.app.save()
        model = self.app.model()
        self.set_state("generating")
        self.gen_btn.config(state="disabled")
        self.answer_box.delete("1.0", "end")
        threading.Thread(target=self._worker, args=(api_key, model, text), daemon=True).start()

    def _worker(self, api_key, model, text):
        try:
            result, ok = call_gemini(api_key, model, text), True
        except Exception as e:  # 通信エラー・キー誤りなど
            result, ok = f"エラー: {e}", False
        self.app.root.after(0, self._finish, result, ok)

    def _finish(self, result, ok):
        self.answer_box.delete("1.0", "end")
        self.answer_box.insert("1.0", result)
        self.gen_btn.config(state="normal")
        self.set_state("done" if ok else "error")

    def copy(self):
        text = self.answer_box.get("1.0", "end-1c")
        if not text.strip():
            return
        root = self.app.root
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()  # ウインドウを閉じてもクリップボードに残すため
        self.set_state("copied")


class App:
    def __init__(self):
        self.settings = load_settings()
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry("1500x850")

        top = tk.Frame(self.root, padx=6, pady=4)
        top.pack(fill="x")
        tk.Label(top, text="Gemini APIキー:").pack(side="left")
        self.key_var = tk.StringVar(value=self.settings.get("api_key") or os.environ.get("GEMINI_API_KEY", ""))
        tk.Entry(top, textvariable=self.key_var, show="*", width=45).pack(side="left", padx=4)
        tk.Label(top, text="モデル:").pack(side="left", padx=(12, 0))
        self.model_var = tk.StringVar(value=self.settings.get("model") or DEFAULT_MODEL)
        tk.Entry(top, textvariable=self.model_var, width=22).pack(side="left", padx=4)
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

    def api_key(self):
        return self.key_var.get().strip()

    def model(self):
        return self.model_var.get().strip() or DEFAULT_MODEL

    def save(self):
        self.settings["api_key"] = self.api_key()
        self.settings["model"] = self.model()
        self.settings["works"] = [p.to_dict() for p in self.panels]
        save_settings(self.settings)

    def on_close(self):
        self.save()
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
