# -*- coding: utf-8 -*-
"""
subtitle_translator/main.py
GUI 主程序（tkinter，无需额外 GUI 依赖）

主界面：任务文件 + 翻译模型选择 + 开始/停止 + 运行日志
配置对话框：多模型管理（Ollama / OpenAI 兼容）+ 通用参数
"""

from __future__ import annotations

import copy
import json
import os
import queue
import sys
import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from engine import MEDIA_EXTENSIONS, Transcriber, build_translator, process_file


def _config_path() -> Path:
    """配置文件路径：源码运行放在脚本旁，打包后放在用户家目录（保证可写）。"""
    if getattr(sys, "frozen", False):
        base = Path.home() / ".subtitle_translator"
        base.mkdir(parents=True, exist_ok=True)
        return base / "config.json"
    return Path(__file__).with_name("config.json")


CONFIG_FILE = _config_path()

# 打包后把 HuggingFace 缓存固定到用户家目录，避免依赖临时目录
os.environ.setdefault("HF_HOME", str(Path.home() / ".cache" / "huggingface"))


def _default_model() -> dict:
    return {
        "id": "ollama-hy-mt2",
        "name": "本地 Ollama · hy-mt2:1.8b",
        "type": "ollama",
        "url": "http://127.0.0.1:11434",
        "model": "maternion/hy-mt2:1.8b",
        "api_key": "",
        "batch_size": 20,
        "temperature": 0.2,
        "num_ctx": 4096,
        "timeout": 180,
    }


def _openai_example() -> dict:
    return {
        "id": "openai-example",
        "name": "OpenAI 兼容 API（示例，请修改）",
        "type": "openai",
        "url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "api_key": "",
        "batch_size": 20,
        "temperature": 0.2,
        "num_ctx": 4096,
        "timeout": 180,
    }


DEFAULT_CONFIG = {
    "whisper_model": "medium",
    "device": "cpu",
    "compute_type": "int8",
    "source_language": "auto",
    "target_language": "zh-CN",
    "glossary": "",
    "output_mode": "bilingual",
    "enable_translation": True,
    "vad_filter": True,
    "prefer_embedded_subtitle": True,
    "output_dir": "",
    "models": [_default_model(), _openai_example()],
    "active_model_id": "ollama-hy-mt2",
}

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3", "large-v2", "turbo", "distil-large-v3"]
DEVICES = ["cpu", "cuda"]
COMPUTE_TYPES = ["int8", "float16", "float32", "int8_float16"]
LANGUAGES = ["auto", "zh", "en", "ja", "ko", "fr", "de", "es", "ru", "it", "pt", "ar", "th", "vi", "id", "hi"]
TARGETS = ["zh-CN", "en", "ja", "ko", "fr", "de", "es", "ru", "it", "pt", "ar", "th", "vi", "id", "hi"]
OUTPUT_MODES = ["bilingual", "source", "translation", "all"]
MODEL_TYPES = ["ollama", "openai"]

# 配置对话框里的模型字段：(键, 标签, 控件类型, 宽度)
MODEL_FIELDS = [
    ("name", "名称", "entry", 34),
    ("type", "类型", "combo", 18),
    ("url", "API 地址", "entry", 34),
    ("model", "模型名", "entry", 34),
    ("api_key", "API Key", "entry", 34),
    ("batch_size", "每批条数", "entry", 12),
    ("temperature", "温度", "entry", 12),
    ("num_ctx", "上下文", "entry", 12),
    ("timeout", "超时(秒)", "entry", 12),
]


def load_config() -> dict:
    """读取配置，并把旧版扁平 ollama 配置迁移为多模型结构。"""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"读取配置失败，使用默认值：{exc}")
            saved = {}
    else:
        saved = {}

    old_url = saved.pop("ollama_url", None)
    old_model = saved.pop("ollama_model", None)
    cfg.update(saved)

    # 迁移：旧配置的 ollama_url / ollama_model 覆盖到默认 Ollama 模型
    if old_url or old_model:
        target = next((m for m in cfg.get("models", []) if m.get("type", "ollama") == "ollama"), None)
        if target is None:
            target = _default_model()
            cfg.setdefault("models", []).insert(0, target)
        if old_url:
            target["url"] = old_url
        if old_model:
            target["model"] = old_model

    if not cfg.get("models"):
        cfg["models"] = [_default_model()]
    if not any(m.get("id") == cfg.get("active_model_id") for m in cfg["models"]):
        cfg["active_model_id"] = cfg["models"][0]["id"]
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"保存配置失败：{exc}")


# ---------------------------------------------------------------------------
# 配置对话框
# ---------------------------------------------------------------------------
class ConfigDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk, cfg: dict):
        super().__init__(parent)
        self.title("配置")
        self.transient(parent)
        self.geometry("900x660")
        self.minsize(800, 580)
        self.result: dict | None = None
        self.cfg = copy.deepcopy(cfg)

        self.mvars: dict[str, tk.Variable] = {}
        self.gvars: dict[str, tk.Variable] = {}
        self._build()
        self.grab_set()

    # ---------------- 构建 ----------------
    def _build(self):
        nb = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 6))

        models_tab = ttk.Frame(nb, padding=10)
        general_tab = ttk.Frame(nb, padding=10)
        nb.add(models_tab, text="翻译模型（支持多个）")
        nb.add(general_tab, text="通用设置")

        self._build_models_tab(models_tab)
        self._build_general_tab(general_tab)

        btn_row = ttk.Frame(self)
        btn_row.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(btn_row, text="取消", command=self.destroy).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="保存", command=self._on_save).pack(side=tk.RIGHT)

    def _build_models_tab(self, parent: ttk.Frame):
        left = ttk.Frame(parent)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 10))
        right = ttk.LabelFrame(parent, text="模型参数", padding=10)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        ttk.Label(left, text="已配置的模型：").pack(anchor=tk.W)
        self.model_list = tk.Listbox(left, height=16, exportselection=False)
        self.model_list.pack(fill=tk.BOTH, expand=True, pady=(4, 6))
        self.model_list.bind("<<ListboxSelect>>", lambda e: self._load_model_fields())
        sb = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.model_list.yview)
        sb.pack(fill=tk.Y, side=tk.RIGHT)
        self.model_list.configure(yscrollcommand=sb.set)

        op = ttk.Frame(left)
        op.pack(fill=tk.X)
        ttk.Button(op, text="新增", command=self._add_model).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(op, text="删除", command=self._delete_model).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(op, text="测试连接", command=self._test_current).pack(side=tk.LEFT)

        ttk.Label(
            left,
            text="类型说明：\n"
                 "• ollama：本机 Ollama 服务（默认端口 11434）\n"
                 "• openai：OpenAI 兼容 API（OpenAI / DeepSeek /\n"
                 "  通义 / Moonshot / vLLM / LocalAI 等）\n"
                 "  地址填到 /v1 为止，程序会自动补 /models\n"
                 "  和 /chat/completions。",
            justify=tk.LEFT, foreground="#555",
        ).pack(anchor=tk.W, pady=(12, 0))

        for row, (key, label, kind, width) in enumerate(MODEL_FIELDS):
            ttk.Label(right, text=label).grid(row=row, column=0, sticky=tk.W, padx=(0, 8), pady=3)
            if kind == "combo":
                var = tk.StringVar(value="ollama")
                widget = ttk.Combobox(
                    right, textvariable=var, values=MODEL_TYPES,
                    width=width, state="readonly",
                )
            else:
                var = tk.StringVar(value="")
                show = "*" if key == "api_key" else None
                widget = ttk.Entry(right, textvariable=var, width=width, show=show)
            widget.grid(row=row, column=1, sticky=tk.W, pady=3)
            self.mvars[key] = var

        self._refresh_list()

    def _build_general_tab(self, parent: ttk.Frame):
        def add_combo(key, label, values, row, col, width=22):
            ttk.Label(parent, text=label).grid(row=row, column=col, sticky=tk.W, padx=(0, 6), pady=5)
            var = tk.StringVar(value=str(self.cfg.get(key, values[0])))
            self.gvars[key] = var
            ttk.Combobox(
                parent, textvariable=var, values=values, width=width, state="normal",
            ).grid(row=row, column=col + 1, sticky=tk.W, padx=(0, 20), pady=5)

        def add_entry(key, label, row, col, width=30):
            ttk.Label(parent, text=label).grid(row=row, column=col, sticky=tk.W, padx=(0, 6), pady=5)
            var = tk.StringVar(value=str(self.cfg.get(key, "")))
            self.gvars[key] = var
            ttk.Entry(parent, textvariable=var, width=width).grid(
                row=row, column=col + 1, sticky=tk.W, padx=(0, 20), pady=5
            )

        ttk.Label(parent, text="语音识别（仅在没有内嵌字幕时使用）", font=("TkDefaultFont", 10, "bold")).grid(
            row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 4)
        )
        add_combo("whisper_model", "语音模型", WHISPER_MODELS, 1, 0)
        add_combo("device", "推理设备", DEVICES, 1, 2)
        add_combo("compute_type", "计算精度", COMPUTE_TYPES, 2, 0)
        add_combo("source_language", "源语言", LANGUAGES, 2, 2)

        ttk.Label(parent, text="翻译与输出", font=("TkDefaultFont", 10, "bold")).grid(
            row=3, column=0, columnspan=4, sticky=tk.W, pady=(10, 4)
        )
        add_combo("target_language", "目标语言", TARGETS, 4, 0)
        add_combo("output_mode", "输出格式", OUTPUT_MODES, 4, 2)
        add_entry("output_dir", "输出目录（留空=同源目录）", 5, 0, width=52)
        ttk.Button(parent, text="浏览…", command=self._choose_output_dir).grid(
            row=5, column=2, sticky=tk.W, pady=5
        )
        add_entry("glossary", "术语表（可选）", 6, 0, width=52)

        chk = ttk.Frame(parent)
        chk.grid(row=7, column=0, columnspan=4, sticky=tk.W, pady=(10, 0))
        for key, text in (
            ("enable_translation", "启用翻译"),
            ("prefer_embedded_subtitle", "优先使用内嵌字幕"),
            ("vad_filter", "启用 VAD 静音过滤"),
        ):
            self.gvars[key] = tk.BooleanVar(value=bool(self.cfg.get(key, True)))
            ttk.Checkbutton(chk, text=text, variable=self.gvars[key]).pack(side=tk.LEFT, padx=(0, 18))

    # ---------------- 模型操作 ----------------
    def _refresh_list(self):
        self.model_list.delete(0, tk.END)
        for m in self.cfg.get("models", []):
            label = f"{m.get('name', '(未命名)')}  [{m.get('type', 'ollama')}]"
            self.model_list.insert(tk.END, label)
        if self.cfg.get("models"):
            self.model_list.selection_set(0)
            self._load_model_fields()

    def _selected_index(self) -> int | None:
        sel = self.model_list.curselection()
        if not sel:
            return None
        idx = int(sel[0])
        return idx if idx < len(self.cfg.get("models", [])) else None

    def _load_model_fields(self):
        idx = self._selected_index()
        if idx is None:
            return
        m = self.cfg["models"][idx]
        for key, _, _, _ in MODEL_FIELDS:
            self.mvars[key].set(str(m.get(key, "")))

    def _store_current_fields(self):
        idx = self._selected_index()
        if idx is None:
            return
        m = self.cfg["models"][idx]
        for key, _, kind, _ in MODEL_FIELDS:
            val = self.mvars[key].get().strip()
            if key in ("batch_size", "num_ctx", "timeout"):
                try:
                    val = int(float(val))
                except ValueError:
                    val = 180 if key == "timeout" else 20
            elif key == "temperature":
                try:
                    val = float(val)
                except ValueError:
                    val = 0.2
            m[key] = val

    def _add_model(self):
        self._store_current_fields()
        uid = uuid.uuid4().hex[:8]
        m = _default_model()
        m["id"] = f"model-{uid}"
        m["name"] = f"新模型 {uid}"
        m["type"] = "openai"
        m["url"] = "https://api.openai.com/v1"
        m["model"] = ""
        m["api_key"] = ""
        self.cfg["models"].append(m)
        self._refresh_list()
        self.model_list.selection_clear(0, tk.END)
        self.model_list.selection_set(tk.END)
        self._load_model_fields()

    def _delete_model(self):
        if len(self.cfg.get("models", [])) <= 1:
            messagebox.showwarning("提示", "至少保留一个模型。", parent=self)
            return
        idx = self._selected_index()
        if idx is None:
            return
        removed = self.cfg["models"].pop(idx)
        if self.cfg.get("active_model_id") == removed.get("id"):
            self.cfg["active_model_id"] = self.cfg["models"][0]["id"]
        self._refresh_list()

    def _test_current(self):
        self._store_current_fields()
        idx = self._selected_index()
        if idx is None:
            return
        model_cfg = dict(self.cfg["models"][idx])

        def run():
            try:
                translator = build_translator(model_cfg)
                ok, msg = translator.check_model()
                text = "连接成功。" if ok else "连接失败。"
                if msg:
                    text += f"\n\n{msg}"
                self.after(0, lambda: messagebox.showinfo("测试结果", text, parent=self))
            except Exception as exc:
                self.after(0, lambda e=exc: messagebox.showerror("测试失败", str(e), parent=self))

        threading.Thread(target=run, daemon=True).start()

    def _choose_output_dir(self):
        folder = filedialog.askdirectory(title="选择输出目录", parent=self)
        if folder:
            self.gvars["output_dir"].set(folder)

    # ---------------- 保存 ----------------
    def _on_save(self):
        self._store_current_fields()
        models = self.cfg.get("models", [])
        if not models:
            messagebox.showwarning("提示", "请至少配置一个模型。", parent=self)
            return
        for key, var in self.gvars.items():
            val = var.get()
            if key in ("whisper_model", "device", "compute_type", "source_language",
                       "target_language", "output_mode", "output_dir", "glossary"):
                val = str(val).strip()
            self.cfg[key] = val
        if not any(m.get("id") == self.cfg.get("active_model_id") for m in models):
            self.cfg["active_model_id"] = models[0]["id"]
        self.result = self.cfg
        self.destroy()


# ---------------------------------------------------------------------------
# 主界面
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("本地字幕提取与翻译工具  ·  内嵌字幕 / Whisper + AI 翻译")
        self.root.geometry("1050x740")
        self.root.minsize(900, 620)

        self.cfg = load_config()
        self.q: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.running = False
        self.worker: threading.Thread | None = None
        self.model_var = tk.StringVar(value="")

        self._build_ui()
        self._poll()

    # ---------------- UI ----------------
    def _build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        # ---------- 顶部：模型选择 ----------
        top = ttk.Frame(main)
        top.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(top, text="翻译模型：").pack(side=tk.LEFT)
        self.model_combo = ttk.Combobox(top, textvariable=self.model_var, state="readonly", width=44)
        self.model_combo.pack(side=tk.LEFT, padx=(0, 8))
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_selected)
        ttk.Button(top, text="配置…", command=self.open_config).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(top, text="测试连接", command=self.test_active_model).pack(side=tk.LEFT)

        # ---------- 文件列表 ----------
        file_box = ttk.LabelFrame(main, text="任务文件（支持批量 / 文件夹）", padding=8)
        file_box.pack(fill=tk.BOTH, expand=False, pady=(0, 8))

        btn_row = ttk.Frame(file_box)
        btn_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(btn_row, text="添加文件…", command=self.add_files).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="添加文件夹…", command=self.add_folder).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="移除选中", command=self.remove_selected).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="清空", command=self.clear_files).pack(side=tk.LEFT)

        cols = ("file", "status", "detail")
        self.tree = ttk.Treeview(file_box, columns=cols, show="headings", height=7)
        for col, title, width in zip(cols, ("文件路径", "状态", "详情"), (600, 100, 240)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor=tk.W)
        self.tree.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        sb = ttk.Scrollbar(file_box, orient=tk.VERTICAL, command=self.tree.yview)
        sb.pack(fill=tk.Y, side=tk.RIGHT)
        self.tree.configure(yscrollcommand=sb.set)

        # ---------- 操作区 ----------
        op_box = ttk.Frame(main, padding=(0, 6))
        op_box.pack(fill=tk.X)
        self.btn_start = ttk.Button(op_box, text="开始处理", command=self.start)
        self.btn_start.pack(side=tk.LEFT, padx=(0, 8))
        self.btn_stop = ttk.Button(op_box, text="停止", command=self.stop, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT, padx=(0, 12))
        self.progress = ttk.Progressbar(op_box, mode="determinate", maximum=100, length=360)
        self.progress.pack(side=tk.LEFT, padx=(0, 10))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(op_box, textvariable=self.status_var).pack(side=tk.LEFT)

        # ---------- 日志 ----------
        log_box = ttk.LabelFrame(main, text="运行日志", padding=8)
        log_box.pack(fill=tk.BOTH, expand=True)
        self.log_text = scrolledtext.ScrolledText(log_box, height=12, wrap=tk.WORD, font=("Menlo", 11))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.configure(state=tk.DISABLED)

        self._refresh_model_combo()

    # ---------------- 模型选择 ----------------
    def _refresh_model_combo(self):
        models = self.cfg.get("models", [])
        names = [m.get("name", m.get("id", "")) for m in models]
        self.model_combo["values"] = names
        active = next((m for m in models if m.get("id") == self.cfg.get("active_model_id")), None)
        if active:
            self.model_var.set(active.get("name", active.get("id", "")))
        elif names:
            self.model_var.set(names[0])
            self.cfg["active_model_id"] = models[0]["id"]

    def _on_model_selected(self, event=None):
        name = self.model_var.get()
        for m in self.cfg.get("models", []):
            if m.get("name", m.get("id", "")) == name:
                self.cfg["active_model_id"] = m["id"]
                save_config(self.cfg)
                self._log(f"当前翻译模型：{name}（{m.get('type', 'ollama')}）")
                break

    def _active_model_cfg(self) -> dict | None:
        mid = self.cfg.get("active_model_id")
        return next((m for m in self.cfg.get("models", []) if m.get("id") == mid), None)

    def open_config(self):
        dlg = ConfigDialog(self.root, self.cfg)
        self.root.wait_window(dlg)
        if dlg.result is not None:
            self.cfg = dlg.result
            save_config(self.cfg)
            self._refresh_model_combo()
            self._log("配置已保存。")

    def test_active_model(self):
        m = self._active_model_cfg()
        if not m:
            messagebox.showwarning("提示", "请先配置并选择翻译模型。")
            return
        self._log(f"正在测试模型连接：{m.get('name', '')} …")

        def run():
            try:
                translator = build_translator(m)
                ok, msg = translator.check_model()
                text = "连接成功。" if ok else "连接失败。"
                if msg:
                    text += f"\n\n{msg}"
                self.root.after(0, lambda: messagebox.showinfo("测试结果", text))
                self.root.after(0, lambda: self._log(f"模型测试：{text.splitlines()[0]}"))
            except Exception as exc:
                self.root.after(0, lambda e=exc: messagebox.showerror("测试失败", str(e)))

        threading.Thread(target=run, daemon=True).start()

    # ---------------- 文件操作 ----------------
    def add_files(self):
        patterns = " ".join(f"*{ext}" for ext in sorted(MEDIA_EXTENSIONS))
        paths = filedialog.askopenfilenames(
            title="选择视频/音频文件（可多选）",
            filetypes=[("音视频文件", patterns), ("所有文件", "*.*")],
        )
        for p in paths:
            self._add_one(Path(p))

    def add_folder(self):
        folder = filedialog.askdirectory(title="选择文件夹（递归查找音视频）")
        if not folder:
            return
        count = 0
        for p in sorted(Path(folder).rglob("*")):
            if p.suffix.lower() in MEDIA_EXTENSIONS:
                self._add_one(p)
                count += 1
        self._log(f"文件夹导入完成，新增 {count} 个文件。")

    def _add_one(self, path: Path):
        iid = str(path)
        if self.tree.exists(iid):
            return
        self.tree.insert("", tk.END, iid=iid, values=(iid, "待处理", ""))

    def remove_selected(self):
        for item in self.tree.selection():
            self.tree.delete(item)

    def clear_files(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

    # ---------------- 任务控制 ----------------
    def start(self):
        if self.running:
            return
        files = [Path(iid) for iid in self.tree.get_children()]
        if not files:
            messagebox.showwarning("提示", "请先添加需要处理的音视频文件。")
            return
        if self.cfg.get("enable_translation", True) and self._active_model_cfg() is None:
            messagebox.showwarning("提示", "请先在「配置…」中选择一个翻译模型。")
            return

        cfg = copy.deepcopy(self.cfg)
        self.running = True
        self.stop_event.clear()
        self.btn_start.configure(state=tk.DISABLED)
        self.btn_stop.configure(state=tk.NORMAL)
        self.progress["value"] = 0
        m = self._active_model_cfg()
        model_name = m.get("name", "") if m else "（未启用）"
        self._log(f"===== 开始批量处理，共 {len(files)} 个文件，翻译模型：{model_name} =====")
        self.worker = threading.Thread(target=self._worker, args=(files, cfg), daemon=True)
        self.worker.start()

    def stop(self):
        if not self.running:
            return
        self.stop_event.set()
        self.status_var.set("正在停止…")
        self._log("收到停止请求，将在当前条目处理后退出…")

    def _worker(self, files: list[Path], cfg: dict):
        transcriber = None
        translator = None
        try:
            transcriber = Transcriber()
            if cfg.get("enable_translation", True):
                model_cfg = next(
                    (m for m in cfg.get("models", []) if m.get("id") == cfg.get("active_model_id")),
                    None,
                )
                if model_cfg is None:
                    self._post("log", "[错误] 未找到所选翻译模型，本次只生成原文 SRT。")
                    cfg["enable_translation"] = False
                else:
                    translator = build_translator(model_cfg)
                    # 启动前校验，避免“提取成功却没翻译”的静默失败
                    ok, msg = translator.check_model()
                    if not ok:
                        self._post("log", f"[错误] 翻译预检失败：{msg}")
                        self._post("log", "本次将只生成原文 SRT。请在「配置…」中修正模型后重试。")
                        cfg["enable_translation"] = False
                        translator = None
                    elif msg:
                        self._post("log", f"提示：{msg}")

            total = len(files)
            for idx, path in enumerate(files, start=1):
                if self.stop_event.is_set():
                    break
                self._post("status", f"处理中 {idx}/{total}：{path.name}")
                self._post("progress", int(idx / total * 100))
                self._post("row", (str(path), "处理中", ""))
                try:
                    process_file(
                        path=path,
                        cfg=cfg,
                        transcriber=transcriber,
                        translator=translator,
                        log=lambda m: self._post("log", m),
                        should_stop=self.stop_event.is_set,
                    )
                    self._post("row", (str(path), "完成", ""))
                except Exception as exc:
                    self._post("row", (str(path), "失败", str(exc)[:120]))
                    self._post("log", f"处理失败 {path.name}：{exc}")
            self._post("status", "已停止" if self.stop_event.is_set() else "全部完成")
            self._post("log", "===== 批量处理结束 =====")
        except Exception as exc:
            self._post("status", "出错")
            self._post("log", f"初始化失败：{exc}")
        finally:
            self._post("done", None)

    # ---------------- UI 轮询 ----------------
    def _post(self, kind: str, payload):
        self.q.put((kind, payload))

    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "progress":
                    self.progress["value"] = payload
                elif kind == "row":
                    iid, status, detail = payload
                    if self.tree.exists(iid):
                        vals = list(self.tree.item(iid, "values"))
                        self.tree.item(iid, values=(vals[0], status, detail))
                elif kind == "done":
                    self.running = False
                    self.btn_start.configure(state=tk.NORMAL)
                    self.btn_stop.configure(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def _log(self, message: str):
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
